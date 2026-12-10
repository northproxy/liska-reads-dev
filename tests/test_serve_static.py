"""Purpose: Verify the local HTTP server and its public asset boundary.
Phase: 1.3.2 — Telegram Playback and local regression.
Lifecycle: DEVELOPMENT.
Description: Run with unittest; use a temporary project, loopback HTTP,
    and mocked Telegram transport. No bot token or external network is required.
Side Effects: Creates and cleans up temporary fixtures and test sockets.
"""

import hashlib
from http.client import HTTPConnection
from io import BytesIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from scripts.serve_static import create_server, ROOT, ROUTES, DEMO_AUDIO
from scripts.register_telegram import Telegram

PUBLIC = {
    '/': ('app/index.html', 'text/html; charset=utf-8'),
    '/index.html': ('app/index.html', 'text/html; charset=utf-8'),
    '/style.css': ('app/style.css', 'text/css; charset=utf-8'),
    '/src/main.js': ('app/src/main.js', 'text/javascript; charset=utf-8'),
    '/src/progress.js': ('app/src/progress.js', 'text/javascript; charset=utf-8'),
    '/audio/chapter-01.mp3': ('app/public/audio/chapter-01.mp3', 'audio/mpeg'),
    '/audio/chapter-02.mp3': ('app/public/audio/chapter-02.mp3', 'audio/mpeg'),
}
AUDIO = bytes(range(256)) * 300
AUDIO_URL = '/audio/chapter-01.mp3'
PRIVATE = b'PRIVATE TEST SENTINEL'


def request(server, path, method='GET', headers=None):
    conn = HTTPConnection(*server.server_address, timeout=5)
    try:
        conn.request(method, path, headers=headers or {})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


class StaticServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.temp.cleanup)
        cls.root = Path(cls.temp.name)
        for path, _ in PUBLIC.values():
            target = cls.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(AUDIO if target.suffix == '.mp3' else b'Public test asset')
        for path in ('.env', 'library/telegram-demo/catalog.json',
                     'app/public/secret.json', 'app/src/secret.js', 'dist/index.html',
                     'scripts/private.py', 'app/public/audio/private.mp3'):
            target = cls.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(PRIVATE)
        cls.server = create_server(cls.root, port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.addClassCleanup(cls.stop_server)

    @classmethod
    def stop_server(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)

    def test_exact_allowlist_and_loopback(self):
        self.assertEqual(ROUTES, PUBLIC)
        self.assertEqual(self.server.server_address[0], '127.0.0.1')

    def test_all_public_assets(self):
        for url, (path, mime) in PUBLIC.items():
            with self.subTest(url=url):
                code, headers, body = request(self.server, url)
                expected = (self.root / path).read_bytes()
                self.assertEqual(code, 200)
                self.assertEqual(body, expected)
                self.assertEqual(headers['Content-Type'], mime)
                self.assertEqual(headers['Content-Length'], str(len(expected)))
                self.assertEqual(headers['Cache-Control'], 'no-store')
                if mime == 'audio/mpeg':
                    self.assertEqual(headers['X-Liska-Media-Source'], 'local')

    def test_bounded_range(self):
        code, h, body = request(self.server, AUDIO_URL, headers={'Range': 'bytes=100-199'})
        self.assertEqual((code, body), (206, AUDIO[100:200]))
        self.assertEqual(h['Content-Length'], '100')
        self.assertEqual(h['Content-Range'], f'bytes 100-199/{len(AUDIO)}')
        self.assertEqual(h['Accept-Ranges'], 'bytes')

    def test_open_suffix_and_clamped_ranges(self):
        for value, expected in (
            ('bytes=100-', AUDIO[100:]), ('bytes=-99', AUDIO[-99:]),
            ('bytes=0-999999', AUDIO), ('bytes=-999999', AUDIO),
        ):
            with self.subTest(value=value):
                code, h, body = request(self.server, AUDIO_URL, headers={'Range': value})
                self.assertEqual((code, body), (206, expected))
                self.assertEqual(h['Content-Length'], str(len(expected)))

    def test_invalid_ranges(self):
        for value in ('bytes=999999-', 'bytes=9-2', 'bytes=-0', 'bytes=-',
                      'bytes=0-1,4-5', 'items=0-2', 'bytes=a-b', 'bytes=' + '9' * 200):
            with self.subTest(value=value):
                code, h, body = request(self.server, AUDIO_URL, headers={'Range': value})
                self.assertEqual((code, body), (416, b''))
                self.assertEqual(h['Content-Range'], f'bytes */{len(AUDIO)}')

    def test_head(self):
        for headers in ({}, {'Range': 'bytes=0-99'}):
            code, h, body = request(self.server, AUDIO_URL, 'HEAD', headers)
            self.assertEqual((code, body), (200, b''))
            self.assertEqual(h['Content-Length'], str(len(AUDIO)))
            self.assertNotIn('Content-Range', h)

    def test_private_paths_and_traversal(self):
        for path in ('/.env', '/library/telegram-demo/catalog.json', '/app/public/secret.json',
                     '/secret.json', '/src/secret.js', '/dist/index.html', '/scripts/private.py',
                     '/audio/private.mp3', '/audio/', '/src/', '/.git/config',
                     '/../.env', '/%2e%2e/.env', '/src/../../.env', '/src/%2e%2e/%2e%2e/.env',
                     '/audio/chapter-01.txt', '/app/index.html'):
            with self.subTest(path=path):
                for method in ('GET', 'HEAD'):
                    code, _, body = request(self.server, path, method)
                    self.assertEqual(code, 404)
                    self.assertNotIn(PRIVATE, body)

    def test_methods(self):
        for method in ('POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'):
            code, headers, body = request(self.server, '/', method)
            self.assertEqual((code, body), (405, b''))
            self.assertEqual(headers['Allow'], 'GET, HEAD')

    def test_linked_asset(self):
        path = self.root / 'app/style.css'
        original = path.read_bytes()
        path.unlink()
        try:
            try:
                path.symlink_to(self.root / '.env')
            except (OSError, NotImplementedError):
                self.skipTest('Creating symlinks is not allowed in this environment')
            code, _, body = request(self.server, '/style.css')
            self.assertEqual(code, 404)
            self.assertNotIn(PRIVATE, body)
        finally:
            path.unlink(missing_ok=True)
            path.write_bytes(original)


class TelegramPlaybackTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.catalog_path = self.root / 'library/telegram-demo/catalog.json'
        self.catalog_path.parent.mkdir(parents=True)
        self.audio = {'chapter-01.mp3': AUDIO, 'chapter-02.mp3': AUDIO[::-1] + b'02'}
        self.catalog = dict(schemaVersion=1, bookId='telegram-demo', trackCount=2, tracks=[])
        samples = {}
        for i, (name, data) in enumerate(self.audio.items(), 1):
            digest = hashlib.sha256(data).hexdigest()
            samples[name] = (len(data), hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest())
            self.catalog['tracks'].append(dict(
                sourceFile=name, sizeBytes=len(data), sha256=digest, trackId=f'telegram-demo-{digest}',
                telegram=dict(chatId=-100123, messageId=i, fileId=f'fixture-{i}', fileUniqueId=f'unique-{i}')))
            # Different local bytes prove the Telegram route cannot serve the local file.
            target = self.root / 'app/public/audio' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b'LOCAL ONLY')
        sample_patch = patch.dict(DEMO_AUDIO, samples, clear=True)
        sample_patch.start()
        self.addCleanup(sample_patch.stop)
        self.save_catalog()
        self.api = Telegram('123:fixture-token')
        self.api.call = Mock(side_effect=lambda method, **kw: {'file_path': f'audio/{kw["file_id"]}.mp3'})
        self.api.opener = Mock()
        self.api.opener.open.side_effect = lambda url, **kw: BytesIO(
            self.audio['chapter-01.mp3'] if url.endswith('fixture-1.mp3') else self.audio['chapter-02.mp3'])

    def save_catalog(self):
        self.catalog_path.write_text(json.dumps(self.catalog), encoding='utf-8')

    def start_server(self):
        server = create_server(self.root, port=0, telegram_api=self.api)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server

    def test_both_downloads_verified_and_served_without_local_audio(self):
        # Reverse catalog order: the stable demo URLs are mapped by sourceFile.
        self.catalog['tracks'].reverse()
        self.save_catalog()
        for name in self.audio:
            (self.root / 'app/public/audio' / name).unlink()
        before = self.catalog_path.read_bytes()
        server = self.start_server()
        self.assertEqual(self.api.call.call_count, 2)
        self.assertEqual(self.api.opener.open.call_count, 2)
        self.assertEqual([call.kwargs['file_id'] for call in self.api.call.call_args_list],
                         ['fixture-1', 'fixture-2'])
        self.assertTrue(all(call.args == ('getFile',) for call in self.api.call.call_args_list))
        for name, expected in self.audio.items():
            code, headers, body = request(server, f'/audio/{name}')
            self.assertEqual((code, body), (200, expected))
            self.assertEqual(headers['X-Liska-Media-Source'], 'telegram')
            self.assertEqual(headers['Cache-Control'], 'no-store')
            self.assertEqual(headers['Content-Type'], 'audio/mpeg')
            self.assertEqual(headers['Content-Length'], str(len(expected)))
            self.assertEqual(headers['Cross-Origin-Resource-Policy'], 'same-origin')
        self.assertEqual(self.api.opener.open.call_count, 2)
        self.assertEqual(self.catalog_path.read_bytes(), before)
        self.assertEqual([p for p in self.root.rglob('*') if p.is_file()], [self.catalog_path])

    def test_ranges_and_head_from_cache(self):
        server = self.start_server()
        for name, expected in self.audio.items():
            url = f'/audio/{name}'
            for value, start, end in (('bytes=100-199', 100, 199),
                                      ('bytes=100-', 100, len(expected) - 1),
                                      ('bytes=-99', len(expected) - 99, len(expected) - 1),
                                      ('bytes=0-999999', 0, len(expected) - 1)):
                code, headers, body = request(server, url, headers={'Range': value})
                self.assertEqual((code, body), (206, expected[start:end + 1]))
                self.assertEqual(headers['Content-Range'], f'bytes {start}-{end}/{len(expected)}')
                self.assertEqual(headers['Content-Length'], str(len(body)))
                self.assertEqual(headers['X-Liska-Media-Source'], 'telegram')
            code, headers, body = request(server, url, 'HEAD', {'Range': 'bytes=0-99'})
            self.assertEqual((code, body), (200, b''))
            self.assertEqual(headers['Content-Length'], str(len(expected)))
            self.assertNotIn('Content-Range', headers)
            for value in ('bytes=999999-', 'bytes=-0', 'bytes=0-1,4-5'):
                code, headers, body = request(server, url, headers={'Range': value})
                self.assertEqual((code, body), (416, b''))
                self.assertEqual(headers['Content-Range'], f'bytes */{len(expected)}')
        self.assertEqual(self.api.opener.open.call_count, 2)

    def test_private_catalog_and_unapproved_routes_not_served(self):
        server = self.start_server()
        for url in ('/library/telegram-demo/catalog.json', '/.env', '/scripts/register_telegram.py',
                    '/audio/fixture-1.mp3', '/audio/private.mp3', '/audio/../chapter-01.mp3'):
            for method in ('GET', 'HEAD'):
                code, headers, body = request(server, url, method)
                self.assertEqual(code, 404)
                self.assertNotIn(b'fixture-token', body)
                self.assertNotIn(b'fixture-1', body)
        code, headers, body = request(server, AUDIO_URL, 'POST')
        self.assertEqual((code, body), (405, b''))

    def test_missing_cache_entry_never_falls_back_to_local(self):
        server = self.start_server()
        del server.telegram_audio[AUDIO_URL]
        code, _, body = request(server, AUDIO_URL)
        self.assertEqual(code, 503)
        self.assertNotIn(b'LOCAL ONLY', body)

    def test_invalid_catalog_rejected_before_network(self):
        original = json.dumps(self.catalog)
        for key, value in (('sourceFile', '../chapter-01.mp3'), ('sizeBytes', 20 * 1024 * 1024 + 1),
                           ('sha256', 'not-a-digest'), ('telegram', {})):
            with self.subTest(key=key):
                self.catalog = json.loads(original)
                self.catalog['tracks'][0][key] = value
                self.save_catalog()
                with self.assertRaises(ValueError):
                    create_server(self.root, port=0, telegram_api=self.api)
        self.catalog = json.loads(original)
        self.catalog['tracks'][1]['telegram']['chatId'] = -100456
        self.save_catalog()
        with self.assertRaises(ValueError):
            create_server(self.root, port=0, telegram_api=self.api)
        self.api.call.assert_not_called()

    def test_missing_catalog_never_falls_back_to_local(self):
        self.catalog_path.unlink()
        with self.assertRaises(FileNotFoundError):
            create_server(self.root, port=0, telegram_api=self.api)
        self.api.call.assert_not_called()

    def test_incorrect_sha256_rejected(self):
        track = self.catalog['tracks'][1]
        track['sha256'] = '0' * 64
        track['trackId'] = 'telegram-demo-' + track['sha256']
        self.save_catalog()
        with self.assertRaisesRegex(ValueError, 'does not match the catalog'):
            create_server(self.root, port=0, telegram_api=self.api)
        self.assertEqual(self.api.opener.open.call_count, 2)

    def test_unapproved_bytes_rejected_even_with_matching_sha256(self):
        name = 'chapter-01.mp3'
        self.audio[name] = b'x' * len(self.audio[name])
        track = self.catalog['tracks'][0]
        track['sha256'] = hashlib.sha256(self.audio[name]).hexdigest()
        track['trackId'] = 'telegram-demo-' + track['sha256']
        self.save_catalog()
        with self.assertRaisesRegex(ValueError, 'not an approved public sample'):
            create_server(self.root, port=0, telegram_api=self.api)

    def test_short_and_oversized_download_rejected(self):
        for data in (b'x', AUDIO + b'x'):
            with self.subTest(size=len(data)):
                self.api.opener.open.side_effect = lambda *a, **kw: BytesIO(data)
                with self.assertRaisesRegex(RuntimeError, 'size verification failed'):
                    create_server(self.root, port=0, telegram_api=self.api)

    def test_api_error_does_not_expose_secret(self):
        self.api.opener.open.side_effect = OSError('fixture-token private URL')
        with self.assertRaises(RuntimeError) as error:
            create_server(self.root, port=0, telegram_api=self.api)
        self.assertNotIn('fixture-token', str(error.exception))

    def test_invalid_api_file_path_rejected(self):
        self.api.call.side_effect = None
        self.api.call.return_value = {'file_path': '../secret'}
        with self.assertRaisesRegex(RuntimeError, 'Invalid Telegram file path'):
            create_server(self.root, port=0, telegram_api=self.api)
        self.api.opener.open.assert_not_called()


class RepositoryAssetsTests(unittest.TestCase):
    def test_expected_client_files_exist(self):
        for relative, _ in PUBLIC.values():
            self.assertTrue((ROOT / relative).is_file(), relative)
        self.assertIn('./src/main.js', (ROOT / 'app/index.html').read_text(encoding='utf-8'))

    def test_only_original_synthetic_audio_in_routes(self):
        # Git blob hashes of the two approved synthetic recordings in main.
        for name, expected in (
            ('chapter-01.mp3', '02c826dc0974617875ecab56c09b37d31fc64550'),
            ('chapter-02.mp3', '9a2e4670708662dc06162991950d59111874ddde'),
        ):
            data = (ROOT / 'app/public/audio' / name).read_bytes()
            actual = hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()
            self.assertEqual(actual, expected, f'Unexpected public audio: {name}')
            self.assertEqual(DEMO_AUDIO[name], (len(data), expected))
