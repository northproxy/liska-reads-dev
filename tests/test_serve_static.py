"""Purpose: Verify the local HTTP server and its public asset boundary.
Phase: 1.3 — Node.js removal.
Lifecycle: DEVELOPMENT.
Description: Run with unittest; use a temporary project and loopback HTTP.
Side Effects: Creates and cleans up temporary fixtures and test sockets.
"""

import hashlib
from http.client import HTTPConnection
from pathlib import Path
import tempfile
import threading
import unittest

from scripts.serve_static import create_server, ROOT, ROUTES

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
