import {useQuery} from '@tanstack/react-query';
import {Icon} from '@astryxdesign/core/Icon';
import {IconButton} from '@astryxdesign/core/IconButton';
import {Text} from '@astryxdesign/core/Text';
import {X} from 'lucide-react';
import {useEffect, useRef} from 'react';

import {remoteLogQuery, type RemoteLogEntry} from './api';
import {errorMessage} from './components';

const ICONS: Record<RemoteLogEntry['status'], string> = {running: '⟳', done: '✔', failed: '✖', stopped: '■'};

/** Shows the commands and requests on servers, for finding problems. */
export function RemoteConsole({onClose}: {onClose: () => void}) {
  const {data: entries, error} = useQuery(remoteLogQuery);
  const list = useRef<HTMLDivElement>(null);
  const isFollowing = useRef(true);

  // Only follows new entries if the user has not scrolled up to read older ones.
  useEffect(() => {
    if (list.current && isFollowing.current) {
      list.current.scrollTop = list.current.scrollHeight;
    }
  }, [entries]);

  return (
    <section className="console" aria-label="Server console">
      <div className="panel-bar">
        <div className="grow">
          <Text weight="semibold">Server console</Text>
        </div>
        <IconButton
          label="Hide server console"
          tooltip="Hide"
          size="sm"
          variant="ghost"
          icon={<Icon icon={X} size="sm" />}
          onClick={onClose}
        />
      </div>
      <div
        className="console-lines"
        ref={list}
        tabIndex={0}
        onScroll={({currentTarget: {scrollTop, scrollHeight, clientHeight}}) => {
          isFollowing.current = scrollHeight - scrollTop - clientHeight < 24;
        }}
      >
        {error && <div className="is-failed">{errorMessage(error)}</div>}
        {entries?.length === 0 && 'Nothing was run on a server since filemanager was started.'}
        {entries?.map(entry => (
          <div key={entry.id}>
            <span className="is-dim">{new Date(entry.started * 1000).toLocaleTimeString('en-GB')} </span>
            <span className={`is-${entry.status}`} role="img" aria-label={entry.status}>
              {ICONS[entry.status]}
            </span>
            <span className="is-dim">
              {' '}
              {entry.seconds.toFixed(2)}s {entry.server}{' '}
            </span>
            {entry.command}
            {entry.detail && <span className={entry.status === 'failed' ? 'is-failed' : 'is-dim'}> → {entry.detail}</span>}
          </div>
        ))}
      </div>
    </section>
  );
}
