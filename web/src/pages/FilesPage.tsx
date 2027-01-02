import {useQuery, useQueryClient} from '@tanstack/react-query';
import {useNavigate, useSearch} from '@tanstack/react-router';
import {useVirtualizer} from '@tanstack/react-virtual';
import {Banner} from '@astryxdesign/core/Banner';
import {BreadcrumbItem, Breadcrumbs} from '@astryxdesign/core/Breadcrumbs';
import {Button} from '@astryxdesign/core/Button';
import {CheckboxInput} from '@astryxdesign/core/CheckboxInput';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {HStack} from '@astryxdesign/core/HStack';
import {Icon} from '@astryxdesign/core/Icon';
import {IconButton} from '@astryxdesign/core/IconButton';
import {Text} from '@astryxdesign/core/Text';
import {CornerLeftUp, Download, Eye, File, FileQuestionMark, FileSymlink, Folder, FolderOpen, RefreshCw, Trash2, type LucideIcon} from 'lucide-react';
import {useRef, useState} from 'react';

import {downloadFile, request, type DeletedItems, type FileLocation, type FolderItem, type FolderItems} from '../api';
import {Centered, ConfirmDialog, LoadError, useNotify, useRun, Working} from '../components';
import {formatCount, formatDate, formatSize, plural, sum} from '../format';
import {PreviewDialog} from '../preview';
import {useSource} from './SourcePage';

const ICONS: Record<FolderItem['kind'], LucideIcon> = {folder: Folder, file: File, link: FileSymlink, other: FileQuestionMark};

/** Browses the files and folders of a source as they are on disk right now, whether they are indexed or not. */
export function FilesPage() {
  const {folder = ''} = useSearch({from: '/sources/$sourceId/files'});
  // The key makes sure that nothing selected in one folder is kept for the next one.
  return <FolderView key={folder} folder={folder} />;
}

