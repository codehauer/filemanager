import {keepPreviousData, useQuery, useQueryClient} from '@tanstack/react-query';
import {useNavigate} from '@tanstack/react-router';
import {Button} from '@astryxdesign/core/Button';
import {CheckboxInput} from '@astryxdesign/core/CheckboxInput';
import {Dialog, DialogHeader} from '@astryxdesign/core/Dialog';
import {HStack} from '@astryxdesign/core/HStack';
import {Icon} from '@astryxdesign/core/Icon';
import {Layout, LayoutContent, LayoutFooter} from '@astryxdesign/core/Layout';
import {List, ListItem} from '@astryxdesign/core/List';
import {Text} from '@astryxdesign/core/Text';
import {SegmentedControl, SegmentedControlItem} from '@astryxdesign/core/SegmentedControl';
import {TextInput} from '@astryxdesign/core/TextInput';
import {VStack} from '@astryxdesign/core/VStack';
import {Check, CornerLeftUp, Folder, FolderOpen, House, KeyRound, Plus, Save, X, type LucideIcon} from 'lucide-react';
import {useState, type ReactNode} from 'react';

import {ApiError, OCR_MISSING_MESSAGE, request, sourcesQuery, useIsOcrInstalled, type FolderListing, type RemoteProtocol, type Settings, type Source} from './api';
import {ConfirmDialog, errorMessage, useNotify} from './components';

interface FormDialogProps {
  title: string;
  subtitle?: string;
  submitLabel: string;
  submitIcon: LucideIcon;
  error: string | undefined;
  children: ReactNode;
  onClose: () => void;
  onSubmit: () => Promise<void>;
}

