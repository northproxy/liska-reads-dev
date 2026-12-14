"""Purpose: Verify the temporary Mini App access boundary and HTTP Range.
Phase: 1.4.2 — Hosting Evaluation.
Lifecycle: DEVELOPMENT.
Description: Run with unittest using synthetic signed launch data, a mocked
    book transport and a loopback HTTP server. No real Telegram account is used.
Side Effects: Opens temporary loopback sockets and creates temporary files.
    No external connections, credentials, channel changes or persistent data.
"""

import hashlib
import hmac
from http.client import HTTPConnection
import json
from pathlib import Path
import tempfile
import threading
import unittest
from types import SimpleNamespace
from urllib.parse import urlencode

from scripts.external_access import (COOKIE, ExternalAccess, INIT_DATA_TTL,
                                     MAX_INIT_DATA, MAX_SESSIONS, SESSION_TTL,
                                     verify_init_data)
from scripts.serve_static import create_server, CHUNK

HOST = 'liska-test.trycloudflare.com'
ORIGIN = 'https://' + HOST
TOKEN = '123456:synthetic_test_token'
USERS = (111111, 222222)
NOW = 1_800_000_000
MEDIA = '/mtproto/audio/1.mp3'
CATALOG = '/mtproto/catalog.json'
COVER = '/mtproto/cover'
AUTH = '/mtproto/auth'


def signed(uid=USERS[0], issued=NOW, token=TOKEN, **extra):
    fields = {'auth_date': str(issued), 'query_id': 'synthetic-query',
              'user': json.dumps({'id': uid, 'first_name': 'Тест'}, ensure_ascii=False),
              'signature': 'synthetic-signature'}
    fields.update(extra)
    secret = hmac.digest(b'WebAppData', token.encode(), 'sha256')
    message = '\n'.join(key + '=' + fields[key] for key in sorted(fields))
    fields['hash'] = hmac.digest(secret, message.encode(), 'sha256').hex()
    return urlencode(fields)


def cookie(token):
    return [f'{COOKIE}={token}']


class AccessTests(unittest.TestCase):
    def setUp(self):
        self.wall = NOW
        self.monotonic = 100.0
        self.access = ExternalAccess(HOST, TOKEN, USERS, wall_clock=lambda: self.wall,
                                     clock=lambda: self.monotonic)

    def test_signed_unicode_data_and_signature_field(self):
        for uid in USERS:
            self.assertEqual(verify_init_data(signed(uid), TOKEN, NOW), (uid, NOW))
            value = self.access.authorize(signed(uid), [])
            self.assertTrue(self.access.session_valid(cookie(value)))

    def test_tampering_invalid_hash_and_wrong_bot(self):
        raw = signed()
        for invalid in (raw.replace('111111', '222222'), raw[:-1] + ('a' if raw[-1] != 'a' else 'b'),
                        signed(token='999:wrong'), raw + '&hash=' + '0' * 64,
                        raw + '&user=x', raw + '&broken', 'user=%FF', ''):
            with self.subTest(case=invalid[:15]):
                self.assertIsNone(self.access.authorize(invalid, []))
        self.assertIsNone(verify_init_data('x' * (MAX_INIT_DATA + 1), TOKEN, NOW))

    def test_other_user_boolean_id_and_missing_fields(self):
        for raw in (signed(333333), signed(True), signed(-1), signed(0), signed(2**52),
                    signed(user='{}'), signed(user='null')):
            self.assertIsNone(self.access.authorize(raw, []))

    def test_freshness_and_future_date(self):
        self.assertIsNotNone(self.access.authorize(signed(issued=NOW - INIT_DATA_TTL), []))
        for issued in (NOW - INIT_DATA_TTL - 1, NOW + 31, 0):
            self.assertIsNone(self.access.authorize(signed(issued=issued), []))

    def test_existing_session_reuse_does_not_extend_expiry(self):
        value = self.access.authorize(signed(), [])
        self.wall += INIT_DATA_TTL + 1
        self.monotonic += INIT_DATA_TTL + 1
        self.assertEqual(self.access.authorize(signed(), cookie(value)), '')
        self.assertIsNone(self.access.authorize(signed(), []))
        self.monotonic = 100.0 + SESSION_TTL
        self.assertFalse(self.access.session_valid(cookie(value)))
        self.assertIsNone(self.access.authorize(signed(), cookie(value)))

    def test_account_switch_revokes_old_session(self):
        first = self.access.authorize(signed(USERS[0]), [])
        second = self.access.authorize(signed(USERS[1]), cookie(first))
        self.assertNotEqual(first, second)
        self.assertFalse(self.access.session_valid(cookie(first)))
        self.assertTrue(self.access.session_valid(cookie(second)))
        self.assertIsNone(self.access.authorize(signed(333333), cookie(second)))
        self.assertFalse(self.access.session_valid(cookie(second)))

    def test_cookie_validation_and_process_restart(self):
        value = self.access.authorize(signed(), [])
        self.assertFalse(self.access.session_valid([]))
        self.assertFalse(self.access.session_valid(cookie('x' * 43)))
        self.assertFalse(self.access.session_valid(cookie(value) * 2))
        self.assertFalse(self.access.session_valid([f'{COOKIE}={value}; {COOKIE}={value}']))
        other = ExternalAccess(HOST, TOKEN, USERS)
        self.assertFalse(other.session_valid(cookie(value)))

    def test_session_limit(self):
        values = []
        for _ in range(MAX_SESSIONS + 1):
            self.monotonic += 1
            values.append(self.access.authorize(signed(), []))
        self.assertFalse(self.access.session_valid(cookie(values[0])))
        self.assertTrue(all(self.access.session_valid(cookie(value)) for value in values[1:]))

    def test_config_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            with self.assertRaises(ValueError):
                ExternalAccess.from_config(root, HOST)
            for ids, token in (('', TOKEN), ('111111,111111', TOKEN), ('111111,222222,333333', TOKEN),
                               ('-1,222222', TOKEN), ('111111,222222', '')):
                (root / '.env').write_text(f'TELEGRAM_ALLOWED_USER_IDS={ids}\nTELEGRAM_BOT_TOKEN={token}\n')
                with self.assertRaises(ValueError):
                    ExternalAccess.from_config(root, HOST)
            (root / '.env').write_text(f'TELEGRAM_ALLOWED_USER_IDS=111111, 222222\nTELEGRAM_BOT_TOKEN={TOKEN}\n')
            access = ExternalAccess.from_config(root, HOST)
            self.assertEqual(access.origin, ORIGIN)
            self.assertTrue(access.authorize(signed(issued=int(access._wall_clock())), []))
        for host in ('https://' + HOST, HOST + '/mtproto/', '127.0.0.1:5174', 'evil.example', HOST + '.evil'):
            with self.assertRaises(ValueError):
                ExternalAccess(host, TOKEN, USERS)


