import {createRootRoute, createRoute, createRouter, Link} from '@tanstack/react-router';
import type {ComponentProps} from 'react';

import {App} from './App';
import {ComparePage} from './pages/ComparePage';
import {DevFoldersPage} from './pages/DevFoldersPage';
import {DuplicatesPage} from './pages/DuplicatesPage';
import {DvdsPage} from './pages/DvdsPage';
import {EmptyFoldersPage} from './pages/EmptyFoldersPage';
import {FilesPage} from './pages/FilesPage';
import {SearchPage} from './pages/SearchPage';
import {SourcePage} from './pages/SourcePage';
import {SourcesPage} from './pages/SourcesPage';
import {StatisticsPage} from './pages/StatisticsPage';

/** Lets the links of all Astryx components change the page without loading it again. */
export function AppLink({href, ...props}: ComponentProps<'a'>) {
  return <Link {...props} to={href} />;
}

const rootRoute = createRootRoute({component: App});
const sourcesRoute = createRoute({getParentRoute: () => rootRoute, path: '/', component: SourcesPage});
const sourceRoute = createRoute({getParentRoute: () => rootRoute, path: '/sources/$sourceId', component: SourcePage});

const routeTree = rootRoute.addChildren([
  sourcesRoute,
  sourceRoute.addChildren([
    createRoute({getParentRoute: () => sourceRoute, path: '/', component: StatisticsPage}),
    createRoute({
      getParentRoute: () => sourceRoute,
      path: 'files',
      component: FilesPage,
      // The folder is part of the address, so that the back button of the browser works.
      validateSearch: (search: Record<string, unknown>): {folder?: string} =>
        typeof search.folder === 'string' && search.folder ? {folder: search.folder} : {},
    }),
    createRoute({getParentRoute: () => sourceRoute, path: 'duplicates', component: DuplicatesPage}),
    createRoute({
      getParentRoute: () => sourceRoute,
      path: 'compare',
      component: ComparePage,
      validateSearch: (search: Record<string, unknown>): {with?: number} => {
        const id = Number(search.with);
        return Number.isInteger(id) && id > 0 ? {with: id} : {};
      },
    }),
    createRoute({getParentRoute: () => sourceRoute, path: 'search', component: SearchPage}),
    createRoute({getParentRoute: () => sourceRoute, path: 'dev-folders', component: DevFoldersPage}),
    createRoute({getParentRoute: () => sourceRoute, path: 'empty-folders', component: EmptyFoldersPage}),
    createRoute({getParentRoute: () => sourceRoute, path: 'dvds', component: DvdsPage}),
  ]),
]);

export const router = createRouter({routeTree});

declare module '@tanstack/react-router' {
  interface Register {
    router: typeof router;
  }
}
