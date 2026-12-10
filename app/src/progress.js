export const BOOK_ID = globalThis.location?.pathname === '/mtproto/' ? 'sapiens' : 'demo-book';
export const STORAGE_KEY = 'liska-reads:progress:v1:' + BOOK_ID;
export const SPEEDS = [0.75, 1, 1.25, 1.5, 1.75, 2];
export function clampPosition(position, duration) {
  return Number.isFinite(position) && Number.isFinite(duration) && duration > 0
    ? Math.min(Math.max(0, position), duration) : 0;
}
export function parseProgress(raw, chapterIds, legacyChapterId) {
  if (!raw) return null;
  try {
    const p = JSON.parse(raw);
    if (p && BOOK_ID === 'sapiens' && p.bookId === BOOK_ID && p.chapterId === '04_15'
        && legacyChapterId && chapterIds.includes(legacyChapterId)) {
      p.chapterId = legacyChapterId;
      if (p.completed && legacyChapterId !== chapterIds.at(-1)) p.completed = false;
    }
    if (!p || p.version !== 1 || p.bookId !== BOOK_ID || !chapterIds.includes(p.chapterId)
      || typeof p.positionSeconds !== 'number' || !Number.isFinite(p.positionSeconds) || p.positionSeconds < 0
      || !SPEEDS.some(s => s === p.speed) || typeof p.completed !== 'boolean'
      || (p.completed && p.chapterId !== chapterIds.at(-1))
      || typeof p.updatedAt !== 'number' || !Number.isFinite(p.updatedAt) || p.updatedAt < 0) return null;
    return p;
  } catch { return null; }
}
export function readProgress(storage, chapterIds, legacyChapterId, key = STORAGE_KEY) {
  const raw = storage.getItem(key);
  return parseProgress(raw === null && key !== STORAGE_KEY ? storage.getItem(STORAGE_KEY) : raw,
    chapterIds, legacyChapterId);
}
export function writeProgress(storage, progress, key = STORAGE_KEY) {
  storage.setItem(key, JSON.stringify(progress));
}
export function formatTime(seconds) {
  const total = Number.isFinite(seconds) ? Math.max(0, Math.floor(seconds)) : 0;
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor(total / 60) % 60;
  const remainder = String(total % 60).padStart(2, '0');
  return hours ? `${hours}:${String(minutes).padStart(2, '0')}:${remainder}` : `${minutes}:${remainder}`;
}
