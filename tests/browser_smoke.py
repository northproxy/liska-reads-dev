"""Purpose: Exercise progress helpers and the local audiobook player in Chromium.
Phase: 1.1, 1.3 and 1.4.1 — browser and Mini App regression.
Lifecycle: DEVELOPMENT.
Description: Run with Python Playwright against the running Python static server.
    Exercise the Telegram UI adapter with synthetic SDK objects, not a real account.
Side Effects: Opens an isolated browser context with temporary localStorage.
    Does not modify project files or contact Telegram.
"""
import os
from playwright.sync_api import sync_playwright, expect

URL = os.environ.get('LISKA_TEST_URL', 'http://127.0.0.1:5173/')
KEY = 'liska-reads:progress:v1:demo-book'

def check_progress_module(page):
    # Run the former Node.js unit scenarios in the browser's JavaScript engine.
    results = page.evaluate(r"""async () => {
      const { BOOK_ID, STORAGE_KEY, parseProgress, clampPosition, formatTime,
              readProgress, writeProgress } = await import('./src/progress.js');
      const ids = ['chapter-01', 'chapter-02'];
      const valid = {version:1,bookId:BOOK_ID,chapterId:ids[1],positionSeconds:42.5,
                     speed:1.25,completed:false,updatedAt:123};
      const results = [];
      function equal(actual, expected) {
        if (JSON.stringify(actual) !== JSON.stringify(expected)) {
          throw new Error('Unexpected progress result');
        }
      }
      function raises(fn) {
        let thrown = false;
        try { fn(); } catch { thrown = true; }
        if (!thrown) throw new Error('Expected storage error');
      }
      function check(name, fn) { fn(); results.push(name); }
      check('valid progress round trip', () => equal(parseProgress(JSON.stringify(valid), ids), valid));
      check('missing or malformed progress', () => {
        for (const raw of [null, '', '{', 'null', '[]']) equal(parseProgress(raw, ids), null);
      });
      check('reject invalid progress fields', () => {
        for (const patch of [{version:2}, {bookId:'other'}, {chapterId:'unknown'},
          {positionSeconds:-1}, {positionSeconds:'12'}, {speed:9}, {completed:'false'},
          {completed:true,chapterId:ids[0]}, {updatedAt:-1}]) {
          equal(parseProgress(JSON.stringify({...valid,...patch}), ids), null);
        }
      });
      check('clamp positions', () => {
        equal(clampPosition(-4,100),0); equal(clampPosition(104,100),100);
        equal(clampPosition(42,100),42); equal(clampPosition(42,NaN),0);
        equal(clampPosition(Infinity,100),0);
      });
      check('format playback times', () => {
        equal(formatTime(65.9),'1:05'); equal(formatTime(3665),'1:01:05'); equal(formatTime(NaN),'0:00');
      });
      check('storage adapter', () => {
        const map = new Map();
        const storage = {getItem:k=>map.get(k)??null,setItem:(k,v)=>map.set(k,v)};
        writeProgress(storage,valid); equal(map.has(STORAGE_KEY),true);
        equal(readProgress(storage,ids),valid);
      });
      check('storage errors propagate to the UI boundary', () => {
        const broken = {getItem(){throw Error('denied')},setItem(){throw Error('quota')}};
        raises(()=>readProgress(broken,ids)); raises(()=>writeProgress(broken,valid));
      });
      return results;
    }""")
    assert len(results) == 7
    for name in results:
        print(f'PASS: {name}')


