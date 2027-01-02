import {useQuery} from '@tanstack/react-query';
import {Button} from '@astryxdesign/core/Button';
import {Dialog, DialogHeader} from '@astryxdesign/core/Dialog';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {HStack} from '@astryxdesign/core/HStack';
import {Icon} from '@astryxdesign/core/Icon';
import {IconButton} from '@astryxdesign/core/IconButton';
import {Layout, LayoutContent, LayoutFooter} from '@astryxdesign/core/Layout';
import {Text} from '@astryxdesign/core/Text';
import {ChevronLeft, ChevronRight, Download, ExternalLink, FolderOpen} from 'lucide-react';
import {useState, type KeyboardEvent} from 'react';

import {downloadFile, fileParameters, request, sourcesQuery, type FileLocation, type FilePreview} from './api';
import {Centered, LoadError, useRun, Working} from './components';
import {formatCount, formatDate, formatSize} from './format';

interface PreviewDialogProps {
  file: FileLocation;
  /** What can be gone through with the arrow keys. */
  files: FileLocation[];
  onChange: (file: FileLocation | undefined) => void;
}

/** Shows what is in a file, as far as the browser can do that. */
export function PreviewDialog({file, files, onChange}: PreviewDialogProps) {
  const run = useRun();
  const source = useQuery(sourcesQuery).data?.find(({id}) => id === file.source_id);
  const {data, error, refetch} = useQuery({
    queryKey: ['preview', file.source_id, file.folder, file.name],
    queryFn: () => request<FilePreview>('GET', `/sources/${file.source_id}/files/preview?${fileParameters(file)}`),
    // The file can change at any time, and its text can be long.
    gcTime: 0,
  });
  const index = files.findIndex(
    other => other.source_id === file.source_id && other.folder === file.folder && other.name === file.name,
  );
  const previous = index > 0 ? files[index - 1] : undefined;
  const next = index >= 0 ? files[index + 1] : undefined;
  const contentUrl = `/api/sources/${file.source_id}/files/content?${fileParameters(file)}`;
  const close = () => onChange(undefined);

  function handleKey(event: KeyboardEvent) {
    // Players use the arrow keys themselves, and long lines and zoomed images are scrolled with them.
    const isUsed = event.target instanceof Element && event.target.closest('video, audio, .preview-text, .is-zoomed');
    const target = event.key === 'ArrowLeft' ? previous : event.key === 'ArrowRight' ? next : undefined;
    if (target && !isUsed && !event.altKey && !event.ctrlKey && !event.metaKey && !event.shiftKey) {
      event.preventDefault();
      onChange(target);
    }
  }

  const details = [
    source?.name,
    file.folder,
    data && formatSize(data.size_bytes),
    data && data.modified > 0 && formatDate(data.modified),
  ];
  return (
    <Dialog isOpen onOpenChange={close} width="min(1200px, 95vw)" maxHeight="95dvh" onKeyDown={handleKey}>
      <Layout
        height="auto"
        header={
          <DialogHeader
            title={<span className="wrap">{file.name}</span>}
            subtitle={<span className="wrap">{details.filter(Boolean).join(' · ')}</span>}
            onOpenChange={close}
            hasDivider
          />
        }
        content={
          <LayoutContent padding={0} isScrollable={false}>
            <div className="preview">
              {error ? (
                <LoadError title="Could not open the file" error={error} onRetry={() => void refetch()} />
              ) : !data ? (
                <Working title="Opening the file…" />
              ) : (
                // The key makes sure that nothing of the last file is kept, like that it could not be shown.
                <Content key={contentUrl} name={file.name} preview={data} url={contentUrl} />
              )}
            </div>
          </LayoutContent>
        }
        footer={
          <LayoutFooter hasDivider>
            <HStack gap={2} vAlign="center" hAlign="between" wrap="wrap">
              <HStack gap={2} vAlign="center">
                <IconButton
                  label="Previous file"
                  tooltip="Previous file (←)"
                  variant="ghost"
                  icon={<Icon icon={ChevronLeft} size="sm" />}
                  isDisabled={!previous}
                  onClick={() => onChange(previous)}
                />
                <Text color="secondary" hasTabularNumbers>
                  {index >= 0 && `${formatCount(index + 1)} of ${formatCount(files.length)}`}
                </Text>
                <IconButton
                  label="Next file"
                  tooltip="Next file (→)"
                  variant="ghost"
                  icon={<Icon icon={ChevronRight} size="sm" />}
                  isDisabled={!next}
                  onClick={() => onChange(next)}
                />
              </HStack>
              <HStack gap={2}>
                {data && data.kind !== 'text' && data.kind !== 'none' && (
                  <Button
                    label="Open in new tab"
                    icon={<Icon icon={ExternalLink} size="sm" />}
                    // Not a page of the app, so the router must not handle it.
                    as="a"
                    href={contentUrl}
                    target="_blank"
                    rel="noopener noreferrer"
                  />
                )}
                {source?.is_remote && (
                  <Button label="Download" icon={<Icon icon={Download} size="sm" />} onClick={() => downloadFile(file)} />
                )}
                {source && !source.is_remote && (
                  <Button
                    label="View in file manager"
                    icon={<Icon icon={FolderOpen} size="sm" />}
                    onClick={() =>
                      void run(
                        () => request('POST', `/sources/${source.id}/files/show`, {folder: file.folder, name: file.name}),
                        'Could not show file',
                      )
                    }
                  />
                )}
              </HStack>
            </HStack>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}

function Content({name, preview, url}: {name: string; preview: FilePreview; url: string}) {
  const [hasFailed, setHasFailed] = useState(false);
  const [isZoomed, setIsZoomed] = useState(false);
  const fail = () => setHasFailed(true);

  if (hasFailed) {
    return <Unavailable description="The file is damaged, could not be loaded, or has a format that your browser does not support." />;
  }
  switch (preview.kind) {
    case 'image':
      return (
        <button
          type="button"
          className={isZoomed ? 'preview-image is-zoomed' : 'preview-image'}
          aria-label={isZoomed ? 'Fit the image to the window' : 'Show the image in its original size'}
          onClick={() => setIsZoomed(!isZoomed)}
        >
          <img src={url} alt={name} onError={fail} />
        </button>
      );
    case 'pdf':
      // Phones often have no viewer for PDFs in pages.
      return navigator.pdfViewerEnabled ? (
        <iframe className="preview-frame" src={url} title={name} />
      ) : (
        <Unavailable description="Your browser cannot show PDFs inside of a page. Open it in a new tab instead." />
      );
    case 'video':
      return <video className="preview-video" src={url} controls autoPlay onError={fail} />;
    case 'audio':
      return (
        <Centered>
          <audio src={url} controls autoPlay onError={fail} />
        </Centered>
      );
    case 'text':
      return preview.text ? (
        <>
          <pre className="preview-text" tabIndex={0}>
            {preview.text}
          </pre>
          {preview.is_truncated && (
            <div className="preview-note">
              <Text type="supporting">Only the beginning is shown, because the file is too long.</Text>
            </div>
          )}
        </>
      ) : (
        <Unavailable title="Nothing to show" description="This file is empty." />
      );
    case 'none':
      return <Unavailable description="Images, PDFs, videos, audio and text files can be shown here." />;
  }
}

function Unavailable({title = 'This file cannot be shown', description}: {title?: string; description: string}) {
  return (
    <Centered>
      <EmptyState title={title} description={description} />
    </Centered>
  );
}
