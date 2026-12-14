"""Purpose: Verify protected Mini App startup in Chromium with synthetic HTTPS.
Phase: 1.4.2 — Hosting Evaluation.
Lifecycle: DEVELOPMENT.
Description: Run with the existing optional Python Playwright installation.
    Route all browser requests to local fixtures; no real Telegram SDK, bot,
    tunnel or private book is needed. Verify auth-before-media and cookie use.
Side Effects: Opens isolated browser contexts with temporary cookies and
    localStorage. Reads only public application files; writes no project files.
"""

import json
import os
from pathlib import Path
import re
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright, expect

ROOT = Path(__file__).resolve().parents[1]
HOST = 'liska-external-test.invalid'
URL = f'https://{HOST}/mtproto/'
COOKIE = '__Host-liska_session=' + 'A' * 43
LAUNCH = 'synthetic-browser-launch-data'
ASSETS = {
    '/mtproto/': ('app/index.html', 'text/html'),
    '/mtproto/style.css': ('app/style.css', 'text/css'),
    '/mtproto/src/main.js': ('app/src/main.js', 'text/javascript'),
    '/mtproto/src/progress.js': ('app/src/progress.js', 'text/javascript'),
    '/mtproto/src/telegram.js': ('app/src/telegram.js', 'text/javascript'),
}
MEDIA = '/mtproto/audio/1.mp3'


def check(browser, *, launch=LAUNCH, allowed=True, issue_cookie=True):
    calls, violations, errors = [], [], []
    audio = (ROOT / 'app/public/audio/chapter-01.mp3').read_bytes()
    with browser.new_context() as context:
        context.add_init_script('window.Telegram = {WebApp: {initData: ' + json.dumps(launch) +
                                ", colorScheme: 'light', themeParams: {}, ready() {}, expand() {}, onEvent() {}}};")

        def serve(route):
            request = route.request
            url = urlsplit(request.url)
            if url.scheme != 'https' or url.hostname != HOST:
                violations.append('Unexpected external request')
                route.abort()
                return
            if url.path in ASSETS:
                path, mime = ASSETS[url.path]
                route.fulfill(status=200, content_type=mime, body=(ROOT / path).read_bytes())
                return
            headers = request.all_headers()
            if url.path == '/mtproto/auth':
                calls.append('auth')
                if (request.method != 'POST' or request.post_data != launch or url.query
                        or headers.get('origin') != f'https://{HOST}'):
                    violations.append('Incorrect authentication request')
                response_headers = {'Cache-Control': 'private, no-store'}
                if allowed and issue_cookie:
                    response_headers['Set-Cookie'] = COOKIE + '; Path=/; Secure; HttpOnly; SameSite=Lax'
                route.fulfill(status=204 if allowed else 403, headers=response_headers)
                return
            if url.path in ('/mtproto/catalog.json', MEDIA):
                calls.append('catalog' if url.path.endswith('catalog.json') else 'audio')
                if COOKIE not in headers.get('cookie', ''):
                    route.fulfill(status=403)
                    return
                if url.path.endswith('catalog.json'):
                    route.fulfill(status=200, content_type='application/json', body=json.dumps({
                        'bookId': 'sapiens', 'title': 'Synthetic protected book',
                        'chapters': [{'id': 'synthetic-1', 'title': 'Synthetic chapter', 'url': MEDIA}],
                    }))
                    return
                value = headers.get('range', '')
                match = re.fullmatch(r'bytes=(\d+)-(\d*)', value)
                if match:
                    start = int(match[1])
                    end = min(int(match[2]) if match[2] else len(audio) - 1, len(audio) - 1)
                    if start > end:
                        route.fulfill(status=416, headers={'Content-Range': f'bytes */{len(audio)}'})
                        return
                    route.fulfill(status=206, content_type='audio/mpeg', body=audio[start:end + 1], headers={
                        'Accept-Ranges': 'bytes', 'Content-Range': f'bytes {start}-{end}/{len(audio)}',
                        'Content-Length': str(end - start + 1), 'Cache-Control': 'private, no-store',
                    })
                    return
                route.fulfill(status=200, content_type='audio/mpeg', body=audio,
                              headers={'Accept-Ranges': 'bytes', 'Content-Length': str(len(audio))})
                return
            route.fulfill(status=404)

        context.route('**/*', serve)
        page = context.new_page()
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.goto(URL, wait_until='domcontentloaded')
        if launch and allowed and issue_cookie:
            expect(page.locator('#play')).to_be_enabled(timeout=15000)
            expect(page.locator('#book-title')).to_have_text('Synthetic protected book')
            assert calls[:3] == ['auth', 'catalog', 'audio'], calls
            assert not errors, errors
            # The browser must store the cookie without making it visible to JavaScript.
            assert COOKIE not in page.evaluate('document.cookie')
            assert any(c['name'] == '__Host-liska_session' and c['httpOnly'] and c['secure']
                       for c in context.cookies(URL))
        else:
            expect(page.locator('#status')).to_contain_text('unavailable', timeout=15000)
            expect(page.locator('#play')).to_be_disabled()
            expect(page.locator('#chapter-title')).to_have_text('Access unavailable')
            assert calls == ([] if not launch else ['auth', 'catalog'] if allowed else ['auth']), calls
            assert not page.locator('#audio').get_attribute('src')
            assert all('Protected book unavailable' in error for error in errors), errors
        assert not violations, violations


def main():
    with sync_playwright() as pw:
        options = {'headless': True, 'args': ['--no-sandbox']}
        if os.environ.get('CHROMIUM_PATH'):
            options['executable_path'] = os.environ['CHROMIUM_PATH']
        browser = pw.chromium.launch(**options)
        try:
            check(browser)
            print('PASS: HTTPS auth before catalog and cookie on media requests')
            check(browser, allowed=False)
            print('PASS: rejected authentication blocks catalog and audio')
            check(browser, launch='')
            print('PASS: ordinary browser without Telegram launch data is denied')
            check(browser, issue_cookie=False)
            print('PASS: missing session cookie blocks playback')
        finally:
            browser.close()


if __name__ == '__main__':
    main()
