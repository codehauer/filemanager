import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useVirtualizer} from '@tanstack/react-virtual';
import {Badge} from '@astryxdesign/core/Badge';
import {Button} from '@astryxdesign/core/Button';
import {CheckboxInput} from '@astryxdesign/core/CheckboxInput';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {HStack} from '@astryxdesign/core/HStack';
import {Icon} from '@astryxdesign/core/Icon';
import {IconButton} from '@astryxdesign/core/IconButton';
import {ProgressBar} from '@astryxdesign/core/ProgressBar';
import {Text} from '@astryxdesign/core/Text';
import {ToggleButton, ToggleButtonGroup} from '@astryxdesign/core/ToggleButton';
import {Trash2, X} from 'lucide-react';
import {useMemo, useRef, useState} from 'react';

import {
  duplicatesQuery,
  request,
  sourcesQuery,
  type DeletedDuplicates,
  type DuplicateGroup,
  type IndexedFile,
  type Source,
} from '../api';
import {Centered, ConfirmDialog, FilePath, LoadError, StatCard, useNotify, useRun, Working} from '../components';
import {formatCount, formatShare, formatSize, plural, sum} from '../format';
import {RequiresIndex, useSource} from './SourcePage';

export function DuplicatesPage() {
  const source = useSource();
  return (
    <RequiresIndex>
      <DuplicatesView sources={[source]} />
    </RequiresIndex>
  );
}

/** How many files the confirmation lists by name. */
const MAX_LISTED_FILES = 5;

/** Files to delete, and the groups of which no copy would be left. */
interface Deletion {
  files: IndexedFile[];
  size: number;
  lostGroups: DuplicateGroup[];
}

const wastedBytes = (group: DuplicateGroup) => group.size_bytes * (group.files.length - 1);

/** Lists the duplicates within one source or, with several sources, the files that exist in all of them. */
export function DuplicatesView({sources}: {sources: Source[]}) {
  const sourceIds = sources.map(source => source.id);
  const query = duplicatesQuery(sourceIds);
  const {data, error, refetch} = useQuery(query);
  const [asking, setAsking] = useState<Deletion>();
  const [selection, setSelection] = useState<ReadonlySet<number>>(new Set());
  const queryClient = useQueryClient();
  const notify = useNotify();
  const run = useRun();

  async function deleteFiles({files, lostGroups}: Deletion) {
    await run(async () => {
      const {deleted_ids, kept} = await request<DeletedDuplicates>('POST', '/duplicates/delete', {
        source_ids: sourceIds,
        file_ids: files.map(file => file.id),
        // The server keeps the last copy of all other files.
        approved_ids: lostGroups.flatMap(group => group.files.map(file => file.id)),
      });
      const deletedIds = new Set(deleted_ids);
      const deletedSize = sum(data?.groups ?? [], group => group.size_bytes * countSelected(group, deletedIds));
      if (deletedIds.size) {
        const [first] = files.filter(file => deletedIds.has(file.id));
        notify(`Deleted ${deletedIds.size === 1 ? first?.name : plural(deletedIds.size, 'file')}`, `Freed ${formatSize(deletedSize)}`);
      }
      if (kept.length) {
        const more = kept.length > 1 ? `\n… and ${formatCount(kept.length - 1)} more` : '';
        notify(`${plural(kept.length, 'file')} not deleted`, `${kept[0]!.path}\n${kept[0]!.reason}${more}`, 'error');
      }
      setSelection(old => new Set([...old].filter(id => !deletedIds.has(id))));
      // Changes the list right here, because loading a long one again takes a moment.
      queryClient.setQueryData(query.queryKey, old => {
        if (!old) {
          return old;
        }
        const groups = old.groups
          .map(group => ({...group, files: group.files.filter(file => !deletedIds.has(file.id))}))
          .filter(group => group.files.length > 1 && new Set(group.files.map(file => file.source_id)).size === sources.length)
          .sort((a, b) => wastedBytes(b) - wastedBytes(a));
        return {total_bytes: old.total_bytes - deletedSize, groups};
      });
      void queryClient.invalidateQueries(sourcesQuery);
      void queryClient.invalidateQueries({queryKey: ['statistics']});
      // The other lists can contain the files too.
      void queryClient.invalidateQueries({queryKey: ['duplicates'], refetchType: 'none'});
    }, 'Could not delete the files');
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
      <DuplicateList groups={data.groups} sources={sources} selection={selection} onSelect={setSelection} onDelete={setAsking} />
      {asking && (
        <ConfirmDialog
          title={asking.files.length === 1 ? 'Delete file' : 'Delete selected files'}
          message={`${asking.files.length === 1 ? 'This file' : 'These files'} will be deleted from disk and removed from the index:`}
          subject={
            asking.files.length === 1
              ? `${asking.files[0]!.path} (${formatSize(asking.size)})`
              : `${plural(asking.files.length, 'file')}, ${formatSize(asking.size)}${describeOrigin(asking.files, sources)}`
          }
          danger={asking.lostGroups.length ? describeLoss(asking.lostGroups, sources) : undefined}
          warning="This cannot be undone."
          showsDeletion
          onClose={() => setAsking(undefined)}
          onConfirm={() => deleteFiles(asking)}
        />
      )}
    </>
  );
}

