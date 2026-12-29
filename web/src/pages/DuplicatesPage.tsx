import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useVirtualizer} from '@tanstack/react-virtual';
import {Badge} from '@astryxdesign/core/Badge';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {Icon} from '@astryxdesign/core/Icon';
import {IconButton} from '@astryxdesign/core/IconButton';
import {ProgressBar} from '@astryxdesign/core/ProgressBar';
import {Text} from '@astryxdesign/core/Text';
import {Trash2} from 'lucide-react';
import {useMemo, useRef, useState} from 'react';

import {duplicatesQuery, request, sourceParameters, sourcesQuery, type DuplicateGroup, type IndexedFile, type Source} from '../api';
import {Centered, ConfirmDialog, FilePath, LoadError, StatCard, useNotify, useRun, Working} from '../components';
import {formatCount, formatShare, formatSize, sum} from '../format';
import {RequiresIndex, useSource} from './SourcePage';

export function DuplicatesPage() {
  const source = useSource();
  return (
    <RequiresIndex>
      <DuplicatesView sources={[source]} />
    </RequiresIndex>
  );
}

const wastedBytes = (group: DuplicateGroup) => group.size_bytes * (group.files.length - 1);

/** Lists the duplicates within one source or, with several sources, the files that exist in all of them. */
export function DuplicatesView({sources}: {sources: Source[]}) {
  const sourceIds = sources.map(source => source.id);
  const query = duplicatesQuery(sourceIds);
  const {data, error, refetch} = useQuery(query);
  const [asking, setAsking] = useState<{file: IndexedFile; size: number}>();
  const queryClient = useQueryClient();
  const notify = useNotify();
  const run = useRun();

  async function deleteFile(file: IndexedFile, size: number) {
    const isDone = await run(
      () => request('DELETE', `/files/${file.id}?${sourceParameters(sourceIds)}`),
      `${file.name} was not deleted`,
    );
    if (!isDone) {
      return;
    }
    notify(`Deleted ${file.name}`, `Freed ${formatSize(size)}`);
    // Changes the list right here, because loading a long one again takes a moment.
    queryClient.setQueryData(query.queryKey, old => {
      if (!old) {
        return old;
      }
      const groups = old.groups
        .map(group => ({...group, files: group.files.filter(other => other.id !== file.id)}))
        .filter(({files}) => files.length > 1 && new Set(files.map(other => other.source_id)).size === sources.length)
        .sort((a, b) => wastedBytes(b) - wastedBytes(a));
      return {total_bytes: old.total_bytes - size, groups};
    });
    void queryClient.invalidateQueries(sourcesQuery);
    void queryClient.invalidateQueries({queryKey: ['statistics']});
    // The other lists can contain the file too.
    void queryClient.invalidateQueries({queryKey: ['duplicates'], refetchType: 'none'});
  }

  if (error) {
    return <LoadError title="Could not load the duplicates" error={error} onRetry={() => void refetch()} />;
  }
  if (!data) {
    return <Working title="Looking for duplicates…" />;
  }
  if (!data.groups.length) {
    return (
      <Centered>
        <EmptyState
          title="All clean"
          description={
            sources.length > 1
              ? `${sources.map(source => source.name).join(' and ')} have no files in common.`
              : `No duplicates found in ${sources[0]?.name}.`
          }
          icon={<Icon icon="success" size="lg" color="success" />}
        />
      </Centered>
    );
  }

  const wasted = sum(data.groups, wastedBytes);
  return (
    <>
      <div className="stats">
        <StatCard label="Groups" value={formatCount(data.groups.length)} />
        <StatCard label="Duplicate files" value={formatCount(sum(data.groups, group => group.files.length))} />
        <StatCard label="Could be freed" value={formatSize(wasted)} />
      </div>
      <ProgressBar
        label={`Now ${formatSize(data.total_bytes)} → without duplicates ${formatSize(data.total_bytes - wasted)}`}
        variant="warning"
        value={wasted}
        max={data.total_bytes || 1}
        hasValueLabel
        formatValueLabel={(value, max) => `${formatShare(value / max)} saved`}
      />
      <DuplicateList groups={data.groups} sources={sources} onDelete={(file, size) => setAsking({file, size})} />
      {asking && (
        <ConfirmDialog
          title="Delete file"
          message="This file will be deleted from disk and removed from the index:"
          subject={`${asking.file.path} (${formatSize(asking.size)})`}
          warning="This cannot be undone."
          onClose={() => setAsking(undefined)}
          onConfirm={() => deleteFile(asking.file, asking.size)}
        />
      )}
    </>
  );
}

interface DuplicateListProps {
  groups: DuplicateGroup[];
  sources: Source[];
  onDelete: (file: IndexedFile, size: number) => void;
}

/** Only renders the rows that are visible, since there can be many thousands. */
function DuplicateList({groups, sources, onDelete}: DuplicateListProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const rows = useMemo(
    () => groups.flatMap(group => [{group, file: undefined}, ...group.files.map(file => ({group, file}))]),
    [groups],
  );
  const names = new Map(sources.map(source => [source.id, source.name]));
  const virtualizer = useVirtualizer({
    count: rows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 40,
    getItemKey: index => {
      const row = rows[index]!;
      return row.file ? row.file.id : `group-${row.group.files[0]!.id}`;
    },
    overscan: 10,
  });

  return (
    <div className="panel">
      <div className="scroll" ref={scrollRef}>
        <div style={{height: virtualizer.getTotalSize(), position: 'relative'}}>
          {virtualizer.getVirtualItems().map(item => {
            const {group, file} = rows[item.index]!;
            const style = {position: 'absolute', insetInline: 0, top: item.start, height: item.size} as const;
            if (!file) {
              return (
                <div key={item.key} className="row is-group" style={style}>
                  <Text weight="semibold">{group.files.length} copies</Text>
                  <Text color="secondary">{formatSize(group.size_bytes)} each</Text>
                  <Text color="secondary">{formatSize(wastedBytes(group))} wasted</Text>
                </div>
              );
            }
            return (
              <div key={item.key} className="row is-file" style={style}>
                {sources.length > 1 && (
                  <Badge label={names.get(file.source_id)} variant={file.source_id === sources[0]?.id ? 'blue' : 'purple'} />
                )}
                <div className="grow">
                  <FilePath {...file} />
                </div>
                <IconButton
                  label={`Delete ${file.path}`}
                  tooltip="Delete file"
                  size="sm"
                  variant="ghost"
                  icon={<Icon icon={Trash2} size="sm" color="error" />}
                  onClick={() => onDelete(file, group.size_bytes)}
                />
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
