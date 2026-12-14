// Telegram Web App SDK integration and protected-mode session bootstrap.
const SDK_URL = 'https://telegram.org/js/telegram-web-app.js';
const COLORS = {
  '--bg': 'bg_color', '--panel': 'secondary_bg_color', '--text': 'text_color',
  '--muted': 'hint_color', '--line': 'section_separator_color',
  '--accent': 'button_color', '--button-text': 'button_text_color',
};
const SIDES = ['top', 'right', 'bottom', 'left'];
let initialization;

function loadSdk() {
  if (window.Telegram?.WebApp) return Promise.resolve(window.Telegram.WebApp);
  // The existing HTTP loopback mode stays offline and needs no SDK.
  if (window.location.protocol !== 'https:') return Promise.resolve(null);
  return new Promise(resolve => {
    const script = document.createElement('script');
    script.src = SDK_URL;
    script.async = true;
    script.referrerPolicy = 'no-referrer';
    const timer = window.setTimeout(() => resolve(null), 10000);
    function finish(app) {
      window.clearTimeout(timer);
      resolve(app);
    }
    script.onload = () => finish(window.Telegram?.WebApp ?? null);
    script.onerror = () => finish(null);
    document.head.append(script);
  });
}

function applyTheme(app) {
  const root = document.documentElement;
  root.dataset.telegramTheme = app.colorScheme === 'dark' ? 'dark' : 'light';
  for (const [property, name] of Object.entries(COLORS)) {
    const color = app.themeParams?.[name];
    if (typeof color === 'string' && /^#[0-9a-f]{6}$/i.test(color)) {
      root.style.setProperty(property, color);
    } else root.style.removeProperty(property);
  }
}

function applyInsets(app) {
  const style = document.documentElement.style;
  for (const [prefix, insets] of [['safe', app.safeAreaInset], ['content', app.contentSafeAreaInset]]) {
    for (const side of SIDES) {
      const value = insets?.[side];
      const px = Number.isFinite(value) && value >= 0 ? value : 0;
      style.setProperty(`--liska-${prefix}-${side}`, `${px}px`);
    }
  }
}

async function initialize() {
  try {
    const app = await loadSdk();
    // Launch data is only a UI hint here, never a proof of identity or access.
    if (!app || typeof app.initData !== 'string' || !app.initData) return false;
    applyTheme(app);
    applyInsets(app);
    document.querySelector('.tag').textContent = 'TELEGRAM MINI APP / 0.1';
    app.onEvent?.('themeChanged', () => applyTheme(app));
    if (app.isVersionAtLeast?.('8.0')) {
      app.onEvent?.('safeAreaChanged', () => applyInsets(app));
      app.onEvent?.('contentSafeAreaChanged', () => applyInsets(app));
    }
    app.ready?.();
    app.expand?.();
    return true;
  } catch {
    // SDK failures must not stop ordinary playback or log launch data.
    return false;
  }
}

export function initTelegram() {
  initialization ??= initialize();
  return initialization;
}

// Only the protected HTTPS book calls this function. The server verifies raw launch data.
export async function authenticateTelegram() {
  try {
    await initTelegram();
    const initData = window.Telegram?.WebApp?.initData;
    if (typeof initData !== 'string' || !initData) return false;
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch('./auth', {
        method: 'POST', headers: { 'Content-Type': 'text/plain; charset=UTF-8' },
        body: initData, credentials: 'same-origin', cache: 'no-store',
        redirect: 'error', signal: controller.signal,
      });
      return response.status === 204;
    } finally { window.clearTimeout(timer); }
  } catch { return false; }
}
