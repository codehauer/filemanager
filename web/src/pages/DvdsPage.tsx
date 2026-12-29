import {useQuery, useQueryClient} from '@tanstack/react-query';
import {Badge} from '@astryxdesign/core/Badge';
import {Button} from '@astryxdesign/core/Button';
import {CheckboxInput} from '@astryxdesign/core/CheckboxInput';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {Icon} from '@astryxdesign/core/Icon';
import {SegmentedControl, SegmentedControlItem} from '@astryxdesign/core/SegmentedControl';
import {Text} from '@astryxdesign/core/Text';
import {VStack} from '@astryxdesign/core/VStack';
import {Clapperboard, Film, ListVideo, RefreshCw} from 'lucide-react';
import {useState} from 'react';

import {activityQuery, request, type Dvd, type Dvds} from '../api';
import {Centered, ConfirmDialog, FilePath, LoadError, StatCard, useRun, useServerSearch, Working} from '../components';
import {formatCount, formatDuration, formatSize, plural, sum} from '../format';
import {useSource} from './SourcePage';

export function DvdsPage() {
  const {data: activity} = useQuery(activityQuery);
  if (!activity) {
    return null;
  }
  if (activity.conversion) {
    return (
      <Centered>
        <EmptyState
          title="DVDs are being converted"
          description={`DVDs in ${activity.conversion.source_name} are being converted. The progress is shown at the bottom.`}
        />
      </Centered>
    );
  }
  return <DvdSelection />;
}

function DvdSelection() {
  const source = useSource();
  const path = `/sources/${source.id}/dvds`;
  const {data, error, search} = useServerSearch<Dvds>(path);
  const [selection, setSelection] = useState<ReadonlySet<string>>();
  const [withAllTitles, setWithAllTitles] = useState<ReadonlySet<string>>(new Set());
  const [isAsking, setIsAsking] = useState(false);
  const queryClient = useQueryClient();
  const run = useRun();

  const dvds = data?.dvds ?? [];
  const convertible = dvds.filter(dvd => dvd.error === null);
  // DVDs with unreadable titles could be missing their film, so they have to be selected on purpose.
  const isSelected = (dvd: Dvd) => dvd.error === null && (selection ? selection.has(dvd.path) : !dvd.unreadable_titles);
  const selected = dvds.filter(isSelected);
  const countChosenTitles = (dvd: Dvd) => (withAllTitles.has(dvd.path) ? dvd.title_count : 1);
  const chosenSeconds = (dvd: Dvd) => (withAllTitles.has(dvd.path) ? dvd.all_seconds : dvd.main_seconds);

  function searchAgain() {
    setSelection(undefined);
    void search();
  }

  if (error || data?.status === 'failed') {
    return <LoadError title="Could not search for DVDs" error={error ?? data?.error} onRetry={searchAgain} />;
  }
  if (!data || data.status === 'searching') {
    return data?.read_total ? (
      <Working
        title={`Reading DVD ${formatCount(Math.min(data.read_done + 1, data.read_total))} of ${formatCount(data.read_total)}…`}
        detail={data.current_path}
        value={data.read_done}
        max={data.read_total}
      />
    ) : (
      <Working title="Searching for DVDs…" />
    );
  }
  if (!dvds.length) {
    return (
      <Centered>
        <EmptyState
          title="No DVDs found"
          description="Folders with a VIDEO_TS folder are listed here, to convert them to mp4 files."
          actions={<Button label="Search again" icon={<Icon icon={RefreshCw} size="sm" />} onClick={searchAgain} />}
        />
      </Centered>
    );
  }

  const leftOut = sum(selected, dvd => dvd.title_count - countChosenTitles(dvd));
  const unreadable = sum(selected, dvd => dvd.unreadable_titles);
  const totalSeconds = sum(selected, chosenSeconds);
  const isAllSelected = convertible.length > 0 && selected.length === convertible.length;

  return (
    <>
      <div className="stats">
        <StatCard label="DVDs selected" value={`${formatCount(selected.length)} of ${formatCount(dvds.length)}`} />
        <StatCard label="Playing time" value={totalSeconds ? formatDuration(totalSeconds) : '–'} />
        <StatCard label="Size" value={formatSize(sum(selected, dvd => dvd.size_bytes))} />
      </div>
      <div className="panel">
        <div className="panel-bar">
          <CheckboxInput
            label="All"
            value={isAllSelected ? true : selected.length ? 'indeterminate' : false}
            isDisabled={!convertible.length}
            onChange={() => setSelection(new Set(isAllSelected ? [] : convertible.map(dvd => dvd.path)))}
          />
          <span style={{marginInlineStart: 'auto'}}>
            <Button
              label="Convert selected…"
              variant="primary"
              icon={<Icon icon={Clapperboard} size="sm" />}
              isDisabled={!selected.length}
              onClick={() => setIsAsking(true)}
            />
          </span>
        </div>
        <div className="scroll">
          {dvds.map(dvd => (
            <DvdRow
              key={dvd.path}
              dvd={dvd}
              isSelected={isSelected(dvd)}
              hasAllTitles={withAllTitles.has(dvd.path)}
              onSelect={() => setSelection(toggle(new Set(selected.map(other => other.path)), dvd.path))}
              onToggleTitles={() => setWithAllTitles(toggle(withAllTitles, dvd.path))}
            />
          ))}
        </div>
      </div>
      {isAsking && (
        <ConfirmDialog
          title="Convert DVDs and delete the originals"
          message="These DVDs will be converted to mp4 and then deleted from disk:"
          subject={`${plural(selected.length, 'DVD')}, ${formatSize(sum(selected, dvd => dvd.size_bytes))} in ${source.path}`}
          warning={[
            'Each folder is only deleted after its mp4 was checked to be complete. This cannot be undone.',
            leftOut &&
              `${plural(leftOut, 'shorter title')} (extras, trailers or episodes) will be lost. Choose "All titles" on a DVD to keep them.`,
            unreadable && `⚠ ${plural(unreadable, 'title')} could not be read and will be lost.`,
          ]
            .filter(Boolean)
            .join('\n\n')}
          actionLabel="Convert"
          actionIcon={Clapperboard}
          onClose={() => setIsAsking(false)}
          onConfirm={() =>
            run(async () => {
              const choices = selected.map(dvd => ({path: dvd.path, all_titles: withAllTitles.has(dvd.path)}));
              await request('POST', `${path}/convert`, {dvds: choices});
              await queryClient.invalidateQueries(activityQuery);
            }, 'Could not convert the DVDs')
          }
        />
      )}
    </>
  );
}

