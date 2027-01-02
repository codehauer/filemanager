import {keepPreviousData, useQuery} from '@tanstack/react-query';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {HStack} from '@astryxdesign/core/HStack';
import {Icon} from '@astryxdesign/core/Icon';
import {IconButton} from '@astryxdesign/core/IconButton';
import {List, ListItem} from '@astryxdesign/core/List';
import {Text} from '@astryxdesign/core/Text';
import {TextInput} from '@astryxdesign/core/TextInput';
import {FolderOpen} from 'lucide-react';
import {useEffect, useState} from 'react';

import {request, type FileLocation, type SearchResults} from '../api';
import {Centered, FilePath, LoadError, useRun} from '../components';
import {formatSize, plural} from '../format';
import {PreviewDialog} from '../preview';
import {useSource} from './SourcePage';

/** Follows a value after it has not changed for a moment, instead of searching for every single letter. */
function useDebounced(value: string, delay: number): string {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delay);
    return () => clearTimeout(timer);
  }, [value, delay]);
  return debounced;
}

export function SearchPage() {
  const source = useSource();
  const [text, setText] = useState('');
  const searched = useDebounced(text, 200);
  const {data, error, refetch} = useQuery({
    queryKey: ['search', source.id, searched],
    queryFn: () => request<SearchResults>('GET', `/sources/${source.id}/search?q=${encodeURIComponent(searched)}`),
    placeholderData: keepPreviousData,
  });

  return (
    <>
      <TextInput
        label="Search text"
        isLabelHidden
        type="search"
        size="lg"
        startIcon="search"
        placeholder='Search text, use "quotes" for exact phrases'
        hasClear
        hasAutoFocus
        value={text}
        onChange={setText}
      />
      {error ? (
        <LoadError title="Search failed" error={error} onRetry={() => void refetch()} />
      ) : data?.results.length ? (
        <ResultList data={data} />
      ) : (
        data && (
          <Centered>
            <EmptyState {...describeEmpty(data.is_searchable, searched)} />
          </Centered>
        )
      )}
    </>
  );
}

function describeEmpty(isSearchable: boolean, searched: string): {title: string; description: string} {
  if (!isSearchable) {
    return {title: 'Nothing to search yet', description: 'No text has been indexed in this source yet.'};
  }
  if (!searched.trim()) {
    return {title: 'Search this source', description: 'Type to search the text of its PDFs and images.'};
  }
  return {title: 'No files found', description: 'A file has to contain all of the words.'};
}

function ResultList({data}: {data: SearchResults}) {
  const run = useRun();
  const [previewed, setPreviewed] = useState<FileLocation>();
  const count = data.is_limited ? `First ${data.results.length} files` : plural(data.results.length, 'file');
  return (
    <>
      <Text type="supporting">{count} · best matches first · click to open a file</Text>
      <div className="panel">
        <div className="scroll">
          <List hasDividers>
            {data.results.map(({file, size_bytes, snippet}) => (
              <ListItem
                key={file.id}
                label={<FilePath {...file} />}
                description={
                  <span>
                    {snippet.map((part, index) => (part.is_match ? <mark key={index}>{part.text}</mark> : part.text))}
                  </span>
                }
                endContent={
                  <HStack gap={2} vAlign="center">
                    <Text type="supporting">{formatSize(size_bytes)}</Text>
                    <IconButton
                      label={`View ${file.path} in the file manager`}
                      tooltip="View in file manager"
                      size="sm"
                      variant="ghost"
                      icon={<Icon icon={FolderOpen} size="sm" />}
                      onClick={() => void run(() => request('POST', `/files/${file.id}/show`), 'Could not show file')}
                    />
                  </HStack>
                }
                onClick={() => setPreviewed(file)}
              />
            ))}
          </List>
        </div>
      </div>
      {previewed && <PreviewDialog file={previewed} files={data.results.map(({file}) => file)} onChange={setPreviewed} />}
    </>
  );
}
