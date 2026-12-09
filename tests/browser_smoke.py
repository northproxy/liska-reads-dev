"""Run browser smoke scenarios against a running local static or Vite server."""
import os
from playwright.sync_api import sync_playwright, expect

URL = os.environ.get('LISKA_TEST_URL', 'http://127.0.0.1:5173/')
KEY = 'liska-reads:progress:v1:demo-book'

with sync_playwright() as pw:
    options = {'headless': True, 'args': ['--no-sandbox']}
    if os.environ.get('CHROMIUM_PATH'):
        options['executable_path'] = os.environ['CHROMIUM_PATH']
    browser = pw.chromium.launch(**options)
    page = browser.new_page(viewport={'width': 390, 'height': 844})
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(URL)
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
    browser.close()
