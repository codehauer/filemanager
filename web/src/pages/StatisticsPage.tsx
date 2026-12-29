import {useQuery} from '@tanstack/react-query';
import {HStack} from '@astryxdesign/core/HStack';
import {Icon} from '@astryxdesign/core/Icon';
import {ProgressBar} from '@astryxdesign/core/ProgressBar';
import {pixel, proportional, Table, type TableColumn} from '@astryxdesign/core/Table';
import {Text} from '@astryxdesign/core/Text';
import {
  AppWindow,
  Archive,
  BookOpen,
  CodeXml,
  File,
  FileText,
  Film,
  Image,
  Music,
  NotebookPen,
  Presentation,
  Sheet,
  SlidersHorizontal,
  type LucideIcon,
} from 'lucide-react';

import {request, type Statistics, type TypeStats} from '../api';
import {LoadError, StatCard} from '../components';
import {formatCount, formatShare, formatSize, sum} from '../format';
import {RequiresIndex, useSource} from './SourcePage';

const SHOWN_SUFFIXES = 4;

/** The names are the ones in src/filemanager/filetypes.py. */
const TYPE_ICONS: Record<string, LucideIcon> = {
  Pictures: Image,
  Videos: Film,
  Audio: Music,
  PDFs: FileText,
  'Text documents': NotebookPen,
  Spreadsheets: Sheet,
  Presentations: Presentation,
  'E-books': BookOpen,
  Archives: Archive,
  'Source code': CodeXml,
  'Data and settings': SlidersHorizontal,
  Programs: AppWindow,
  Other: File,
};

type TypeRow = TypeStats & Record<string, unknown>;

export function StatisticsPage() {
  return (
    <RequiresIndex>
      <StatisticsView />
    </RequiresIndex>
  );
}

function StatisticsView() {
  const source = useSource();
  const {data, error, refetch} = useQuery({
    queryKey: ['statistics', source.id],
    queryFn: () => request<Statistics>('GET', `/sources/${source.id}/statistics`),
  });
  if (error) {
    return <LoadError title="Could not load the statistics" error={error} onRetry={() => void refetch()} />;
  }
  if (!data) {
    return null;
  }

  const totalFiles = sum(data.types, type => type.file_count);
  const columns: TableColumn<TypeRow>[] = [
    {
      key: 'name',
      header: 'Type',
      width: proportional(2),
      renderCell: type => (
        <HStack gap={2} vAlign="center">
          <Icon icon={TYPE_ICONS[type.name] ?? File} size="sm" color="secondary" />
          <Text weight="semibold">{type.name}</Text>
        </HStack>
      ),
    },
    {
      key: 'file_count',
      header: 'Files',
      width: pixel(100),
      align: 'end',
      renderCell: type => <Text hasTabularNumbers>{formatCount(type.file_count)}</Text>,
    },
    {
      key: 'size_bytes',
      header: 'Size',
      width: pixel(110),
      align: 'end',
      renderCell: type => <Text hasTabularNumbers>{formatSize(type.size_bytes)}</Text>,
    },
    {
      key: 'share',
      header: 'Share of files',
      width: proportional(2),
      renderCell: type => (
        <ProgressBar
          label={`Share of ${type.name}`}
          isLabelHidden
          value={type.file_count}
          max={totalFiles}
          hasValueLabel
          formatValueLabel={() => formatShare(type.file_count / totalFiles)}
        />
      ),
    },
    {
      key: 'suffixes',
      header: 'Extensions',
      width: proportional(3),
      renderCell: type => (
        <Text color="secondary">
          {type.suffixes
            .slice(0, SHOWN_SUFFIXES)
            .map(([suffix, count]) => `${suffix || 'none'} ${formatCount(count)}`)
            .join(' · ')}
          {type.suffixes.length > SHOWN_SUFFIXES && ' · …'}
        </Text>
      ),
    },
  ];

  return (
    <>
      <div className="stats">
        <StatCard label="Files indexed" value={formatCount(totalFiles)} />
        <StatCard label="Total size" value={formatSize(sum(data.types, type => type.size_bytes))} />
        <StatCard label="File types" value={formatCount(data.types.length)} />
      </div>
      <Table data={data.types as TypeRow[]} columns={columns} idKey="name" hasHover />
      <Text type="supporting">Files over {formatSize(data.max_file_size)} are not indexed.</Text>
    </>
  );
}