function FolderView({folder}: {folder: string}) {
  const source = useSource();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const run = useRun();
  const notify = useNotify();
  const [selection, setSelection] = useState<ReadonlySet<string>>(new Set());
  const [asking, setAsking] = useState<FolderItem[]>();
  const [previewed, setPreviewed] = useState<FileLocation>();
  const {data, error, isFetching, refetch} = useQuery({
    queryKey: ['files', source.id, folder],
    queryFn: () => request<FolderItems>('GET', `/sources/${source.id}/files?folder=${encodeURIComponent(folder)}`),
  });

  const parts = folder ? folder.split('/') : [];
  const items = data?.items ?? [];
  // The folder can change in the background, so only what is still in it counts as selected.
  const selected = items.filter(item => selection.has(item.name));

  const locate = (name: string): FileLocation => ({source_id: source.id, folder, name});

  function open(path: string) {
    void navigate({
      to: '/sources/$sourceId/files',
      params: {sourceId: String(source.id)},
      search: path ? {folder: path} : {},
    });
  }

  function show(name: string) {
    void run(() => request('POST', `/sources/${source.id}/files/show`, {folder, name}), 'Could not show file');
  }

  async function deleteItems(chosen: FolderItem[]) {
    await run(async () => {
      const {deleted, failed} = await request<DeletedItems>('POST', `/sources/${source.id}/files/delete`, {
        folder,
        items: chosen.map(({name, kind}) => ({name, is_folder: kind === 'folder'})),
      });
      if (deleted.length) {
        notify(`Deleted ${deleted.length === 1 ? deleted[0] : plural(deleted.length, 'item')}`);
      }
      const [first] = failed;
      if (first) {
        const more = failed.length > 1 ? `\n… and ${formatCount(failed.length - 1)} more` : '';
        notify('Could not delete everything', `${first.name}\n${first.reason}${more}`, 'error');
      }
      setSelection(new Set());
    }, 'Could not delete the files');
    // Something can be gone even after an error. All other pages can contain the files too.
    void queryClient.invalidateQueries({predicate: query => query.queryKey[0] !== 'activity'});
  }

  return (
    <>
      <div className="panel">
        <div className="panel-bar">
          <IconButton
            label="Up"
            tooltip="Up"
            size="sm"
            variant="ghost"
            icon={<Icon icon={CornerLeftUp} size="sm" />}
            isDisabled={!folder}
            onClick={() => open(parts.slice(0, -1).join('/'))}
          />
          <div className="grow">
            <Breadcrumbs label="Folder">
              {[source.name, ...parts].map((name, index) => (
                <BreadcrumbItem
                  key={index}
                  isCurrent={index === parts.length}
                  onClick={index === parts.length ? undefined : () => open(parts.slice(0, index).join('/'))}
                >
                  {name}
                </BreadcrumbItem>
              ))}
            </Breadcrumbs>
          </div>
          <HStack gap={2} vAlign="center">
            <IconButton
              label="Reload"
              tooltip="Reload"
              size="sm"
              variant="ghost"
              icon={<Icon icon={RefreshCw} size="sm" />}
              isDisabled={isFetching}
              onClick={() => void refetch()}
            />
            <Button
              label="Delete selected…"
              variant="destructive"
              icon={<Icon icon={Trash2} size="sm" />}
              isDisabled={!selected.length}
              onClick={() => setAsking(selected)}
            />
          </HStack>
        </div>
        {!!data?.unreadable_count && (
          <Banner
            status="warning"
            title={`${plural(data.unreadable_count, 'item')} not shown`}
            description="Their names are not valid UTF-8. Deleting this folder would delete them too."
          />
        )}
        {error ? (
          <LoadError title="Could not open the folder" error={error} onRetry={() => void refetch()} />
        ) : !data ? (
          <Working title="Opening the folder…" />
        ) : !items.length ? (
          <Centered>
            <EmptyState title="Nothing to show" description="There are no files or folders in here." />
          </Centered>
        ) : (
          <ItemList
            items={items}
            selected={selected}
            onSelect={setSelection}
            onOpen={name => open([...parts, name].join('/'))}
            onPreview={name => setPreviewed(locate(name))}
            onShow={source.is_remote ? undefined : show}
            onDownload={source.is_remote ? name => downloadFile(locate(name)) : undefined}
            onDelete={item => setAsking([item])}
          />
        )}
      </div>
      {previewed && (
        <PreviewDialog
          file={previewed}
          // Links are not followed, so they cannot be opened.
          files={items.filter(item => item.kind === 'file').map(item => locate(item.name))}
          onChange={setPreviewed}
        />
      )}
      {asking && (
        <ConfirmDialog
          title={asking.length > 1 ? 'Delete selected items' : asking[0]?.kind === 'folder' ? 'Delete folder' : 'Delete file'}
          message={`${asking.length > 1 ? 'These' : 'This'} will be deleted from ${source.is_remote ? 'the server' : 'disk'} and removed from the index:`}
          subject={describe(asking, folder)}
          warning={
            asking.some(item => item.kind === 'folder')
              ? 'Folders are deleted with everything in them. This cannot be undone.'
              : 'This cannot be undone.'
          }
          showsDeletion
          onClose={() => setAsking(undefined)}
          onConfirm={() => deleteItems(asking)}
        />
      )}
    </>
  );
}

function describe(items: FolderItem[], folder: string): string {
  const [first] = items;
  if (items.length === 1 && first) {
    const path = folder ? `${folder}/${first.name}` : first.name;
    return first.kind === 'folder' ? `${path}/` : `${path} (${formatSize(first.size_bytes)})`;
  }
  const files = items.filter(item => item.kind !== 'folder');
  const folders = items.length - files.length;
  return [
    folders ? plural(folders, 'folder') : '',
    files.length ? `${plural(files.length, 'file')} (${formatSize(sum(files, file => file.size_bytes))})` : '',
  ]
    .filter(Boolean)
    .join(' and ');
}

interface ItemListProps {
  items: FolderItem[];
  selected: FolderItem[];
  onSelect: (names: ReadonlySet<string>) => void;
  onOpen: (name: string) => void;
  onPreview: (name: string) => void;
  /** Only for sources on this computer. */
  onShow?: (name: string) => void;
  /** Only for remote sources. */
  onDownload?: (name: string) => void;
  onDelete: (item: FolderItem) => void;
}

