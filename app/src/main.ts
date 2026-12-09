import { BOOK_ID, clampPosition, formatTime, readProgress, writeProgress } from './progress.js';

const chapters = [
  { id: 'chapter-01', title: 'Chapter 1 — A quiet morning', url: './audio/chapter-01.mp3' },
  { id: 'chapter-02', title: 'Chapter 2 — The evening walk', url: './audio/chapter-02.mp3' },
] as const;
function element<T extends HTMLElement>(id: string): T {
  const node = document.getElementById(id);
  if (!node) throw new Error(`Missing element: ${id}`);
  return node as T;
}
const audio = element<HTMLAudioElement>('audio');
const seek = element<HTMLInputElement>('seek');
const play = element<HTMLButtonElement>('play');
const previous = element<HTMLButtonElement>('previous');
const next = element<HTMLButtonElement>('next');
const back = element<HTMLButtonElement>('back');
const forward = element<HTMLButtonElement>('forward');
const speed = element<HTMLSelectElement>('speed');
const status = element('status');
const storageStatus = element('storage-status');
const chapterList = element('chapter-list');
let index = 0;
let ready = false;
let completed = false;
let pendingPosition = 0;
let pendingAutoplay = false;
let lastSaved = performance.now();
let generation = 0;

function render(): void {
  const duration = Number.isFinite(audio.duration) && ready ? audio.duration : 0;
  const position = ready ? audio.currentTime : pendingPosition;
  seek.max = String(duration);
  seek.value = String(clampPosition(position, duration));
  element('elapsed').textContent = formatTime(position);
  element('duration').textContent = formatTime(duration);
  play.textContent = completed ? 'Restart' : audio.paused ? 'Play' : 'Pause';
  play.disabled = !ready;
  seek.disabled = back.disabled = forward.disabled = !ready;
  previous.disabled = index === 0;
  next.disabled = index === chapters.length - 1;
  element('chapter-title').textContent = chapters[index].title;
  [...chapterList.children].forEach((button, i) => button.setAttribute('aria-current', String(i === index)));
}
function save(): void {
  if (!ready || audio.error) return;
  try {
    writeProgress(window.localStorage, { version: 1, bookId: BOOK_ID, chapterId: chapters[index].id,
      positionSeconds: clampPosition(audio.currentTime, audio.duration), speed: Number(speed.value),
      completed, updatedAt: Date.now() });
    storageStatus.textContent = 'Progress saved in this browser.';
  } catch { storageStatus.textContent = 'Local storage unavailable. Progress may not survive a reload.'; }
  lastSaved = performance.now();
}
async function start(): Promise<void> {
  const currentGeneration = generation;
  try {
    await audio.play();
    if (generation === currentGeneration && !audio.paused) status.textContent = 'Playing';
  } catch {
    if (generation === currentGeneration) status.textContent = 'Playback did not start. Press Play to continue.';
  }
  render();
}
function loadChapter(target: number, position = 0, autoplay = false, finished = false): void {
  if (!chapters[target]) return;
  // Ignore pause and seek events from the previous source during replacement.
  ready = false;
  generation += 1;
  audio.pause();
  index = target;
  completed = finished;
  pendingPosition = position;
  pendingAutoplay = autoplay;
  status.textContent = 'Loading chapter…';
  audio.src = chapters[index].url;
  audio.load();
  render();
}
function selectChapter(target: number): void {
  if (target === index || !chapters[target]) return;
  const wasPlaying = !audio.paused;
  save();
  loadChapter(target, 0, wasPlaying);
}
function moveTo(position: number): void {
  if (!ready) return;
  completed = false;
  audio.currentTime = clampPosition(position, audio.duration);
  render();
  save();
}
chapters.forEach((chapter, i) => {
  const button = document.createElement('button');
  button.className = 'chapter-button';
  button.textContent = chapter.title;
  button.addEventListener('click', () => selectChapter(i));
  chapterList.append(button);
});
audio.addEventListener('loadedmetadata', () => {
  if (!Number.isFinite(audio.duration) || audio.duration <= 0) { status.textContent = 'Invalid audio duration.'; return; }
  audio.playbackRate = Number(speed.value);
  audio.currentTime = completed ? audio.duration : clampPosition(pendingPosition, audio.duration);
  ready = true;
  const autoplay = pendingAutoplay && !completed;
  pendingAutoplay = false;
  status.textContent = completed ? 'Book completed. Press Restart to listen again.' : pendingPosition > 0 ? 'Saved position restored. Press Play to continue.' : 'Ready to play';
  render();
  save();
  if (autoplay) void start();
});
audio.addEventListener('timeupdate', () => {
  if (!ready) return;
  render();
  if (performance.now() - lastSaved >= 5000) save();
});
audio.addEventListener('pause', () => {
  if (!ready || !audio.paused || audio.ended) return;
  status.textContent = 'Paused'; render(); save();
});
audio.addEventListener('play', () => { if (ready) { status.textContent = 'Playing'; render(); } });
audio.addEventListener('seeked', () => { render(); save(); });
audio.addEventListener('ended', () => {
  if (!ready) return;
  if (index < chapters.length - 1) loadChapter(index + 1, 0, true);
  else { completed = true; status.textContent = 'Book completed. Press Restart to listen again.'; render(); save(); }
});
audio.addEventListener('error', () => {
  ready = false;
  status.textContent = 'Audio could not be loaded. Reload the page or choose another chapter.';
  render();
});
play.addEventListener('click', () => {
  if (completed) { loadChapter(0, 0, true); return; }
  if (audio.paused) void start(); else audio.pause();
});
seek.addEventListener('input', () => moveTo(Number(seek.value)));
back.addEventListener('click', () => moveTo(audio.currentTime - 15));
forward.addEventListener('click', () => moveTo(audio.currentTime + 30));
previous.addEventListener('click', () => selectChapter(index - 1));
next.addEventListener('click', () => selectChapter(index + 1));
speed.addEventListener('change', () => { audio.playbackRate = Number(speed.value); save(); });
window.addEventListener('pagehide', save);
document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') save(); });
window.setInterval(() => { if (ready && !audio.paused && performance.now() - lastSaved >= 5000) save(); }, 1000);
try {
  const saved = readProgress(window.localStorage, chapters.map(c => c.id));
  if (saved) {
    speed.value = String(saved.speed);
    loadChapter(chapters.findIndex(c => c.id === saved.chapterId), saved.positionSeconds, false, saved.completed);
  } else loadChapter(0);
} catch { storageStatus.textContent = 'Local storage unavailable. Progress may not survive a reload.'; loadChapter(0); }