def check_telegram_ui(browser):
    with browser.new_context(viewport={'width': 320, 'height': 700}, color_scheme='dark') as context:
        context.add_init_script("""(() => {
          const events = {};
          window.sdkCalls = {ready: 0, expand: 0};
          window.Telegram = {WebApp: {
            initData: 'synthetic-ui-fixture', colorScheme: 'light',
            themeParams: {bg_color: '#fefefe', text_color: '#111111',
                          button_color: '#004488', button_text_color: '#ffffff'},
            safeAreaInset: {top: 20, right: 3, bottom: 10, left: 3},
            contentSafeAreaInset: {top: 12, right: 0, bottom: 4, left: 0},
            isVersionAtLeast: version => version === '8.0',
            onEvent: (name, callback) => { events[name] = callback; },
            ready: () => { window.sdkCalls.ready++; },
            expand: () => { window.sdkCalls.expand++; }
          }};
          window.emitSdkEvent = name => events[name]();
        })();""")
        page = context.new_page()
        errors = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(URL)
        expect(page.locator('html')).to_have_attribute('data-telegram-theme', 'light')
        expect(page.locator('.tag')).to_have_text('TELEGRAM MINI APP / 0.1')
        expect(page.locator('body')).to_have_css('background-color', 'rgb(254, 254, 254)')
        expect(page.locator('#play')).to_have_css('background-color', 'rgb(0, 68, 136)')
        expect(page.locator('#play')).to_have_css('color', 'rgb(255, 255, 255)')
        assert page.evaluate('window.sdkCalls') == {'ready': 1, 'expand': 1}
        expect(page.locator('main')).to_have_css('padding-top', '56px')
        expect(page.locator('main')).to_have_css('padding-bottom', '54px')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        print('PASS: Mini App init, light theme, mobile layout and initial insets')
        page.evaluate("""() => {
          const app = Telegram.WebApp;
          app.colorScheme = 'dark';
          app.themeParams = {bg_color: '#101010', text_color: '#eeeeee'};
          emitSdkEvent('themeChanged');
          app.safeAreaInset.top = 30;
          emitSdkEvent('safeAreaChanged');
          app.contentSafeAreaInset.top = 16;
          emitSdkEvent('contentSafeAreaChanged');
        }""")
        expect(page.locator('html')).to_have_attribute('data-telegram-theme', 'dark')
        expect(page.locator('body')).to_have_css('background-color', 'rgb(16, 16, 16)')
        expect(page.locator('#play')).to_have_css('background-color', 'rgb(155, 213, 182)')
        expect(page.locator('main')).to_have_css('padding-top', '70px')
        expect(page.locator('#play')).to_be_enabled()
        assert page.locator('#audio').evaluate('(audio) => audio.paused')
        assert not errors, errors
        print('PASS: live theme and inset changes without interrupting player initialization')

    with browser.new_context(color_scheme='dark') as context:
        context.add_init_script("""(() => {
          window.sdkEvents = [];
          window.Telegram = {WebApp: {
            initData: 'synthetic-ui-fixture', colorScheme: 'light', themeParams: {},
            isVersionAtLeast: () => false,
            onEvent: name => window.sdkEvents.push(name), ready() {}, expand() {}
          }};
        })();""")
        page = context.new_page()
        page.goto(URL)
        expect(page.locator('html')).to_have_attribute('data-telegram-theme', 'light')
        expect(page.locator('body')).to_have_css('background-color', 'rgb(245, 244, 239)')
        expect(page.locator('main')).to_have_css('padding-top', '24px')
        assert page.evaluate('window.sdkEvents') == ['themeChanged']
        expect(page.locator('#play')).to_be_enabled()
        print('PASS: older SDK without safe-area APIs')

    with browser.new_context(color_scheme='dark') as context:
        context.add_init_script("""(() => {
          window.Telegram = {WebApp: {initData: '', colorScheme: 'light',
            ready() { throw new Error('Unexpected SDK ready'); }}};
        })();""")
        page = context.new_page()
        page.goto(URL)
        expect(page.locator('#play')).to_be_enabled()
        assert page.locator('html').get_attribute('data-telegram-theme') is None
        expect(page.locator('body')).to_have_css('background-color', 'rgb(21, 28, 25)')
        expect(page.locator('.tag')).to_have_text('LOCAL PROTOTYPE / 0.1')
        print('PASS: SDK without launch data preserves ordinary browser mode')


