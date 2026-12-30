import {useQuery, useQueryClient} from '@tanstack/react-query';
import {Banner} from '@astryxdesign/core/Banner';
import {Button} from '@astryxdesign/core/Button';
import {HStack} from '@astryxdesign/core/HStack';
import {Icon} from '@astryxdesign/core/Icon';
import {ProgressBar} from '@astryxdesign/core/ProgressBar';
import {Square} from 'lucide-react';
import {useEffect, useRef, useState} from 'react';

import {activityQuery, request, type Activity, type Conversion} from './api';
import {ConfirmDialog, DeletionProgress, useNotify, useRun} from './components';
import {formatCount, formatDuration} from './format';

/** Shows the messages of the server once, and loads everything again when background work has changed the index. */
export function useActivityEffects() {
  const {data} = useQuery(activityQuery);
  const queryClient = useQueryClient();
  const notify = useNotify();
  const seen = useRef<{messageId: number; revision: number}>(undefined);

  useEffect(() => {
    if (!data) {
      return;
    }
    const lastId = data.messages.at(-1)?.id ?? 0;
    const previous = seen.current;
    seen.current = {messageId: lastId, revision: data.revision};
    if (!previous) {
      return; // Messages from before the page was opened are old news.
    }
    // The ids start again when the server was restarted.
    const lastSeenId = lastId < previous.messageId ? 0 : previous.messageId;
    for (const message of data.messages) {
      if (message.id > lastSeenId) {
        notify(message.title, message.text, message.severity);
      }
    }
    if (data.revision !== previous.revision) {
      void queryClient.invalidateQueries({predicate: query => query.queryKey[0] !== 'activity'});
    }
  }, [data, notify, queryClient]);
}

/** Results that stay visible until they are dismissed. */
export function Notices() {
  const {data} = useQuery(activityQuery);
  const queryClient = useQueryClient();
  const run = useRun();

  function dismiss(id: number) {
    queryClient.setQueryData<Activity>(
      activityQuery.queryKey,
      activity => activity && {...activity, notices: activity.notices.filter(notice => notice.id !== id)},
    );
    void run(() => request('DELETE', `/notices/${id}`));
  }

  return data?.notices.map(notice => (
    <Banner
      key={notice.id}
      status={notice.severity === 'error' ? 'error' : 'success'}
      title={notice.title}
      description={<span className="wrap">{notice.text}</span>}
      isDismissable
      onDismiss={() => dismiss(notice.id)}
    />
  ));
}

/** The progress of everything that runs in the background. */
export function ActivityPanel({activity}: {activity: Activity}) {
  return (
    <div className="activity">
      {activity.indexing.map(({source_id, source_name, done, total}) => (
        <ProgressBar
          key={source_id}
          label={total === null ? `Indexing ${source_name}: listing files…` : `Indexing ${source_name}`}
          value={total ? done : 1}
          max={total || 1}
          isIndeterminate={total === null}
          hasValueLabel
          formatValueLabel={() => `${formatCount(done)} / ${formatCount(total ?? 0)} files`}
        />
      ))}
      {activity.deletion && <DeletionProgress deletion={activity.deletion} />}
      {activity.conversion && <ConversionProgress conversion={activity.conversion} />}
    </div>
  );
}

function ConversionProgress({conversion}: {conversion: Conversion}) {
  const [isAsking, setIsAsking] = useState(false);
  const queryClient = useQueryClient();
  const run = useRun();
  const {dvd_name, number, count, progress, eta_seconds, is_stopping} = conversion;
  const eta = eta_seconds === null ? '' : ` · ${formatDuration(eta_seconds)} left`;

  return (
    <HStack gap={3} vAlign="center">
      <div className="grow">
        <ProgressBar
          label={`Converting DVD ${number} of ${count}: ${dvd_name}`}
          value={progress}
          max={1}
          hasValueLabel
          formatValueLabel={() => `${Math.floor(progress * 100)}%${eta}`}
        />
      </div>
      <Button
        label={is_stopping ? 'Stopping…' : 'Stop'}
        size="sm"
        icon={<Icon icon={Square} size="sm" />}
        isDisabled={is_stopping}
        onClick={() => setIsAsking(true)}
      />
      {isAsking && (
        <ConfirmDialog
          title="Stop converting"
          message="DVDs are still being converted."
          subject="The progress of the current DVD will be lost."
          warning="Its folder is kept, and so are the DVDs that were not started yet."
          actionLabel="Stop"
          actionIcon={Square}
          onClose={() => setIsAsking(false)}
          onConfirm={() =>
            run(async () => {
              await request('POST', '/conversion/stop');
              await queryClient.invalidateQueries(activityQuery);
            })
          }
        />
      )}
    </HStack>
  );
}
