import {useQuery} from '@tanstack/react-query';
import {useNavigate, useSearch} from '@tanstack/react-router';
import {Button} from '@astryxdesign/core/Button';
import {EmptyState} from '@astryxdesign/core/EmptyState';
import {HStack} from '@astryxdesign/core/HStack';
import {Icon} from '@astryxdesign/core/Icon';
import {List, ListItem} from '@astryxdesign/core/List';
import {Text} from '@astryxdesign/core/Text';
import {ArrowLeft, Folder} from 'lucide-react';

import {request, sourcesQuery, useIndexProgress, type ComparableSource, type Source} from '../api';
import {Centered, LoadError, Working} from '../components';
import {DuplicatesView} from './DuplicatesPage';
import {RequiresIndex, useSource} from './SourcePage';

export function ComparePage() {
  const {with: otherId} = useSearch({from: '/sources/$sourceId/compare'});
  const other = useQuery(sourcesQuery).data?.find(source => source.id === otherId);
  return <RequiresIndex>{other ? <Comparison other={other} /> : <SourceChoice />}</RequiresIndex>;
}

function SourceChoice() {
  const source = useSource();
  const navigate = useNavigate();
  const {data, error, refetch} = useQuery({
    queryKey: ['comparable', source.id],
    queryFn: () => request<ComparableSource[]>('GET', `/sources/${source.id}/comparable`),
    // Which sources can be compared changes with what is being indexed, so an old answer is not worth showing.
    gcTime: 0,
  });

  if (error) {
    return <LoadError title="Could not load the sources" error={error} onRetry={() => void refetch()} />;
  }
  if (!data) {
    return null;
  }
  if (!data.length) {
    return (
      <Centered>
        <EmptyState title="Nothing to compare with" description="Add a second source to compare this one with." />
      </Centered>
    );
  }
  return (
    <>
      <Text>Find files of {source.name} that also exist in:</Text>
      <List hasDividers>
        {data.map(({id, name, path, reason}) => (
          <ListItem
            key={id}
            label={name}
            description={path}
            startContent={<Icon icon={Folder} color="secondary" />}
            endContent={reason ? <Text type="supporting">{reason}</Text> : <Icon icon="chevronRight" size="sm" />}
            isDisabled={reason !== null}
            onClick={() =>
              void navigate({to: '/sources/$sourceId/compare', params: {sourceId: String(source.id)}, search: {with: id}})
            }
          />
        ))}
      </List>
    </>
  );
}

function Comparison({other}: {other: Source}) {
  const source = useSource();
  const isOtherIndexing = useIndexProgress(other.id) !== undefined;
  return (
    <>
      <HStack gap={3} vAlign="center" hAlign="between">
        <Text>
          Files that exist in both <strong>{source.name}</strong> and <strong>{other.name}</strong>
        </Text>
        <Button
          label="Choose another source"
          size="sm"
          icon={<Icon icon={ArrowLeft} size="sm" />}
          href={`/sources/${source.id}/compare`}
        />
      </HStack>
      {isOtherIndexing ? <Working title={`${other.name} is still being indexed`} /> : <DuplicatesView sources={[source, other]} />}
    </>
  );
}