/** Tells how many of the files are in each source, if there are several. */
function describeOrigin(files: IndexedFile[], sources: Source[]): string {
  if (sources.length === 1) {
    return '';
  }
  const counts = sources
    .map(({id, name}) => ({name, count: files.filter(file => file.source_id === id).length}))
    .filter(({count}) => count);
  return ` (${counts.map(({name, count}) => `${formatCount(count)} from ${name}`).join(', ')})`;
}

function describeLoss(groups: DuplicateGroup[], sources: Source[]) {
  const names = groups.slice(0, MAX_LISTED_FILES).map(({files}) => `• ${files[0]!.name} (${files.length} copies)`);
  if (groups.length > names.length) {
    names.push(`… and ${formatCount(groups.length - names.length)} more`);
  }
  const count = plural(groups.length, 'group');
  return {
    title: `You selected all copies in ${count}`,
    text: `No copy in ${sources.map(source => source.name).join(' or ')} will be left of:\n${names.join('\n')}`,
    consent: `Yes, delete all copies in ${count}`,
  };
}

function countSelected(group: DuplicateGroup, selection: ReadonlySet<number>): number {
  return group.files.filter(file => selection.has(file.id)).length;
}

/** Whether exactly the copies outside of this source are selected, so that only its own ones would be left. */
function keepsOnly(group: DuplicateGroup, sourceId: number, selection: ReadonlySet<number>): boolean {
  return group.files.every(file => selection.has(file.id) === (file.source_id !== sourceId));
}

interface KeepChoiceProps {
  label: string;
  /** Goes before the names of the sources on the buttons. */
  prefix: string;
  groups: DuplicateGroup[];
  sources: Source[];
  selection: ReadonlySet<number>;
  onSelect: (selection: ReadonlySet<number>) => void;
}

/** Chooses the source whose copies are kept, by selecting the ones in the other source. */
function KeepChoice({label, prefix, groups, sources, selection, onSelect}: KeepChoiceProps) {
  const kept = sources.find(source => groups.every(group => keepsOnly(group, source.id, selection)));

  function keep(value: string | null) {
    const changed = new Set(selection);
    for (const file of groups.flatMap(group => group.files)) {
      if (value === null || file.source_id === Number(value)) {
        changed.delete(file.id);
      } else {
        changed.add(file.id);
      }
    }
    onSelect(changed);
  }

  return (
    <ToggleButtonGroup label={label} size="sm" value={kept ? String(kept.id) : null} onChange={keep}>
      {sources.map(({id, name}) => (
        <ToggleButton key={id} value={String(id)} label={`${prefix} ${name}`} tooltip={`Selects the copies that are not in ${name}`}>
          <span className="keep-label">
            {prefix} {name}
          </span>
        </ToggleButton>
      ))}
    </ToggleButtonGroup>
  );
}

