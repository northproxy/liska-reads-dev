export const BOOK_ID = 'demo-book';
export const STORAGE_KEY = 'liska-reads:progress:v1:' + BOOK_ID;
export const SPEEDS = [0.75, 1, 1.25, 1.5, 1.75, 2] as const;
export interface Progress {
  version: 1;
  bookId: string;
  chapterId: string;
  positionSeconds: number;
  speed: number;
  completed: boolean;
  updatedAt: number;
}
export function clampPosition(position: number, duration: number): number {
  return Number.isFinite(position) && Number.isFinite(duration) && duration > 0
    ? Math.min(Math.max(0, position), duration) : 0;
}
export function parseProgress(raw: string | null, chapterIds: readonly string[]): Progress | null {
  if (!raw) return null;
  try {
    const p = JSON.parse(raw);
    if (!p || p.version !== 1 || p.bookId !== BOOK_ID || !chapterIds.includes(p.chapterId)
      || typeof p.positionSeconds !== 'number' || !Number.isFinite(p.positionSeconds) || p.positionSeconds < 0
      || !SPEEDS.some(s => s === p.speed) || typeof p.completed !== 'boolean'
      || (p.completed && p.chapterId !== chapterIds.at(-1))
      || typeof p.updatedAt !== 'number' || !Number.isFinite(p.updatedAt) || p.updatedAt < 0) return null;
    return p as Progress;
  } catch { return null; }
}
export function readProgress(storage: Storage, chapterIds: readonly string[]): Progress | null {
  return parseProgress(storage.getItem(STORAGE_KEY), chapterIds);
}
export function writeProgress(storage: Storage, progress: Progress): void {
  storage.setItem(STORAGE_KEY, JSON.stringify(progress));
}
export function formatTime(seconds: number): string {
  const total = Number.isFinite(seconds) ? Math.max(0, Math.floor(seconds)) : 0;
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor(total / 60) % 60;
  const remainder = String(total % 60).padStart(2, '0');
  return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${remainder}` : `${minutes}:${remainder}`;
}
