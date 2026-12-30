import {useQueryClient} from '@tanstack/react-query';
import {useNavigate} from '@tanstack/react-router';
import {MoreMenu} from '@astryxdesign/core/MoreMenu';
import {RotateCcw, ScanText, Trash2} from 'lucide-react';
import {useState} from 'react';

import {activityQuery, request, sourcesQuery, useIndexProgress, useIsOcrInstalled, type Source} from './api';
import {ConfirmDialog, useNotify, useRun} from './components';
import {plural} from './format';

export function useStartIndexing() {
  const queryClient = useQueryClient();
  const run = useRun();
  return (source: Source) =>
    run(async () => {
      await request('POST', `/sources/${source.id}/index`);
      await queryClient.invalidateQueries(activityQuery);
    }, `Could not index ${source.name}`);
}

export function useChangeOcr() {
  const queryClient = useQueryClient();
  const run = useRun();
  const notify = useNotify();
  return async (source: Source, enabled: boolean) => {
    const changed = await run(async () => {
      await request('PUT', `/sources/${source.id}/ocr`, {enabled});
      await queryClient.invalidateQueries(sourcesQuery);
    }, `Could not change ${source.name}`);
    if (changed) {
      notify(
        `${source.is_remote ? 'Reading text' : 'OCR'} ${enabled ? 'enabled' : 'disabled'} for ${source.name}`,
        `Applies to newly indexed ${source.is_remote ? 'PDFs and images' : 'images'}. Files already in the index stay as they are.`,
      );
    }
  };
}

/** The less common actions of a source. */
export function SourceMenu({source}: {source: Source}) {
  const [asking, setAsking] = useState<'reset' | 'delete'>();
  const isIndexing = useIndexProgress(source.id) !== undefined;
  const isOcrInstalled = useIsOcrInstalled();
  const changeOcr = useChangeOcr();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const notify = useNotify();
  const run = useRun();
  const turn = source.ocr_enabled ? 'off' : 'on';
  const ocrLabel = source.is_remote ? `Turn reading text ${turn}` : isOcrInstalled ? `Turn OCR ${turn}` : 'OCR is not installed';
  const subject = `${source.name} (${plural(source.file_count, 'indexed file')})\n${source.path}`;

  async function reset() {
    const isDone = await run(() => request('DELETE', `/sources/${source.id}/index`), `Could not reset ${source.name}`);
    if (isDone) {
      notify(`Reset ${source.name}`, 'Index it again to find its files.');
      await queryClient.invalidateQueries();
    }
  }

  async function remove() {
    const isDone = await run(() => request('DELETE', `/sources/${source.id}`), `Could not delete ${source.name}`);
    if (isDone) {
      notify(`Deleted ${source.name}`, 'The files on disk were kept.');
      await navigate({to: '/'});
      await queryClient.invalidateQueries(sourcesQuery);
    }
  }

  return (
    <>
      <MoreMenu
        label={`More actions for ${source.name}`}
        alignment="end"
        items={[
          {
            label: ocrLabel,
            icon: ScanText,
            isDisabled: isIndexing || !(isOcrInstalled || source.is_remote),
            onClick: () => void changeOcr(source, !source.ocr_enabled),
          },
          {
            label: 'Reset index…',
            icon: RotateCcw,
            isDisabled: isIndexing || source.file_count === 0,
            onClick: () => setAsking('reset'),
          },
          {type: 'divider'},
          {
            label: 'Delete source…',
            icon: Trash2,
            variant: 'destructive',
            isDisabled: isIndexing,
            onClick: () => setAsking('delete'),
          },
        ]}
      />
      {asking === 'reset' && (
        <ConfirmDialog
          title="Reset index"
          message="All files of this source will be removed from the index:"
          subject={subject}
          warning="The source and the files on disk are kept. Indexing it again can take a while."
          actionLabel="Reset"
          actionIcon={RotateCcw}
          onClose={() => setAsking(undefined)}
          onConfirm={reset}
        />
      )}
      {asking === 'delete' && (
        <ConfirmDialog
          title="Delete source"
          message="This source will be removed from the index:"
          subject={subject}
          warning="The files on disk are kept. To get the source back, add and index it again."
          onClose={() => setAsking(undefined)}
          onConfirm={remove}
        />
      )}
    </>
  );
}