function toggle(paths: ReadonlySet<string>, path: string): ReadonlySet<string> {
  const changed = new Set(paths);
  if (!changed.delete(path)) {
    changed.add(path);
  }
  return changed;
}

interface DvdRowProps {
  dvd: Dvd;
  isSelected: boolean;
  hasAllTitles: boolean;
  onSelect: () => void;
  onToggleTitles: () => void;
}

function DvdRow({dvd, isSelected, hasAllTitles, onSelect, onToggleTitles}: DvdRowProps) {
  const isBroken = dvd.error !== null;
  return (
    <div className={`row is-dvd ${isBroken ? '' : 'is-selectable'}`} onClick={isBroken ? undefined : onSelect}>
      <span onClick={event => event.stopPropagation()}>
        <CheckboxInput label={`Select ${dvd.path}`} isLabelHidden value={isSelected} isDisabled={isBroken} onChange={onSelect} />
      </span>
      <VStack gap={0.5} className="grow">
        <FilePath {...dvd} />
        <Text type="supporting">
          {isBroken ? `Cannot be converted: ${dvd.error}` : formatDuration(hasAllTitles ? dvd.all_seconds : dvd.main_seconds)}
          {!isBroken && !hasAllTitles && dvd.title_count > 1 && ` · without ${plural(dvd.title_count - 1, 'shorter title')}`}
        </Text>
      </VStack>
      {dvd.unreadable_titles > 0 && <Badge variant="warning" label={plural(dvd.unreadable_titles, 'unreadable title')} />}
      {dvd.title_count > 1 && (
        <span onClick={event => event.stopPropagation()}>
          <SegmentedControl
            label={`Titles of ${dvd.name} to convert`}
            size="sm"
            value={hasAllTitles ? 'all' : 'main'}
            onChange={value => (value === 'all') !== hasAllTitles && onToggleTitles()}
          >
            <SegmentedControlItem value="main" label="Main title" icon={<Icon icon={Film} size="sm" />} />
            <SegmentedControlItem value="all" label={`All ${dvd.title_count} titles`} icon={<Icon icon={ListVideo} size="sm" />} />
          </SegmentedControl>
        </span>
      )}
      <Text className="fixed-number" hasTabularNumbers>
        {formatSize(dvd.size_bytes)}
      </Text>
    </div>
  );
}
