import {useQuery} from '@tanstack/react-query';
import {Button} from '@astryxdesign/core/Button';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {Heading} from '@astryxdesign/core/Heading';
import {HStack} from '@astryxdesign/core/HStack';
import {Icon} from '@astryxdesign/core/Icon';
import {Link} from '@astryxdesign/core/Link';
import {Switch} from '@astryxdesign/core/Switch';
import {pixel, proportional, Table, type TableColumn} from '@astryxdesign/core/Table';
import {Text} from '@astryxdesign/core/Text';
import {FolderPlus, Plus, RefreshCw} from 'lucide-react';
import {useState} from 'react';

import {activityQuery, OCR_MISSING_MESSAGE, sourcesQuery, useIsOcrInstalled, type Source} from '../api';
import {Centered, LoadError, StatCard} from '../components';
import {AddSourceDialog} from '../dialogs';
import {formatCount, formatSize, sum} from '../format';
import {SourceMenu, useChangeOcr, useStartIndexing} from '../sourceActions';

type SourceRow = Source & Record<string, unknown>;

export function SourcesPage() {
  const {data: sources, error, refetch} = useQuery(sourcesQuery);
  const {data: activity} = useQuery(activityQuery);
  const [isAdding, setIsAdding] = useState(false);
  const startIndexing = useStartIndexing();
  const isOcrInstalled = useIsOcrInstalled();
  const changeOcr = useChangeOcr();

  const addButton = (
    <Button label="Add source" variant="primary" icon={<Icon icon={Plus} size="sm" />} onClick={() => setIsAdding(true)} />
  );
  const findProgress = (source: Source) => activity?.indexing.find(({source_id}) => source_id === source.id);

  const columns: TableColumn<SourceRow>[] = [
    {
      key: 'name',
      header: 'Name',
      width: proportional(2),
      renderCell: source => (
        <Link href={`/sources/${source.id}`} weight="semibold">
          {source.name}
        </Link>
      ),
    },
    {
      key: 'path',
      header: 'Folder',
      width: proportional(3),
      renderCell: source => (
        <Text color="secondary" maxLines={1} wordBreak="break-all">
          {source.path}
        </Text>
      ),
    },
    {
      key: 'ocr_enabled',
      header: 'OCR',
      width: pixel(72),
      renderCell: source => {
        const isAvailable = isOcrInstalled || source.is_remote;
        return (
          <Switch
            label={`Read text in the ${source.is_remote ? 'PDFs and images' : 'images'} of ${source.name}`}
            isLabelHidden
            size="sm"
            value={isAvailable && source.ocr_enabled}
            isDisabled={!isAvailable || findProgress(source) !== undefined}
            disabledMessage={isAvailable ? undefined : OCR_MISSING_MESSAGE}
            changeAction={enabled => changeOcr(source, enabled)}
          />
        );
      },
    },
    {
      key: 'file_count',
      header: 'Files',
      width: pixel(120),
      align: 'end',
      renderCell: source => {
        const progress = findProgress(source);
        if (progress) {
          return (
            <Text color="accent" hasTabularNumbers>
              {progress.total ? `${Math.floor((progress.done * 100) / progress.total)}%` : 'indexing…'}
            </Text>
          );
        }
        return source.file_count ? (
          <Text hasTabularNumbers>{formatCount(source.file_count)}</Text>
        ) : (
          <Text color="secondary">not indexed</Text>
        );
      },
    },
    {
      key: 'size_bytes',
      header: 'Size',
      width: pixel(110),
      align: 'end',
      renderCell: source => <Text hasTabularNumbers>{source.file_count ? formatSize(source.size_bytes) : '–'}</Text>,
    },
    {
      key: 'actions',
      header: '',
      width: pixel(200),
      align: 'end',
      renderCell: source => (
        <HStack gap={1} hAlign="end">
          <Button
            label={source.file_count ? 'Re-index' : 'Index'}
            size="sm"
            icon={<Icon icon={RefreshCw} size="sm" />}
            isDisabled={findProgress(source) !== undefined}
            clickAction={async () => void (await startIndexing(source))}
          />
          <SourceMenu source={source} />
        </HStack>
      ),
    },
  ];

  function renderSources() {
    if (error) {
      return <LoadError title="Could not load the sources" error={error} onRetry={() => void refetch()} />;
    }
    if (!sources) {
      return null;
    }
    if (!sources.length) {
      return (
        <Centered>
          <EmptyState
            title="No sources yet"
            description="Add the first folder you want to index."
            icon={<Icon icon={FolderPlus} size="lg" />}
            actions={addButton}
          />
        </Centered>
      );
    }
    return (
      <>
        <div className="stats">
          <StatCard label="Sources" value={formatCount(sources.length)} />
          <StatCard label="Files indexed" value={formatCount(sum(sources, source => source.file_count))} />
          <StatCard label="Total size" value={formatSize(sum(sources, source => source.size_bytes))} />
        </div>
        <Table data={sources as SourceRow[]} columns={columns} idKey="id" hasHover />
      </>
    );
  }

  return (
    <div className="page">
      <HStack hAlign="between" vAlign="center" gap={3}>
        <Heading level={1}>Sources</Heading>
        {sources && sources.length > 0 && addButton}
      </HStack>
      {renderSources()}
      {isAdding && <AddSourceDialog onClose={() => setIsAdding(false)} />}
    </div>
  );
}