class FakeTrack:
    def __init__(self):
        self.data = bytes(range(256)) * (CHUNK // 256 + 2)
        self.size = len(self.data)
        self.cache_id = 'synthetic-track'
        self.reads = []

    def read_block(self, offset):
        self.reads.append(offset)
        return self.data[offset:offset + CHUNK]


class ExternalHTTPTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name in ('app/index.html', 'app/style.css', 'app/src/main.js',
                     'app/src/progress.js', 'app/src/telegram.js', 'app/public/audio/chapter-01.mp3',
                     '.env', 'library/sapiens/catalog.json'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture')
        self.track = FakeTrack()
        self.book = SimpleNamespace(routes={MEDIA: self.track},
                                    config={'bookId': 'synthetic', 'chapters': [{'url': MEDIA}]},
                                    cover=(b'cover', 'image/png'))
        self.access = ExternalAccess(HOST, TOKEN, USERS, wall_clock=lambda: NOW)
        self.server = self.start_server(external_access=self.access)

    def start_server(self, **kwargs):
        server = create_server(self.root, port=0, book_source=self.book, **kwargs)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def request(self, path, method='GET', headers=None, body=None, server=None):
        server = server or self.server
        conn = HTTPConnection(*server.server_address, timeout=5)
        try:
            conn.request(method, path, body=body, headers=headers if headers is not None else {'Host': HOST})
            response = conn.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            conn.close()

    def login(self, raw=None, **extra):
        headers = {'Host': HOST, 'Origin': ORIGIN, 'Content-Type': 'text/plain; charset=UTF-8'}
        headers.update(extra)
        return self.request(AUTH, 'POST', headers, (signed() if raw is None else raw).encode())

    def authenticated_headers(self, uid=USERS[0]):
        code, headers, body = self.login(signed(uid))
        self.assertEqual((code, body), (204, b''))
        self.assertIn('no-store', headers['Cache-Control'])
        value = headers['Set-Cookie']
        for flag in ('Path=/', 'Secure', 'HttpOnly', 'SameSite=Lax', f'Max-Age={SESSION_TTL}'):
            self.assertIn(flag, value)
        self.assertNotIn('Domain=', value)
        return {'Host': HOST, 'Cookie': value.split(';', 1)[0]}

    def test_public_shell_and_private_paths(self):
        for route in ('/mtproto/', '/mtproto/style.css', '/mtproto/src/main.js',
                      '/mtproto/src/telegram.js', '/mtproto/src/progress.js'):
            self.assertEqual(self.request(route)[0], 200)
        headers = self.authenticated_headers()
        for route in ('/', '/.env', '/library/sapiens/catalog.json', '/audio/chapter-01.mp3',
                      '/mtproto/../.env', '/mtproto/unknown.mp3'):
            self.assertEqual(self.request(route, headers=headers)[0], 404)

    def test_anonymous_get_head_and_range_never_read_audio(self):
        for route in (MEDIA, CATALOG, COVER, '/mtproto/audio/chapter.mp3'):
            for method in ('GET', 'HEAD'):
                code, headers, body = self.request(route, method)
                self.assertEqual((code, body), (403, b''))
                self.assertIn('no-store', headers['Cache-Control'])
                self.assertNotIn('Content-Range', headers)
        for value in ('bytes=0-31', 'bytes=999999999-', 'invalid'):
            code, headers, body = self.request(MEDIA, headers={'Host': HOST, 'Range': value})
            self.assertEqual((code, body), (403, b''))
            self.assertNotIn('Content-Range', headers)
        self.assertEqual(self.track.reads, [])

    def test_bad_host_origin_and_cookie(self):
        headers = self.authenticated_headers()
        for changed in ({'Host': '127.0.0.1:5174'}, {'Host': 'wrong.trycloudflare.com'},
                        {'Origin': 'https://evil.example'}, {'Sec-Fetch-Site': 'cross-site'},
                        {'Cookie': f'{COOKIE}=' + 'x' * 43},
                        {'Cookie': headers['Cookie'] + '; ' + headers['Cookie']}):
            self.assertEqual(self.request(MEDIA, headers={**headers, **changed})[0], 403)
        self.assertEqual(self.track.reads, [])
        self.assertEqual(self.request('/mtproto/', headers={'Host': 'wrong.example'})[0], 403)
        self.assertEqual(self.login(Origin='https://evil.example')[0], 403)
        self.assertEqual(self.login(Host='wrong.example')[0], 403)
        self.assertEqual(self.login(**{'Sec-Fetch-Site': 'cross-site'})[0], 403)
        self.assertEqual(self.request(AUTH, 'POST', {'Host': HOST, 'Content-Type': 'text/plain'}, signed().encode())[0], 403)

    def test_login_denials_and_bad_body(self):
        for raw in (signed(333333), signed(issued=NOW - INIT_DATA_TTL - 1), signed(token='9:wrong'), 'garbage'):
            code, headers, body = self.login(raw)
            self.assertEqual((code, body), (403, b''))
            self.assertIn('Max-Age=0', headers['Set-Cookie'])
        self.assertEqual(self.login(**{'Content-Type': 'application/json'})[0], 400)
        self.assertEqual(self.login('x' * (MAX_INIT_DATA + 1))[0], 413)
        self.assertEqual(self.track.reads, [])

    def test_two_users_can_read_catalog_cover_and_range(self):
        for uid in USERS:
            headers = self.authenticated_headers(uid)
            code, h, body = self.request(CATALOG, headers=headers)
            self.assertEqual(code, 200)
            self.assertEqual(json.loads(body), self.book.config)
            self.assertIn('no-store', h['Cache-Control'])
            code, h, body = self.request(COVER, headers=headers)
            self.assertEqual((code, body), (200, self.book.cover[0]))
            self.assertIn('no-store', h['Cache-Control'])
            code, h, body = self.request(MEDIA, 'HEAD', headers)
            self.assertEqual((code, body), (200, b''))
            self.assertEqual(h['Content-Length'], str(self.track.size))
            self.assertIn('no-store', h['Cache-Control'])
            start, end = CHUNK - 10, CHUNK + 9
            code, h, body = self.request(MEDIA, headers={**headers, 'Range': f'bytes={start}-{end}'})
            self.assertEqual((code, body), (206, self.track.data[start:end + 1]))
            self.assertEqual(h['Content-Range'], f'bytes {start}-{end}/{self.track.size}')
            self.assertEqual(h['Content-Length'], '20')
            self.assertEqual(h['Accept-Ranges'], 'bytes')
            self.assertIn('private', h['Cache-Control'])
            self.assertIn('no-store', h['Cache-Control'])
            self.assertEqual(h['X-Liska-Media-Source'], 'mtproto')
            code, h, body = self.request(MEDIA, headers={**headers, 'Range': f'bytes={self.track.size}-'})
            self.assertEqual((code, body), (416, b''))
            self.assertEqual(h['Content-Range'], f'bytes */{self.track.size}')
            self.assertIn('no-store', h['Cache-Control'])
        self.assertEqual(self.track.reads, [0, CHUNK])
        # A previously authorized range must not be delivered anonymously from the shared LRU.
        self.assertEqual(self.request(MEDIA, headers={'Host': HOST, 'Range': 'bytes=0-31'})[0], 403)

    def test_local_book_mode_still_works_and_post_is_disabled(self):
        local = self.start_server()
        self.assertEqual(self.request(CATALOG, headers={}, server=local)[0], 200)
        self.assertEqual(self.request(MEDIA, headers={'Range': 'bytes=0-31'}, server=local)[0], 206)
        self.assertEqual(self.request(CATALOG, headers={'Host': HOST}, server=local)[0], 403)
        self.assertEqual(self.request(AUTH, 'POST', {}, body=b'ignored', server=local)[0], 405)
        with self.assertRaises(ValueError):
            create_server(self.root, port=0, external_access=self.access)
