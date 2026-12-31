import {useQueryClient} from '@tanstack/react-query';
import {useVirtualizer} from '@tanstack/react-virtual';
import {Button} from '@astryxdesign/core/Button';
import {CheckboxInput} from '@astryxdesign/core/CheckboxInput';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {Icon} from '@astryxdesign/core/Icon';
import {Text} from '@astryxdesign/core/Text';
import {RefreshCw, Trash2} from 'lucide-react';
import {useRef, useState, type ReactNode} from 'react';

import {request, type DeletedEmptyFolders, type EmptyFolder, type EmptyFolders} from '../api';
import {Centered, ConfirmDialog, LoadError, StatCard, useNotify, useRun, useServerSearch, Working} from '../components';
import {formatCount, plural, sum} from '../format';
import {useSource} from './SourcePage';

/** Lists the folders without any files in them, whether the source is indexed or not. */
export function EmptyFoldersPage() {
  const source = useSource();
  const path = `/sources/${source.id}/empty-folders`;
  const {data, error, search} = useServerSearch<EmptyFolders>(path);
  // Everything is selected at first. After deleting, folders that are left have to be selected again.
  const [selection, setSelection] = useState<ReadonlySet<string>>();
  const [isAsking, setIsAsking] = useState(false);
  const queryClient = useQueryClient();
  const run = useRun();
  const notify = useNotify();

  const folders = data?.folders ?? [];
  const selected = selection ? folders.filter(folder => selection.has(folder.path)) : folders;
  const subfolderCount = sum(selected, folder => folder.subfolder_count);

  function searchAgain() {
    setSelection(undefined);
    void search();
  }

  async function deleteFolders(chosen: EmptyFolder[]) {
    await run(async () => {
      const {deleted_paths, kept} = await request<DeletedEmptyFolders>('POST', `${path}/delete`, {
        paths: chosen.map(folder => folder.path),
      });
      if (deleted_paths.length) {
        notify(`Deleted ${plural(deleted_paths.length, 'empty folder')}`);
      }
      const [first] = kept;
      if (first) {
        const more = kept.length > 1 ? `\n… and ${formatCount(kept.length - 1)} more` : '';
        notify('Could not delete everything', first.reason + more, 'error');
      }
      setSelection(new Set());
    }, 'Could not delete the folders');
    // The file browser can show the folders too.
    await queryClient.invalidateQueries({predicate: ({queryKey}) => queryKey[0] === 'files' || queryKey[0] === 'server-search'});
  }

  if (error || data?.status === 'failed') {
    return <LoadError title="Could not search for folders" error={error ?? data?.error} onRetry={searchAgain} />;
  }
  if (!data || data.status === 'searching') {
    return <Working title="Searching for empty folders…" />;
  }

  return (
    <>
      {folders.length ? (
        <>
          <div className="stats">
            <StatCard label="Folders selected" value={`${formatCount(selected.length)} of ${formatCount(folders.length)}`} />
            <StatCard label="Empty folders in them" value={formatCount(subfolderCount)} />
          </div>
          <EmptyFolderList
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
        </>
      ) : (
        <Centered>
          <EmptyState
            title="No empty folders found"
            description="Folders that contain nothing, or only other empty folders, are listed here."
            actions={<Button label="Search again" icon={<Icon icon={RefreshCw} size="sm" />} onClick={searchAgain} />}
          />
        </Centered>
      )}
      {isAsking && (
        <ConfirmDialog
          title="Delete empty folders"
          message={`These will be deleted from ${source.is_remote ? 'the server' : 'disk'}:`}
          subject={`${plural(selected.length, 'folder')}${
            subfolderCount ? `, with ${plural(subfolderCount, 'empty folder')} in them` : ''
          }\n${source.path}`}
          warning="Folders that are not empty anymore are kept. This cannot be undone."
          showsDeletion
          onClose={() => setIsAsking(false)}
          onConfirm={() => deleteFolders(selected)}
        />
      )}
    </>
  );
}

interface EmptyFolderListProps {
  folders: EmptyFolder[];
  selected: ReadonlySet<string>;
  onSelect: (paths: ReadonlySet<string>) => void;
  action: ReactNode;
}

function EmptyFolderList({folders, selected, onSelect, action}: EmptyFolderListProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const isAll = selected.size === folders.length;
  const virtualizer = useVirtualizer({
    count: folders.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 40,
    overscan: 10,
  });

  function toggle(path: string) {
    const changed = new Set(selected);
    if (!changed.delete(path)) {
      changed.add(path);
    }
    onSelect(changed);
  }

  return (
    <div className="panel">
      <div className="panel-bar">
        <CheckboxInput
          label="All"
          value={isAll ? true : selected.size ? 'indeterminate' : false}
          onChange={() => onSelect(new Set(isAll ? [] : folders.map(folder => folder.path)))}
        />
        <span style={{marginInlineStart: 'auto'}}>{action}</span>
      </div>
      <div className="scroll" ref={scrollRef}>
        <div style={{height: virtualizer.getTotalSize(), position: 'relative'}}>
          {virtualizer.getVirtualItems().map(item => {
            const folder = folders[item.index]!;
            return (
              <div
                key={folder.path}
                className="row is-selectable"
                style={{position: 'absolute', insetInline: 0, top: item.start, height: item.size}}
                onClick={() => toggle(folder.path)}
              >
                {/* The row handles the click already. The checkbox itself is only used with the keyboard. */}
                <span onClick={event => event.stopPropagation()}>
                  <CheckboxInput
                    label={`Select ${folder.path}`}
                    isLabelHidden
                    value={selected.has(folder.path)}
                    onChange={() => toggle(folder.path)}
                  />
                </span>
                <div className="grow" title={folder.path}>
                  <Text weight="semibold">{folder.name}</Text>{' '}
                  <Text color="secondary">{folder.parent || 'in this folder'}</Text>
                </div>
                <Text color="secondary" hasTabularNumbers>
                  {folder.subfolder_count ? `with ${plural(folder.subfolder_count, 'empty folder')} in it` : ''}
                </Text>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
