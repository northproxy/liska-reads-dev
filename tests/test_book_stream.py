import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import threading
import unittest
from http.client import HTTPConnection

from scripts.book_stream import BookSource
from scripts.serve_static import create_server


class BookTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        tracks = []
        for i in (1, 2):
            digest = hashlib.sha256(bytes([i])*10).hexdigest()
            tracks.append(dict(sequence=i, trackId='sapiens-'+digest, sha256=digest, sizeBytes=10,
                               sourceFile='04_15.mp3' if i == 1 else 'second.mp3', title=str(i),
                               mtproto=dict(chatId=-100123, messageId=i, documentId=str(i+100), sha256=digest)))
        self.catalog = dict(schemaVersion=1, bookId='sapiens', trackCount=2, title='Book', tracks=tracks)
        self.book = BookSource(self.catalog, -100123, (1, 'hash', 'token'), (b'cover', 'image/jpeg'))
        self.addCleanup(self.book.loop.close)
        for i, source in enumerate(self.book.routes.values(), 1):
            source.read_block = lambda offset, i=i: bytes([i])*10
        self.server = create_server(Path(self.temp.name), port=0, book_source=self.book)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.stop)

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def get(self, url, method='GET', headers=None):
        conn = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            conn.request(method, url, headers=headers or {})
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    def test_cache_isolation(self):
        for i in (1, 2, 1):
            self.assertEqual(self.get(f'/mtproto/audio/{i}.mp3', headers={'Range':'bytes=1-3'}), (206, bytes([i])*3))
        self.assertEqual(len(self.server.stream_cache), 2)
        self.assertEqual(self.get('/mtproto/audio/chapter.mp3')[0], 404)

    def test_projection_and_boundaries(self):
        status, data = self.get('/mtproto/catalog.json')
        self.assertEqual(status, 200)
        self.assertEqual(len(json.loads(data)['chapters']), 2)
        for private in (b'messageId', b'documentId', b'chatId', b'sourceFile', b'sha256'):
            self.assertNotIn(private, data)
        self.assertEqual(json.loads(data)['legacyChapterId'], self.catalog['tracks'][0]['trackId'])
        self.assertEqual(self.get('/mtproto/cover'), (200, b'cover'))
        self.assertEqual(self.get('/mtproto/catalog.json', headers={'Origin':'https://example.org'})[0], 403)
        self.assertEqual(self.get('/library/sapiens/catalog.json')[0], 404)

    def test_duplicate_document_refused(self):
        self.catalog['tracks'][1]['mtproto']['documentId'] = '101'
        with self.assertRaises(ValueError):
            BookSource(self.catalog, -100123, (1, 'hash', 'token'))