with sync_playwright() as pw:
    options = {'headless': True, 'args': ['--no-sandbox']}
    if os.environ.get('CHROMIUM_PATH'):
        options['executable_path'] = os.environ['CHROMIUM_PATH']
    browser = pw.chromium.launch(**options)
    context = browser.new_context(viewport={'width': 390, 'height': 844})
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.context.route('https://telegram.org/js/telegram-web-app.js', lambda route: route.abort())
    page.goto(URL)
    if URL.startswith('http://'):
        assert page.locator('script[src="https://telegram.org/js/telegram-web-app.js"]').count() == 0
        assert page.locator('html').get_attribute('data-telegram-theme') is None
        print('PASS: local HTTP does not load Telegram SDK')
    check_progress_module(page)
    audio = page.locator('#audio')
    play = page.locator('#play')
    expect(play).to_be_enabled()
    assert audio.evaluate('(a) => a.duration') > 60
    play.click()
    page.wait_for_function("document.querySelector('audio').currentTime > 0.3")
    play.click()
    expect(play).to_have_text('Play')
    print('PASS: load, play, pause')
    page.locator('#forward').click()
    page.wait_for_function("document.querySelector('audio').currentTime > 30 && !document.querySelector('audio').seeking")
    page.locator('#back').click()
    page.wait_for_function("document.querySelector('audio').currentTime > 15 && document.querySelector('audio').currentTime < 17 && !document.querySelector('audio').seeking")
    print('PASS: forward and backward seeking')
    page.locator('#next').click()
    expect(page.locator('#chapter-title')).to_contain_text('Chapter 2')
    expect(play).to_be_enabled()
    page.locator('#speed').select_option('1.5')
    page.locator('#forward').click()
    page.wait_for_function("document.querySelector('audio').currentTime >= 29 && !document.querySelector('audio').seeking")
    saved = page.evaluate('(key) => JSON.parse(localStorage.getItem(key))', KEY)
    assert saved['chapterId'] == 'chapter-02' and saved['speed'] == 1.5
    page.reload()
    expect(play).to_be_enabled()
    page.wait_for_function("document.querySelector('audio').currentTime >= 29 && !document.querySelector('audio').seeking")
    assert abs(audio.evaluate('(a) => a.currentTime') - saved['positionSeconds']) < 1
    assert audio.evaluate('(a) => a.paused && a.playbackRate === 1.5')
    print('PASS: restore chapter, position, speed without autoplay')
    page.locator('#previous').click()
    expect(play).to_be_enabled()
    play.click()
    audio.evaluate('(a) => a.currentTime = a.duration - 0.6')
    expect(page.locator('#chapter-title')).to_contain_text('Chapter 2', timeout=10000)
    page.wait_for_function("!document.querySelector('audio').paused && document.querySelector('audio').currentTime > 0.1")
    print('PASS: automatic next chapter')
    # Wait for the periodic checkpoint while playing.
    page.wait_for_function('(key) => JSON.parse(localStorage.getItem(key)).positionSeconds > 1', arg=KEY, timeout=10000)
    checkpoint = page.evaluate('(key) => JSON.parse(localStorage.getItem(key))', KEY)
    assert checkpoint['chapterId'] == 'chapter-02'
    print('PASS: periodic playback checkpoint')
    audio.evaluate('(a) => a.currentTime = a.duration - 0.5')
    expect(play).to_have_text('Restart', timeout=10000)
    page.reload()
    expect(play).to_have_text('Restart')
    expect(play).to_be_enabled()
    play.click()
    expect(page.locator('#chapter-title')).to_contain_text('Chapter 1')
    page.wait_for_function("!document.querySelector('audio').paused && document.querySelector('audio').currentTime > 0.1")
    print('PASS: completion, restore completion, restart')
    page.locator('#play').click()
    page.evaluate('(key) => localStorage.setItem(key,"{invalid")', KEY)
    # A new document avoids a pagehide checkpoint overwriting intentionally invalid data.
    other = page.context.new_page()
    other.goto(URL)
    expect(other.locator('#play')).to_be_enabled()
    expect(other.locator('#chapter-title')).to_contain_text('Chapter 1')
    assert other.locator('#audio').evaluate('(a) => a.currentTime') < 1
    print('PASS: malformed storage recovery')
    assert not errors, errors
    check_telegram_ui(browser)
    browser.close()
