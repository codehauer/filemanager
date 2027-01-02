/** The API of the Python server. The types match the models in src/filemanager/web.py. */

import {QueryClient, queryOptions, useQuery} from '@tanstack/react-query';

export interface Source {
  id: number;
  name: string;
  /** Only for showing it. Includes the server if the source is remote. */
  path: string;
  is_remote: boolean;
  /** For remote sources, whether text is read in PDFs and images. Otherwise only in images. */
  ocr_enabled: boolean;
  file_count: number;
  size_bytes: number;
}

/** How a server is accessed. WebDAV is only used for Nextcloud. */
export type RemoteProtocol = 'ssh' | 'webdav';

export interface Features {
  is_ocr_installed: boolean;
}

export interface IndexProgress {
  source_id: number;
  source_name: string;
  done: number;
  /** Unknown while the files are still being listed. */
  total: number | null;
}

export interface Message {
  id: number;
  title: string;
  text: string;
  severity: 'info' | 'error';
}

export interface Conversion {
  source_name: string;
  dvd_name: string;
  number: number;
  count: number;
  /** Share of the current DVD that is done, from 0 to 1. */
  progress: number;
  eta_seconds: number | null;
  is_stopping: boolean;
}

/** Files that are being deleted right now. */
export interface Deletion {
  done: number;
  total: number;
  current_name: string;
}

export interface Activity {
  revision: number;
  indexing: IndexProgress[];
  conversion: Conversion | null;
  deletion: Deletion | null;
  messages: Message[];
  notices: Message[];
}

export interface ComparableSource {
  id: number;
  name: string;
  path: string;
  reason: string | null;
}

export interface IndexedFile {
  id: number;
  source_id: number;
  path: string;
  folder: string;
  name: string;
}

export interface DuplicateGroup {
  size_bytes: number;
  files: IndexedFile[];
}

export interface Duplicates {
  total_bytes: number;
  groups: DuplicateGroup[];
}

/** Identical folders. The folders take the place of the files, and their ids only exist here. */
export interface FolderGroup extends DuplicateGroup {
  /** In each of the folders. */
  file_count: number;
  names_differ: boolean;
}

export interface DuplicateFolders {
  total_bytes: number;
  freeable_bytes: number;
  /** How many groups there are with development folders, whether they are included or not. */
  development_count: number;
  groups: FolderGroup[];
}

export interface DeletedFolders {
  deleted_paths: string[];
  freed_bytes: number;
  kept: {path: string; reason: string}[];
}

export interface DeletedDuplicates {
  deleted_ids: number[];
  /** The files that were not deleted, with the reason. */
  kept: {path: string; reason: string}[];
}

export interface TypeStats {
  name: string;
  file_count: number;
  size_bytes: number;
  suffixes: [string, number][];
}

export interface Statistics {
  types: TypeStats[];
}

export interface SearchResults {
  is_searchable: boolean;
  is_limited: boolean;
  results: {file: IndexedFile; size_bytes: number; snippet: {text: string; is_match: boolean}[]}[];
}

/** Something in a folder that is browsed. Links are not followed. */
export interface FolderItem {
  name: string;
  kind: 'folder' | 'file' | 'link' | 'other';
  /** Has no meaning for folders. */
  size_bytes: number;
  /** Seconds since 1970, or 0 if unknown. */
  modified: number;
}

export interface FolderItems {
  items: FolderItem[];
  /** How many were left out because of their names. */
  unreadable_count: number;
}

/** Where a file is. The folder is relative to the source. */
export interface FileLocation {
  source_id: number;
  folder: string;
  name: string;
}

/** How a file can be shown. Only texts are included, everything else is loaded by the browser. */
export interface FilePreview {
  kind: 'image' | 'pdf' | 'video' | 'audio' | 'text' | 'none';
  size_bytes: number;
  /** Seconds since 1970, or 0 if unknown. */
  modified: number;
  text: string;
  is_truncated: boolean;
}

export interface DeletedItems {
  deleted: string[];
  failed: {name: string; reason: string}[];
}

export interface DevFolder {
  path: string;
  name: string;
  parent: string;
  file_count: number;
  size_bytes: number;
}

export interface DevFolders {
  status: 'idle' | 'searching' | 'ready' | 'deleting' | 'failed';
  folders: DevFolder[];
  error: string;
  delete_done: number;
  delete_total: number;
  current_path: string;
}

export interface EmptyFolder {
  path: string;
  name: string;
  parent: string;
  /** How many folders there are in it, on all levels. They are all empty too. */
  subfolder_count: number;
}

export interface EmptyFolders {
  status: 'idle' | 'searching' | 'ready' | 'failed';
  folders: EmptyFolder[];
  error: string;
}

export interface DeletedEmptyFolders {
  deleted_paths: string[];
  kept: {path: string; reason: string}[];
}

export interface Dvd {
  path: string;
  folder: string;
  name: string;
  size_bytes: number;
  title_count: number;
  main_seconds: number;
  all_seconds: number;
  unreadable_titles: number;
  error: string | null;
}

