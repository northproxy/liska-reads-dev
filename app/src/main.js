import { BOOK_ID, STORAGE_KEY, clampPosition, formatTime, readProgress, writeProgress } from './progress.js';
import { initTelegram, authenticateTelegram } from './telegram.js';

// Telegram is optional; the local player never waits for the SDK.
void initTelegram();

const streaming = BOOK_ID === 'sapiens';
const protectedBook = streaming && window.location.protocol === 'https:';
function stopProtectedPlayer(message) {
  document.getElementById('status').textContent = message;
  document.getElementById('chapter-title').textContent = 'Access unavailable';
  for (const id of ['previous', 'next', 'speed', 'play']) document.getElementById(id).disabled = true;
  throw new Error('Protected book unavailable');
}
if (protectedBook) {
  document.getElementById('status').textContent = 'Checking Telegram access…';
  if (!await authenticateTelegram()) {
    stopProtectedPlayer('Access unavailable. Close and reopen the Mini App from the bot in Telegram.');
  }
}
let config = null;
if (streaming) {
  const response = await fetch('./catalog.json', { cache: 'no-store', credentials: 'same-origin' });
  if (response.ok) config = await response.json();
  else if (protectedBook) stopProtectedPlayer('Book unavailable. Reopen the Mini App in Telegram.');
  else if (response.status !== 404) throw new Error('Book catalog unavailable');
}
const progressKey = config ? `${STORAGE_KEY}:full` : STORAGE_KEY;
const chapters = config ? config.chapters : streaming ? [
  { id: '04_15', title: 'Large MP3 test chapter', url: './audio/chapter.mp3' },
] : [
  { id: 'chapter-01', title: 'Chapter 1 — A quiet morning', url: './audio/chapter-01.mp3' },
  { id: 'chapter-02', title: 'Chapter 2 — The evening walk', url: './audio/chapter-02.mp3' },
];
function element(id) {
  const node = document.getElementById(id);
  if (!node) throw new Error(`Missing element: ${id}`);
  return node;
}
if (streaming) {
  element('book-title').textContent = config?.title || 'Sapiens — streaming test';
  document.querySelector('.book .eyebrow').textContent = protectedBook ? 'PRIVATE TELEGRAM TEST' : 'PRIVATE LOCAL TEST';
  document.querySelector('.book .muted').textContent = config
    ? [config.author, config.narrator, `${chapters.length} tracks`].filter(Boolean).join(' · ')
    : 'MTProto · One chapter';
  if (config?.cover) {
    const cover = document.querySelector('.book .cover');
    const image = document.createElement('img');
    image.src = config.cover;
    image.alt = '';
    image.style.cssText = 'width:100%;height:100%;object-fit:contain;display:block';
    cover.replaceChildren(image);
  }
  document.querySelector('footer').textContent = protectedBook
    ? 'Restricted Telegram experiment. Not a production release.'
    : 'Local owner-only experiment. Not a private-access release.';
}
const audio = element('audio');
const seek = element('seek');
const play = element('play');
const previous = element('previous');
const next = element('next');
const back = element('back');
const forward = element('forward');
const speed = element('speed');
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

function render() {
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
function save() {
  if (!ready || audio.error) return;
  try {
    writeProgress(window.localStorage, { version: 1, bookId: BOOK_ID, chapterId: chapters[index].id,
      positionSeconds: clampPosition(audio.currentTime, audio.duration), speed: Number(speed.value),
      completed, updatedAt: Date.now() }, progressKey);
    storageStatus.textContent = 'Progress saved in this browser.';
  } catch { storageStatus.textContent = 'Local storage unavailable. Progress may not survive a reload.'; }
  lastSaved = performance.now();
}
async function start() {
  const currentGeneration = generation;
  try {
    await audio.play();
    if (generation === currentGeneration && !audio.paused) status.textContent = 'Playing';
  } catch {
    if (generation === currentGeneration) status.textContent = 'Playback did not start. Press Play to continue.';
  }
  render();
}
function loadChapter(target, position = 0, autoplay = false, finished = false) {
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
function selectChapter(target) {
  if (target === index || !chapters[target]) return;
  const wasPlaying = !audio.paused;
  save();
  loadChapter(target, 0, wasPlaying);
}
function moveTo(position) {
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
  const saved = readProgress(window.localStorage, chapters.map(c => c.id), config?.legacyChapterId, progressKey);
  if (saved) {
    speed.value = String(saved.speed);
    loadChapter(chapters.findIndex(c => c.id === saved.chapterId), saved.positionSeconds, false, saved.completed);
  } else loadChapter(0);
} catch { storageStatus.textContent = 'Local storage unavailable. Progress may not survive a reload.'; loadChapter(0); }
