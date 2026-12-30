import {useQuery} from '@tanstack/react-query';
import {Banner} from '@astryxdesign/core/Banner';
import {Button} from '@astryxdesign/core/Button';
import {Card} from '@astryxdesign/core/Card';
import {CheckboxInput} from '@astryxdesign/core/CheckboxInput';
import {Dialog, DialogHeader} from '@astryxdesign/core/Dialog';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {HStack} from '@astryxdesign/core/HStack';
import {Icon} from '@astryxdesign/core/Icon';
import {Layout, LayoutContent, LayoutFooter} from '@astryxdesign/core/Layout';
import {ProgressBar} from '@astryxdesign/core/ProgressBar';
import {Text} from '@astryxdesign/core/Text';
import {useToast} from '@astryxdesign/core/Toast';
import {VStack} from '@astryxdesign/core/VStack';
import {RotateCw, Trash2, X, type LucideIcon} from 'lucide-react';
import {useCallback, useEffect, useRef, useState, type ReactNode} from 'react';

import {activityQuery, request, type Deletion} from './api';
import {formatCount} from './format';

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

export function useNotify() {
  const showToast = useToast();
  return useCallback(
    (title: string, text = '', severity: 'info' | 'error' = 'info') =>
      showToast({
        type: severity,
        body: (
          <span className="wrap">
            <strong>{title}</strong>
            {text && `\n${text}`}
          </span>
        ),
      }),
    [showToast],
  );
}

/** Returns a function that runs an action and shows a message if it fails. It resolves to whether it worked. */
export function useRun() {
  const notify = useNotify();
  return useCallback(
    async (action: () => Promise<unknown>, errorTitle = 'That did not work'): Promise<boolean> => {
      try {
        await action();
        return true;
      } catch (error) {
        notify(errorTitle, errorMessage(error), 'error');
        return false;
      }
    },
    [notify],
  );
}

export function StatCard({label, value}: {label: string; value: string}) {
  return (
    <Card padding={3}>
      <VStack gap={0.5}>
        <Text type="supporting">{label}</Text>
        <Text size="xl" weight="semibold" hasTabularNumbers>
          {value}
        </Text>
      </VStack>
    </Card>
  );
}

export function FilePath({folder, name, path}: {folder: string; name: string; path: string}) {
  return (
    <span className="path" title={path}>
      <span>{folder && `${folder}/`}</span>
      <span>{name}</span>
    </span>
  );
}

export function Centered({children}: {children: ReactNode}) {
  return <div className="centered">{children}</div>;
}

export function Working({title, detail, value, max}: {title: string; detail?: string; value?: number; max?: number}) {
  return (
    <Centered>
      <VStack gap={2} width="min(480px, 100%)">
        <ProgressBar label={title} value={value} max={max || 1} isIndeterminate={!max} />
        <Text type="supporting" maxLines={2} wordBreak="break-all">
          {detail || '\u00a0'}
        </Text>
      </VStack>
    </Centered>
  );
}

export function LoadError({title, error, onRetry}: {title: string; error: unknown; onRetry: () => void}) {
  return (
    <Centered>
      <EmptyState
        title={title}
        description={errorMessage(error)}
        actions={<Button label="Try again" icon={<Icon icon={RotateCw} size="sm" />} onClick={onRetry} />}
      />
    </Centered>
  );
}

/** Shows how many files are deleted already. Without a deletion, it only shows that something is going on. */
export function DeletionProgress({deletion}: {deletion: Deletion | null | undefined}) {
  // A single file or folder has no progress of its own.
  const isCounted = !!deletion && deletion.total > 1;
  return (
    <VStack gap={1}>
      <ProgressBar
        label="Deleting…"
        value={isCounted ? deletion.done : 1}
        max={isCounted ? deletion.total : 1}
        isIndeterminate={!isCounted}
        hasValueLabel={isCounted}
        formatValueLabel={(value, max) => `${formatCount(value)} / ${formatCount(max)}`}
      />
      <Text type="supporting" maxLines={1} wordBreak="break-all">
        {deletion?.current_name || '\u00a0'}
      </Text>
    </VStack>
  );
}