export interface Dvds {
  status: 'idle' | 'searching' | 'ready' | 'failed';
  dvds: Dvd[];
  error: string;
  read_done: number;
  read_total: number;
  current_path: string;
}

export interface Settings {
  ntfy_topic: string;
  ntfy_server_url: string;
}

export interface FolderListing {
  path: string;
  parent: string | null;
  home: string;
  folders: {name: string; path: string}[];
}

export class ApiError extends Error {
  /** The key of an unknown server that the user has to confirm, before the request can be repeated with it. */
  readonly fingerprint: string | undefined;

  constructor(message: string, fingerprint?: string) {
    super(message);
    this.fingerprint = fingerprint;
  }
}

// The server usually runs on the same computer, so asking it again right away hardly ever helps.
export const queryClient = new QueryClient({defaultOptions: {queries: {retry: false}}});

export interface LoginState {
  /** Whether there is a password at all. */
  is_required: boolean;
  is_logged_in: boolean;
}

export const loginQuery = queryOptions({
  queryKey: ['session'],
  queryFn: () => request<LoginState>('GET', '/session'),
  staleTime: Infinity,
});

export async function logOut(): Promise<void> {
  await request('DELETE', '/session');
  await queryClient.invalidateQueries(loginQuery);
}

export async function request<T = void>(method: 'GET' | 'POST' | 'PUT' | 'DELETE', path: string, body?: unknown): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      // The server refuses changes without this header, because other websites cannot send it.
      headers: {'X-Filemanager': '1', ...(body !== undefined && {'Content-Type': 'application/json'})},
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error('filemanager cannot be reached. Is it still running?');
  }
  const text = await response.text();
  if (!response.ok) {
    if (response.status === 401 && path !== '/session') {
      // The session has ended, so the login page has to be shown instead.
      void queryClient.invalidateQueries(loginQuery);
    }
    const {detail, fingerprint} = readError(text);
    throw new ApiError(detail ?? `The server answered with error ${response.status}.`, fingerprint);
  }
  return (text ? JSON.parse(text) : undefined) as T;
}

function readError(text: string): {detail?: string; fingerprint?: string} {
  try {
    const {detail, fingerprint} = JSON.parse(text);
    return {
      detail: typeof detail === 'string' ? detail : undefined,
      fingerprint: typeof fingerprint === 'string' ? fingerprint : undefined,
    };
  } catch {
    return {};
  }
}

export function fileParameters({folder, name}: FileLocation): string {
  return new URLSearchParams({folder, name}).toString();
}

/** Downloads a file from a remote source. Leaves it to the browser, which shows the progress. */
export function downloadFile(file: FileLocation): void {
  const link = document.createElement('a');
  link.href = `/api/sources/${file.source_id}/files/download?${fileParameters(file)}`;
  link.download = file.name;
  document.body.append(link);
  link.click();
  link.remove();
}

export const sourcesQuery = queryOptions({
  queryKey: ['sources'],
  queryFn: () => request<Source[]>('GET', '/sources'),
});

export const OCR_MISSING_MESSAGE = 'OCR is not installed. Install filemanager with its ocr extra to read text in images.';

const featuresQuery = queryOptions({
  queryKey: ['features'],
  queryFn: () => request<Features>('GET', '/features'),
});

/** Whether the server can read text in images. Assumed until it has answered. */
export function useIsOcrInstalled(): boolean {
  return useQuery(featuresQuery).data?.is_ocr_installed ?? true;
}

export const activityQuery = queryOptions({
  queryKey: ['activity'],
  queryFn: () => request<Activity>('GET', '/activity'),
  refetchInterval: ({state}) => (state.data?.indexing.length || state.data?.conversion || state.data?.deletion ? 500 : 3000),
});

export interface RemoteLogEntry {
  id: number;
  /** Seconds since 1970. */
  started: number;
  server: string;
  command: string;
  status: 'running' | 'done' | 'failed' | 'stopped';
  seconds: number;
  detail: string;
}

/** What is running on servers and what was run last. Only loaded while the console is open. */
export const remoteLogQuery = queryOptions({
  queryKey: ['remote-log'],
  queryFn: () => request<RemoteLogEntry[]>('GET', '/remote-log'),
  refetchInterval: 500,
  gcTime: 0,
});

export function useIndexProgress(sourceId: number): IndexProgress | undefined {
  return useQuery(activityQuery).data?.indexing.find(progress => progress.source_id === sourceId);
}

export function duplicatesQuery(sourceIds: number[]) {
  return queryOptions({
    queryKey: ['duplicates', ...sourceIds],
    queryFn: () => request<Duplicates>('GET', `/duplicates?${sourceParameters(sourceIds)}`),
  });
}

export function duplicateFoldersQuery(sourceIds: number[], includesDevelopment: boolean) {
  return queryOptions({
    queryKey: ['duplicate-folders', ...sourceIds, includesDevelopment],
    queryFn: () =>
      request<DuplicateFolders>('GET', `/duplicate-folders?${sourceParameters(sourceIds)}&development=${includesDevelopment}`),
  });
}

export function sourceParameters(sourceIds: number[]): string {
  return sourceIds.map(id => `source=${id}`).join('&');
}
