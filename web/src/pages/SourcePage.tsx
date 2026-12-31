import {useQuery} from '@tanstack/react-query';
import {Outlet, useLocation, useNavigate, useParams} from '@tanstack/react-router';
import {Button} from '@astryxdesign/core/Button';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {Heading} from '@astryxdesign/core/Heading';
import {HStack} from '@astryxdesign/core/HStack';
import {Icon} from '@astryxdesign/core/Icon';
import {Tab, TabList} from '@astryxdesign/core/TabList';
import {Text} from '@astryxdesign/core/Text';
import {VStack} from '@astryxdesign/core/VStack';
import {ChartPie, Copy, Disc3, FolderCode, FolderMinus, FolderOpen, GitCompare, LayoutGrid, RefreshCw, Search} from 'lucide-react';
import {createContext, useContext, type ReactNode} from 'react';

import {sourcesQuery, useIndexProgress, type Source} from '../api';
import {Centered, LoadError, Working} from '../components';
import {formatCount} from '../format';
import {SourceMenu, useStartIndexing} from '../sourceActions';

const TABS = [
  ['', 'Statistics', ChartPie],
  ['files', 'Files', FolderOpen],
  ['duplicates', 'Duplicates', Copy],
  ['compare', 'Compare', GitCompare],
  ['search', 'Search', Search],
  ['dev-folders', 'Dev folders', FolderCode],
  ['empty-folders', 'Empty folders', FolderMinus],
  ['dvds', 'DVDs', Disc3],
] as const;

const SourceContext = createContext<Source | undefined>(undefined);

/** The source of the page that is open. Only for the pages below a source. */
export function useSource(): Source {
  const source = useContext(SourceContext);
  if (!source) {
    throw new Error('useSource only works on the pages of a source.');
  }
  return source;
}

export function SourcePage() {
  const {sourceId} = useParams({from: '/sources/$sourceId'});
  const {data: sources, error, refetch} = useQuery(sourcesQuery);
  const source = sources?.find(({id}) => String(id) === sourceId);
  const {pathname} = useLocation();
  const navigate = useNavigate();

  if (error) {
    return <LoadError title="Could not load the source" error={error} onRetry={() => void refetch()} />;
  }
  if (!sources) {
    return null;
  }
  if (!source) {
    return (
      <Centered>
        <EmptyState
          title="This source does not exist"
          actions={<Button label="All sources" icon={<Icon icon={LayoutGrid} size="sm" />} href="/" />}
        />
      </Centered>
    );
  }

  const base = `/sources/${source.id}`;
  return (
    <SourceContext value={source}>
      <div className="page">
        <HStack hAlign="between" vAlign="center" gap={3}>
          <VStack gap={0.5} className="grow">
            <Heading level={1} maxLines={1}>
              {source.name}
            </Heading>
            <Text type="supporting" maxLines={1} wordBreak="break-all">
              {source.path}
            </Text>
          </VStack>
          <HStack gap={2}>
            <IndexButton source={source} />
            <SourceMenu source={source} />
          </HStack>
        </HStack>
        <TabList value={pathname.split('/')[3] ?? ''} onChange={tab => void navigate({to: tab ? `${base}/${tab}` : base})} hasDivider>
          {/* DVDs would have to be downloaded completely to convert them. */}
          {TABS.filter(([value]) => !(source.is_remote && value === 'dvds')).map(([value, label, icon]) => (
            <Tab key={value} value={value} label={label} icon={<Icon icon={icon} size="sm" />} />
          ))}
        </TabList>
        {/* The key makes sure that nothing selected in one source is kept for the next one. */}
        <Outlet key={source.id} />
      </div>
    </SourceContext>
  );
}

function IndexButton({source, isPrimary}: {source: Source; isPrimary?: boolean}) {
  const startIndexing = useStartIndexing();
  const isIndexing = useIndexProgress(source.id) !== undefined;
  return (
    <Button
      label={isIndexing ? 'Indexing…' : source.file_count ? 'Re-index' : 'Index'}
      variant={isPrimary ? 'primary' : 'secondary'}
      icon={<Icon icon={RefreshCw} size="sm" />}
      isDisabled={isIndexing}
      clickAction={async () => void (await startIndexing(source))}
    />
  );
}

/** Shows its content only if the source is indexed and its index is not changing right now. */
export function RequiresIndex({children}: {children: ReactNode}) {
  const source = useSource();
  const progress = useIndexProgress(source.id);
  if (progress) {
    return (
      <Working
        title="Still being indexed"
        detail={progress.total === null ? 'Listing files…' : `${formatCount(progress.done)} of ${formatCount(progress.total)} files`}
        value={progress.done}
        max={progress.total ?? undefined}
      />
    );
  }
  if (!source.file_count) {
    return (
      <Centered>
        <EmptyState
          title="No indexed files"
          description="Index this source to see what is in it."
          actions={<IndexButton source={source} isPrimary />}
        />
      </Centered>
    );
  }
  return children;
}