/** Follows the deletion that is running on the server. */
function RunningDeletion() {
  // Asks more often than the rest of the app, which may not have noticed yet that something is being deleted.
  const {data} = useQuery({...activityQuery, refetchInterval: 300});
  return <DeletionProgress deletion={data?.deletion} />;
}

interface ConfirmDialogProps {
  title: string;
  message: string;
  subject: string;
  warning: string;
  actionLabel?: string;
  actionIcon?: LucideIcon;
  /** A danger that has to be agreed to by checking a box, before the action can be confirmed. */
  danger?: {title: string; text: string; consent: string};
  /** Whether to show the progress of deleting files after confirming. It continues if the dialog is closed. */
  showsDeletion?: boolean;
  onClose: () => void;
  onConfirm: () => Promise<unknown>;
}

/** Asks before anything is deleted. The title has focus, so pressing enter by accident does nothing. */
export function ConfirmDialog({
  title,
  message,
  subject,
  warning,
  actionLabel = 'Delete',
  actionIcon = Trash2,
  danger,
  showsDeletion = false,
  onClose,
  onConfirm,
}: ConfirmDialogProps) {
  const [hasAgreed, setHasAgreed] = useState(false);
  const [isRunning, setIsRunning] = useState(false);
  const isDeleting = showsDeletion && isRunning;
  const isOpen = useRef(true);
  useEffect(() => {
    isOpen.current = true;
    return () => {
      isOpen.current = false;
    };
  }, []);
  return (
    <Dialog isOpen onOpenChange={onClose} width={520} purpose="form">
      <Layout
        height="auto"
        header={<DialogHeader title={title} onOpenChange={onClose} />}
        content={
          <LayoutContent>
            <VStack gap={3}>
              <Text>{message}</Text>
              <Text weight="semibold" className="wrap">
                {subject}
              </Text>
              {danger && (
                <Banner status="error" title={danger.title} description={<span className="wrap">{danger.text}</span>} />
              )}
              <Text color="secondary" className="wrap">
                {warning}
              </Text>
              {danger && (
                <CheckboxInput label={danger.consent} value={hasAgreed} isDisabled={isRunning} onChange={setHasAgreed} />
              )}
              {isDeleting && <RunningDeletion />}
            </VStack>
          </LayoutContent>
        }
        footer={
          <LayoutFooter>
            <HStack gap={2} hAlign="end">
              <Button
                label={isDeleting ? 'Continue in background' : 'Cancel'}
                icon={isDeleting ? undefined : <Icon icon={X} size="sm" />}
                onClick={onClose}
              />
              <Button
                label={actionLabel}
                variant="destructive"
                isDisabled={danger && !hasAgreed}
                icon={<Icon icon={actionIcon} size="sm" />}
                // Not in the action, because React only shows changes made there once it is done.
                onClick={() => setIsRunning(true)}
                clickAction={async () => {
                  try {
                    await onConfirm();
                  } finally {
                    setIsRunning(false);
                  }
                  // If it was closed in the meantime, another dialog could be open by now.
                  if (isOpen.current) {
                    onClose();
                  }
                }}
              />
            </HStack>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}

/**
 * Starts a search on the server when the page is opened and follows its progress.
 *
 * Every search gets its own query, so that the result of an earlier one is never shown.
 */
export function useServerSearch<T extends {status: string}>(path: string) {
  const [searchId, setSearchId] = useState<number>();
  const [startError, setStartError] = useState<string>();

  const search = useCallback(async () => {
    setStartError(undefined);
    setSearchId(undefined);
    try {
      await request('POST', `${path}/search`);
      setSearchId(performance.now());
    } catch (error) {
      setStartError(errorMessage(error));
    }
  }, [path]);

  useEffect(() => void search(), [search]);

  const {data, error, refetch} = useQuery({
    queryKey: ['server-search', path, searchId],
    queryFn: () => request<T>('GET', path),
    enabled: searchId !== undefined,
    refetchInterval: ({state}) => (state.data?.status === 'searching' || state.data?.status === 'deleting' ? 400 : false),
    gcTime: 0,
  });
  return {data, error: startError ?? (error ? errorMessage(error) : undefined), search, refetch};
}
