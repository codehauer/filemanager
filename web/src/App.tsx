import {useQuery} from '@tanstack/react-query';
import {Outlet, useLocation} from '@tanstack/react-router';
import {AppShell} from '@astryxdesign/core/AppShell';
import {Icon} from '@astryxdesign/core/Icon';
import {IconButton} from '@astryxdesign/core/IconButton';
import {Layout, LayoutContent, LayoutFooter} from '@astryxdesign/core/Layout';
import {SideNav, SideNavHeading, SideNavItem, SideNavSection} from '@astryxdesign/core/SideNav';
import {Text} from '@astryxdesign/core/Text';
import {VStack} from '@astryxdesign/core/VStack';
import {Files, Folder, LayoutGrid, LogOut, Plus, Settings, SquareTerminal} from 'lucide-react';
import {useState} from 'react';

import {ActivityPanel, Notices, useActivityEffects} from './ActivityPanel';
import {activityQuery, loginQuery, logOut, sourcesQuery, type IndexProgress} from './api';
import {useRun} from './components';
import {AddSourceDialog, SettingsDialog} from './dialogs';
import {RemoteConsole} from './RemoteConsole';

export function App() {
  useActivityEffects();
  const {data: sources = []} = useQuery(sourcesQuery);
  const {data: activity} = useQuery(activityQuery);
  const {data: login} = useQuery(loginQuery);
  const run = useRun();
  const {pathname} = useLocation();
  const [openDialog, setOpenDialog] = useState<'add' | 'settings'>();
  const [isConsoleOpen, setIsConsoleOpen] = useState(false);
  const isBusy = activity && (activity.indexing.length > 0 || activity.conversion || activity.deletion);

  const navigation = (
    <SideNav
      header={<SideNavHeading heading="filemanager" headingHref="/" icon={<Icon icon={Files} color="accent" />} />}
      footer={
        <>
          <SideNavItem
            label={isConsoleOpen ? 'Hide server console' : 'Show server console'}
            icon={SquareTerminal}
            onClick={() => setIsConsoleOpen(!isConsoleOpen)}
          />
          <SideNavItem label="Settings" icon={Settings} onClick={() => setOpenDialog('settings')} />
          {login?.is_required && (
            <SideNavItem label="Log out" icon={LogOut} onClick={() => void run(logOut, 'Could not log out')} />
          )}
        </>
      }
    >
      <SideNavSection title="Overview" isHeaderHidden>
        <SideNavItem label="All sources" icon={LayoutGrid} href="/" isSelected={pathname === '/'} />
      </SideNavSection>
      <SideNavSection
        title="Sources"
        endContent={
          <IconButton
            label="Add source"
            tooltip="Add source"
            size="sm"
            variant="ghost"
            icon={<Icon icon={Plus} size="sm" />}
            onClick={() => setOpenDialog('add')}
          />
        }
      >
        {sources.map(source => {
          const progress = activity?.indexing.find(({source_id}) => source_id === source.id);
          const href = `/sources/${source.id}`;
          return (
            <SideNavItem
              key={source.id}
              label={source.name}
              icon={Folder}
              href={href}
              isSelected={pathname === href || pathname.startsWith(`${href}/`)}
              endContent={progress && <Text type="supporting">{formatProgress(progress)}</Text>}
            />
          );
        })}
      </SideNavSection>
    </SideNav>
  );

  return (
    <AppShell sideNav={navigation}>
      <Layout
        content={
          <LayoutContent padding={6}>
            <VStack gap={4} height="100%">
              <Notices />
              <div className="grow" style={{minHeight: 0}}>
                <Outlet />
              </div>
            </VStack>
          </LayoutContent>
        }
        footer={
          isBusy || isConsoleOpen ? (
            <LayoutFooter hasDivider label="Background work">
              <VStack gap={3}>
                {isBusy && <ActivityPanel activity={activity} />}
                {isConsoleOpen && <RemoteConsole onClose={() => setIsConsoleOpen(false)} />}
              </VStack>
            </LayoutFooter>
          ) : undefined
        }
      />
      {openDialog === 'add' && <AddSourceDialog onClose={() => setOpenDialog(undefined)} />}
      {openDialog === 'settings' && <SettingsDialog onClose={() => setOpenDialog(undefined)} />}
    </AppShell>
  );
}

function formatProgress({done, total}: IndexProgress): string {
  return total ? `${Math.floor((done * 100) / total)}%` : '…';
}
