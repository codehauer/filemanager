/** The same formats as in src/filemanager/formatting.py. */

export function formatSize(bytes: number): string {
  let size = bytes;
  for (const unit of ['B', 'KB', 'MB', 'GB']) {
    if (size < 1024) {
      return unit === 'B' ? `${size} B` : `${size.toFixed(1)} ${unit}`;
    }
    size /= 1024;
  }
  return `${size.toFixed(1)} TB`;
}

export function formatCount(count: number): string {
  return count.toLocaleString('en-US');
}

export function plural(count: number, word: string): string {
  return `${formatCount(count)} ${word}${count === 1 ? '' : 's'}`;
}

export function formatDuration(seconds: number): string {
  if (seconds < 1) {
    return 'less than 1s';
  }
  const total = Math.floor(seconds);
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const rest = total % 60;
  if (hours) {
    return `${hours}h ${minutes}m ${rest}s`;
  }
  return minutes ? `${minutes}m ${rest}s` : `${rest}s`;
}

/** Formats seconds since 1970 like 2026-12-30 18:05, in local time. */
export function formatDate(seconds: number): string {
  return new Date(seconds * 1000).toLocaleString('sv-SE', {dateStyle: 'short', timeStyle: 'short'});
}

export function formatShare(share: number): string {
  return share > 0 && share < 0.01 ? '<1%' : `${Math.round(share * 100)}%`;
}

export function sum<T>(items: Iterable<T>, value: (item: T) => number): number {
  let total = 0;
  for (const item of items) {
    total += value(item);
  }
  return total;
}