/** Only renders the rows that are visible, since a folder can have many thousands. */
function ItemList({items, selected, onSelect, onOpen, onPreview, onShow, onDownload, onDelete}: ItemListProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const names = new Set(selected.map(item => item.name));
  const isAll = selected.length === items.length;
  const virtualizer = useVirtualizer({
    count: items.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 40,
    getItemKey: index => items[index]!.name,
    overscan: 10,
  });

  function toggle(name: string) {
    const changed = new Set(names);
    if (!changed.delete(name)) {
      changed.add(name);
    }
    onSelect(changed);
  }

  return (
    <>
      <div className="panel-bar">
        <CheckboxInput
          label={selected.length ? `${formatCount(selected.length)} of ${plural(items.length, 'item')} selected` : plural(items.length, 'item')}
          value={isAll ? true : selected.length ? 'indeterminate' : false}
          onChange={() => onSelect(new Set(isAll ? [] : items.map(item => item.name)))}
        />
      </div>
      <div className="scroll" ref={scrollRef}>
        <div style={{height: virtualizer.getTotalSize(), position: 'relative'}}>
          {virtualizer.getVirtualItems().map(row => {
            const item = items[row.index]!;
            const isFolder = item.kind === 'folder';
            return (
              <div
                key={row.key}
                className="row is-selectable"
                style={{position: 'absolute', insetInline: 0, top: row.start, height: row.size}}
                onClick={() => (isFolder ? onOpen(item.name) : toggle(item.name))}
              >
                <span onClick={event => event.stopPropagation()}>
                  <CheckboxInput
                    label={`Select ${item.name}`}
                    isLabelHidden
                    value={names.has(item.name)}
                    onChange={() => toggle(item.name)}
                  />
                </span>
                <Icon icon={ICONS[item.kind]} size="sm" color={isFolder ? 'accent' : 'secondary'} />
                <div className="grow" title={item.name}>
                  {isFolder ? (
                    // The row handles the click already, including the one that a button gets from the keyboard.
                    <button type="button" className="item-name is-folder">
                      {item.name}
                    </button>
                  ) : item.kind === 'file' ? (
                    <button
                      type="button"
                      className="item-name"
                      onClick={event => {
                        // The rest of the row selects the file.
                        event.stopPropagation();
                        onPreview(item.name);
                      }}
                    >
                      {item.name}
                    </button>
                  ) : (
                    <Text maxLines={1} wordBreak="break-all">
                      {item.name}
                    </Text>
                  )}
                </div>
                <Text color="secondary" hasTabularNumbers>
                  {item.modified > 0 ? formatDate(item.modified) : ''}
                </Text>
                <Text className="fixed-number" hasTabularNumbers>
                  {isFolder ? '' : formatSize(item.size_bytes)}
                </Text>
                <span className="row-actions" onClick={event => event.stopPropagation()}>
                  {item.kind === 'file' && (
                    <IconButton
                      label={`Preview ${item.name}`}
                      tooltip="Preview"
                      size="sm"
                      variant="ghost"
                      icon={<Icon icon={Eye} size="sm" />}
                      onClick={() => onPreview(item.name)}
                    />
                  )}
                  {onShow && !isFolder && (
                    <IconButton
                      label={`View ${item.name} in the file manager`}
                      tooltip="View in file manager"
                      size="sm"
                      variant="ghost"
                      icon={<Icon icon={FolderOpen} size="sm" />}
                      onClick={() => onShow(item.name)}
                    />
                  )}
                  {/* Links are not followed, so there is nothing to download. */}
                  {onDownload && item.kind === 'file' && (
                    <IconButton
                      label={`Download ${item.name}`}
                      tooltip="Download"
                      size="sm"
                      variant="ghost"
                      icon={<Icon icon={Download} size="sm" />}
                      onClick={() => onDownload(item.name)}
                    />
                  )}
                  <IconButton
                    label={`Delete ${item.name}`}
                    tooltip="Delete"
                    size="sm"
                    variant="ghost"
                    icon={<Icon icon={Trash2} size="sm" color="error" />}
                    onClick={() => onDelete(item)}
                  />
                </span>
              </div>
            );
          })}
        </div>
      </div>
    </>
  );
}