interface DuplicateListProps {
  groups: DuplicateGroup[];
  sources: Source[];
  selection: ReadonlySet<number>;
  onSelect: (selection: ReadonlySet<number>) => void;
  onDelete: (deletion: Deletion) => void;
}

/** Only renders the rows that are visible, since there can be many thousands. */
function DuplicateList({groups, sources, selection, onSelect, onDelete}: DuplicateListProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const rows = useMemo(
    () => groups.flatMap(group => [{group, file: undefined}, ...group.files.map(file => ({group, file}))]),
    [groups],
  );
  // The list can change in the background, so only what is still in it counts as selected.
  const selected: Deletion = useMemo(
    () => ({
      files: groups.flatMap(group => group.files.filter(file => selection.has(file.id))),
      size: sum(groups, group => group.size_bytes * countSelected(group, selection)),
      lostGroups: groups.filter(group => countSelected(group, selection) === group.files.length),
    }),
    [groups, selection],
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

  function toggle(file: IndexedFile) {
    const changed = new Set(selection);
    if (!changed.delete(file.id)) {
      changed.add(file.id);
    }
    onSelect(changed);
  }

  return (
    <div className="panel">
      <div className="panel-bar">
        <Text color={selected.files.length ? undefined : 'secondary'} hasTabularNumbers>
          {selected.files.length
            ? `${plural(selected.files.length, 'file')} selected, ${formatSize(selected.size)}`
            : 'Select files to delete several at once'}
        </Text>
        <HStack gap={2} wrap="wrap" vAlign="center" style={{marginInlineStart: 'auto'}}>
          {sources.length > 1 && (
            <KeepChoice
              label="Copies to keep in all groups"
              prefix="Keep all from"
              groups={groups}
              sources={sources}
              selection={selection}
              onSelect={onSelect}
            />
          )}
          <Button
            label="Clear selection"
            icon={<Icon icon={X} size="sm" />}
            isDisabled={!selected.files.length}
            onClick={() => onSelect(new Set())}
          />
          <Button
            label="Delete selected…"
            variant="destructive"
            icon={<Icon icon={Trash2} size="sm" />}
            isDisabled={!selected.files.length}
            onClick={() => onDelete(selected)}
          />
        </HStack>
      </div>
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
                  {countSelected(group, selection) === group.files.length && <Badge variant="error" label="All copies selected" />}
                  {sources.length > 1 && (
                    <div style={{marginInlineStart: 'auto'}}>
                      <KeepChoice
                        label={`Copies of ${group.files[0]!.name} to keep`}
                        prefix="Keep"
                        groups={[group]}
                        sources={sources}
                        selection={selection}
                        onSelect={onSelect}
                      />
                    </div>
                  )}
                </div>
              );
            }
            return (
              <div key={item.key} className="row is-file is-selectable" style={style} onClick={() => toggle(file)}>
                {/* The row handles the click already. The checkbox itself is only used with the keyboard. */}
                <span onClick={event => event.stopPropagation()}>
                  <CheckboxInput
                    label={`Select ${file.path}`}
                    isLabelHidden
                    value={selection.has(file.id)}
                    onChange={() => toggle(file)}
                  />
                </span>
                {sources.length > 1 && (
                  <Badge label={names.get(file.source_id)} variant={file.source_id === sources[0]?.id ? 'blue' : 'purple'} />
                )}
                <div className="grow">
                  <FilePath {...file} />
                </div>
                <span onClick={event => event.stopPropagation()}>
                  <IconButton
                    label={`Delete ${file.path}`}
                    tooltip="Delete file"
                    size="sm"
                    variant="ghost"
                    icon={<Icon icon={Trash2} size="sm" color="error" />}
                    onClick={() => onDelete({files: [file], size: group.size_bytes, lostGroups: []})}
                  />
                </span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