function FormDialog({title, subtitle, submitLabel, submitIcon, error, children, onClose, onSubmit}: FormDialogProps) {
  return (
    <Dialog isOpen onOpenChange={onClose} width={560} purpose="form">
      <Layout
        height="auto"
        header={<DialogHeader title={title} subtitle={subtitle} onOpenChange={onClose} />}
        content={
          <LayoutContent>
            <VStack gap={4}>
              {children}
              {error && (
                <span className="wrap" role="alert" style={{color: 'var(--color-text-error)'}}>
                  {error}
                </span>
              )}
            </VStack>
          </LayoutContent>
        }
        footer={
          <LayoutFooter>
            <HStack gap={2} hAlign="end">
              <Button label="Cancel" icon={<Icon icon={X} size="sm" />} onClick={onClose} />
              <Button label={submitLabel} variant="primary" icon={<Icon icon={submitIcon} size="sm" />} clickAction={onSubmit} />
            </HStack>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}

const DEFAULT_PORTS: Record<RemoteProtocol, string> = {ssh: '23', webdav: '443'};

export function AddSourceDialog({onClose}: {onClose: () => void}) {
  const [name, setName] = useState('');
  const [path, setPath] = useState('');
  const isOcrInstalled = useIsOcrInstalled();
  const [isOcrWanted, setIsOcrWanted] = useState(true);
  const isOcrEnabled = isOcrInstalled && isOcrWanted;
  const [location, setLocation] = useState<'local' | RemoteProtocol>('local');
  const isRemote = location !== 'local';
  const isNextcloud = location === 'webdav';
  const [remote, setRemote] = useState({host: '', port: '23', username: '', password: ''});
  const [isReadingText, setIsReadingText] = useState(false);
  const [fingerprint, setFingerprint] = useState<string>();
  const [error, setError] = useState<string>();
  const [isBrowsing, setIsBrowsing] = useState(false);
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const notify = useNotify();

  async function submit(trustedFingerprint?: string) {
    setError(undefined);
    const port = Number(remote.port);
    if (isRemote && !(Number.isInteger(port) && port >= 1 && port <= 65535)) {
      setError('Please enter a port between 1 and 65535.');
      return;
    }
    try {
      const source = await request<Source>('POST', '/sources', {
        name,
        path,
        ocr_enabled: isRemote ? isReadingText : isOcrEnabled,
        remote: isRemote ? {...remote, protocol: location, port, trusted_fingerprint: trustedFingerprint} : undefined,
      });
      await queryClient.invalidateQueries(sourcesQuery);
      onClose();
      notify(`Added ${source.name}`, 'Index it to find its files.');
      await navigate({to: '/sources/$sourceId', params: {sourceId: String(source.id)}});
    } catch (caught) {
      if (caught instanceof ApiError && caught.fingerprint) {
        setFingerprint(caught.fingerprint);
      } else {
        setError(errorMessage(caught));
      }
    }
  }

  function chooseFolder(folder: string) {
    setIsBrowsing(false);
    setPath(folder);
    setError(undefined);
    // Suggest the folder's name as the source name unless one was entered already.
    if (!name.trim()) {
      setName(folder.split('/').at(-1) ?? '');
    }
  }

  return (
    <>
      <FormDialog
        title="Add source"
        subtitle="A source is a folder whose files get indexed."
        submitLabel="Add source"
        submitIcon={Plus}
        error={error}
        onClose={onClose}
        onSubmit={() => submit()}
      >
        <SegmentedControl
          label="Where the folder is"
          value={location}
          onChange={value => {
            const chosen = value as typeof location;
            setLocation(chosen);
            if (chosen !== 'local') {
              setRemote({...remote, port: DEFAULT_PORTS[chosen]});
            }
            setError(undefined);
          }}
        >
          <SegmentedControlItem value="local" label="This computer" />
          <SegmentedControlItem value="ssh" label="SSH / Storage Box" />
          <SegmentedControlItem value="webdav" label="Nextcloud / Storage Share" />
        </SegmentedControl>
        {isRemote && (
          <>
            <HStack gap={2}>
              <div className="grow">
                <TextInput
                  label="Server"
                  placeholder={isNextcloud ? 'e.g. nx12345.your-storageshare.de' : 'e.g. u12345.your-storagebox.de'}
                  value={remote.host}
                  onChange={host => setRemote({...remote, host})}
                />
              </div>
              <TextInput label="Port" width={96} value={remote.port} onChange={port => setRemote({...remote, port})} />
            </HStack>
            <TextInput
              label="User name"
              placeholder={isNextcloud ? 'Your user name in Nextcloud' : 'e.g. u12345'}
              value={remote.username}
              onChange={username => setRemote({...remote, username})}
            />
            <TextInput
              label={isNextcloud ? 'App password' : 'Password'}
              type="password"
              description={
                isNextcloud
                  ? 'Create one in Nextcloud in the security settings of your account. It is kept in the keyring of your system.'
                  : 'Leave empty to use your SSH key. Passwords are kept in the keyring of your system.'
              }
              value={remote.password}
              onChange={password => setRemote({...remote, password})}
              onEnter={() => void submit()}
            />
          </>
        )}
        <HStack gap={2} vAlign="end">
          <div className="grow">
            <TextInput
              label="Folder"
              placeholder={isRemote ? (isNextcloud ? 'Leave empty for all files' : 'Leave empty for the home folder') : 'e.g. ~/Downloads'}
              value={path}
              onChange={setPath}
              onEnter={() => void submit()}
            />
          </div>
          {!isRemote && <Button label="Browse…" icon={<Icon icon={FolderOpen} size="sm" />} onClick={() => setIsBrowsing(true)} />}
        </HStack>
        <TextInput
          label="Name"
          placeholder="e.g. Local Downloads Folder"
          value={name}
          onChange={setName}
          onEnter={() => void submit()}
        />
        {isRemote ? (
          <CheckboxInput
            label="Read text in PDFs and images"
            description={
              isNextcloud
                ? 'Needed for searching. Downloads these files one by one while indexing. Others are only downloaded if the server cannot hash them.'
                : 'Needed for searching. Downloads these files one by one while indexing. Nothing else is downloaded.'
            }
            value={isReadingText}
            onChange={setIsReadingText}
          />
        ) : (
          <CheckboxInput
            label="Read text in images (OCR)"
            description={isOcrInstalled ? 'Makes indexing slower.' : OCR_MISSING_MESSAGE}
            value={isOcrEnabled}
            isDisabled={!isOcrInstalled}
            onChange={setIsOcrWanted}
          />
        )}
      </FormDialog>
      {fingerprint && (
        <ConfirmDialog
          title="Unknown server"
          message={`You connect to ${remote.host} for the first time. Its key has this fingerprint:`}
          subject={fingerprint}
          warning="Compare it with the one that your provider shows. If they differ, someone could be intercepting the connection."
          actionLabel="Trust this server"
          actionIcon={KeyRound}
          onClose={() => setFingerprint(undefined)}
          onConfirm={() => submit(fingerprint)}
        />
      )}
      {isBrowsing && <FolderDialog start={path} onClose={() => setIsBrowsing(false)} onChoose={chooseFolder} />}
    </>
  );
}

function FolderDialog({start, onClose, onChoose}: {start: string; onClose: () => void; onChoose: (path: string) => void}) {
  const [path, setPath] = useState(start);
  const [isShowingHidden, setIsShowingHidden] = useState(false);
  const {data, error} = useQuery({
    queryKey: ['folders', path],
    queryFn: () => request<FolderListing>('GET', `/folders?path=${encodeURIComponent(path)}`),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const parent = data?.parent;
  const folders = data?.folders.filter(folder => isShowingHidden || !folder.name.startsWith('.')) ?? [];

  return (
    <Dialog isOpen onOpenChange={onClose} width={560} purpose="form">
      <Layout
        height="auto"
        header={<DialogHeader title="Choose the folder to index" onOpenChange={onClose} />}
        content={
          <LayoutContent>
            <VStack gap={2}>
              <HStack gap={2} vAlign="center">
                <Button
                  label="Up"
                  size="sm"
                  icon={<Icon icon={CornerLeftUp} size="sm" />}
                  isDisabled={!parent}
                  onClick={() => parent && setPath(parent)}
                />
                <Button
                  label="Home"
                  size="sm"
                  icon={<Icon icon={House} size="sm" />}
                  onClick={() => data && setPath(data.home)}
                />
                <CheckboxInput label="Hidden folders" size="sm" value={isShowingHidden} onChange={setIsShowingHidden} />
              </HStack>
              <Text weight="semibold" wordBreak="break-all">
                {data?.path ?? '…'}
              </Text>
              {error && <span role="alert" style={{color: 'var(--color-text-error)'}}>{errorMessage(error)}</span>}
              <div style={{height: 320, overflow: 'auto'}}>
                <List density="compact">
                  {folders.map(folder => (
                    <ListItem
                      key={folder.path}
                      label={folder.name}
                      startContent={<Icon icon={Folder} size="sm" color="secondary" />}
                      onClick={() => setPath(folder.path)}
                    />
                  ))}
                </List>
                {data && !folders.length && <Text color="secondary">There are no folders in here.</Text>}
              </div>
            </VStack>
          </LayoutContent>
        }
        footer={
          <LayoutFooter>
            <HStack gap={2} hAlign="end">
              <Button label="Cancel" icon={<Icon icon={X} size="sm" />} onClick={onClose} />
              <Button
                label="Choose this folder"
                variant="primary"
                icon={<Icon icon={Check} size="sm" />}
                isDisabled={!data || !!error}
                onClick={() => data && onChoose(data.path)}
              />
            </HStack>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}

export function SettingsDialog({onClose}: {onClose: () => void}) {
  const {data, error} = useQuery({
    queryKey: ['settings'],
    queryFn: () => request<Settings>('GET', '/settings'),
    gcTime: 0,
    refetchOnWindowFocus: false,
  });
  const [changes, setChanges] = useState<Partial<Settings>>({});
  const [saveError, setSaveError] = useState<string>();
  const notify = useNotify();
  const settings = {ntfy_topic: '', ntfy_server_url: '', ...data, ...changes};

  async function save() {
    if (!data) {
      return;
    }
    try {
      const saved = await request<Settings>('PUT', '/settings', settings);
      onClose();
      notify(
        'Settings saved',
        saved.ntfy_topic
          ? `Finished indexing is sent to ${saved.ntfy_topic} on ${saved.ntfy_server_url}.`
          : 'Phone notifications are turned off.',
      );
    } catch (caught) {
      setSaveError(errorMessage(caught));
    }
  }

  return (
    <FormDialog
      title="Settings"
      subtitle="Get a notification on your phone when indexing finishes. Subscribe to the same topic in the ntfy app."
      submitLabel="Save"
      submitIcon={Save}
      error={saveError ?? (error ? errorMessage(error) : undefined)}
      onClose={onClose}
      onSubmit={save}
    >
      <TextInput
        label="ntfy topic"
        description="On public servers, anyone who knows the topic can read it, so choose a name that is hard to guess."
        placeholder="Leave empty to turn notifications off"
        value={settings.ntfy_topic}
        isDisabled={!data}
        onChange={value => setChanges({...changes, ntfy_topic: value})}
        onEnter={() => void save()}
      />
      <TextInput
        label="ntfy server URL"
        description="Leave empty to use https://ntfy.sh."
        placeholder="https://ntfy.sh"
        value={settings.ntfy_server_url}
        isDisabled={!data}
        onChange={value => setChanges({...changes, ntfy_server_url: value})}
        onEnter={() => void save()}
      />
    </FormDialog>
  );
}
