import {useQueryClient} from '@tanstack/react-query';
import {useVirtualizer} from '@tanstack/react-virtual';
import {Button} from '@astryxdesign/core/Button';
import {CheckboxInput} from '@astryxdesign/core/CheckboxInput';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {Icon} from '@astryxdesign/core/Icon';
import {Text} from '@astryxdesign/core/Text';
import {RefreshCw, Trash2} from 'lucide-react';
import {useMemo, useRef, useState} from 'react';

import {request, type DevFolder, type DevFolders} from '../api';
import {Centered, ConfirmDialog, LoadError, StatCard, useRun, useServerSearch, Working} from '../components';
import {formatCount, formatSize, plural, sum} from '../format';
import {useSource} from './SourcePage';

const GIT_FOLDER = '.git';

export function DevFoldersPage() {
  const source = useSource();
  const path = `/sources/${source.id}/dev-folders`;
  const {data, error, search, refetch} = useServerSearch<DevFolders>(path);
  // Everything is selected at first. After deleting, folders that are left have to be selected again.
  const [selection, setSelection] = useState<ReadonlySet<string>>();
  const [isAsking, setIsAsking] = useState(false);
  const queryClient = useQueryClient();
  const run = useRun();

  const folders = data?.folders ?? [];
  const selected = selection ? folders.filter(folder => selection.has(folder.path)) : folders;

  function searchAgain() {
    setSelection(undefined);
    void search();
  }

  if (error || data?.status === 'failed') {
    return <LoadError title="Could not search for folders" error={error ?? data?.error} onRetry={searchAgain} />;
  }
  if (!data || data.status === 'searching') {
    return <Working title="Searching for development folders…" />;
  }
  if (data.status === 'deleting') {
    return (
      <Working
        title={`Deleting folder ${formatCount(Math.min(data.delete_done + 1, data.delete_total))} of ${formatCount(data.delete_total)}…`}
        detail={data.current_path}
        value={data.delete_done}
        max={data.delete_total}
      />
    );
  }
  if (!folders.length) {
    return (
      <Centered>
        <EmptyState
          title="No development folders found"
          description="Folders like node_modules, .venv and .git are listed here."
          actions={<Button label="Search again" icon={<Icon icon={RefreshCw} size="sm" />} onClick={searchAgain} />}
        />
      </Centered>
    );
  }

  const counts = countByName(selected);
  return (
    <>
      <div className="stats">
        <StatCard label="Folders selected" value={`${formatCount(selected.length)} of ${formatCount(folders.length)}`} />
        <StatCard label="Files" value={formatCount(sum(selected, folder => folder.file_count))} />
        <StatCard label="Size" value={formatSize(sum(selected, folder => folder.size_bytes))} />
      </div>
      <DevFolderList
        folders={folders}
        selected={new Set(selected.map(folder => folder.path))}
        onSelect={setSelection}
        action={
          <Button
            label="Delete selected…"
            variant="destructive"
            icon={<Icon icon={Trash2} size="sm" />}
            isDisabled={!selected.length}
            onClick={() => setIsAsking(true)}
          />
        }
      />
      {isAsking && (
        <ConfirmDialog
          title="Delete development folders"
          message={`${plural(selected.length, 'folder')} will be deleted from disk and removed from the index:`}
          subject={`${counts.map(([name, count]) => `${formatCount(count)} × ${name}`).join(', ')}\n${formatSize(
            sum(selected, folder => folder.size_bytes),
          )} in ${source.path}`}
          warning={
            counts.some(([name]) => name === GIT_FOLDER)
              ? 'Deleting .git folders loses the history of these repositories, including commits that were never pushed. This cannot be undone.'
              : 'This cannot be undone.'
          }
          onClose={() => setIsAsking(false)}
          onConfirm={async () => {
            const paths = selected.map(folder => folder.path);
            if (await run(() => request('POST', `${path}/delete`, {paths}), 'Could not delete the folders')) {
              setSelection(new Set());
              await refetch();
              void queryClient.invalidateQueries({queryKey: ['activity']});
            }
          }}
        />
      )}
    </>
  );
}

/** The types of the folders with their number, most common first. */
function countByName(folders: DevFolder[]): [string, number][] {
  const counts = new Map<string, number>();
  for (const {name} of folders) {
    counts.set(name, (counts.get(name) ?? 0) + 1);
  }
  return [...counts].sort((a, b) => b[1] - a[1]);
}

interface DevFolderListProps {
  folders: DevFolder[];
  selected: ReadonlySet<string>;
  onSelect: (paths: ReadonlySet<string>) => void;
  action: React.ReactNode;
}

function DevFolderList({folders, selected, onSelect, action}: DevFolderListProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const types = useMemo(() => countByName(folders), [folders]);
  const virtualizer = useVirtualizer({
    count: folders.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 40,
    overscan: 10,
  });

  function change(changed: DevFolder[], isSelected: boolean) {
    const paths = new Set(selected);
    for (const {path} of changed) {
      if (isSelected) {
        paths.add(path);
      } else {
        paths.delete(path);
      }
    }
    onSelect(paths);
  }

  function renderGroupCheckbox(label: string, group: DevFolder[]) {
    const count = group.filter(folder => selected.has(folder.path)).length;
    const isAll = count === group.length;
    return (
      <CheckboxInput
        key={label}
        label={label}
        value={isAll ? true : count ? 'indeterminate' : false}
        onChange={() => change(group, !isAll)}
      />
    );
  }

  return (
    <div className="panel">
      <div className="panel-bar">
        {renderGroupCheckbox('All', folders)}
        {types.length > 1 &&
          types.map(([name, count]) =>
            renderGroupCheckbox(
              `${name} (${formatCount(count)})`,
              folders.filter(folder => folder.name === name),
            ),
          )}
        <span style={{marginInlineStart: 'auto'}}>{action}</span>
      </div>
      <div className="scroll" ref={scrollRef}>
        <div style={{height: virtualizer.getTotalSize(), position: 'relative'}}>
          {virtualizer.getVirtualItems().map(item => {
            const folder = folders[item.index]!;
            const isSelected = selected.has(folder.path);
            return (
              <div
                key={folder.path}
                className="row is-selectable"
                style={{position: 'absolute', insetInline: 0, top: item.start, height: item.size}}
                onClick={() => change([folder], !isSelected)}
              >
                {/* The row handles the click already. The checkbox itself is only used with the keyboard. */}
                <span onClick={event => event.stopPropagation()}>
                  <CheckboxInput
                    label={`Select ${folder.path}`}
                    isLabelHidden
                    value={isSelected}
                    onChange={checked => change([folder], checked)}
                  />
                </span>
                <div className="grow" title={folder.path}>
                  <Text weight="semibold">{folder.name}</Text>{' '}
                  <Text color="secondary">{folder.parent || 'in this folder'}</Text>
                </div>
                <Text className="fixed-number" color="secondary" hasTabularNumbers>
                  {plural(folder.file_count, 'file')}
                </Text>
                <Text className="fixed-number" hasTabularNumbers>
                  {formatSize(folder.size_bytes)}
                </Text>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
