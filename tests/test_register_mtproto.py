import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as NS
import unittest

from scripts.register_mtproto import register, atomic_save


class Iterator:
    def __init__(self, data):
        self.parts = iter([data[:2], data[2:]])
    def __aiter__(self):
        return self
    async def __anext__(self):
        try:
            return next(self.parts)
        except StopIteration:
            raise StopAsyncIteration
    async def close(self):
        pass


class Client:
    def __init__(self, messages):
        self.messages = {m.id: m for m in messages}
        self.downloads = []
    async def get_messages(self, peer, ids):
        return [self.messages.get(i) for i in ids] if isinstance(ids, list) else self.messages.get(ids)
    def iter_download(self, document, **kwargs):
        self.downloads.append(document.id)
        return Iterator(document.data)


def message(i, name, data):
    return NS(id=i, chat_id=-100123, document=NS(id=i+100, size=len(data), data=data), file=NS(name=name))


class RegistrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'catalog.json'
        self.tracks = []
        for i, data in enumerate([b'abc', b'def'], 1):
            digest = hashlib.sha256(data).hexdigest()
            self.tracks.append(dict(trackId='book-'+digest, sequence=i, sourceFile=f'{i}.mp3', sizeBytes=3, sha256=digest, telegram={}))
        self.path.write_text(json.dumps(dict(schemaVersion=1, bookId='book', trackCount=2, tracks=self.tracks)))

    async def execute(self, client):
        return await register(client, None, -100123, self.path, 1, 10)

    async def test_hash_and_resume(self):
        client = Client([message(1,'1.mp3',b'bad'), message(2,'1.mp3',b'abc'), message(3,'2.mp3',b'def')])
        self.assertTrue(await self.execute(client))
        self.assertEqual(client.downloads, [101,102,103])
        tracks = json.loads(self.path.read_bytes())['tracks']
        self.assertEqual(tracks[0]['mtproto']['messageId'], 2)
        self.assertEqual(tracks[0]['telegram'], {})
        self.assertTrue(await self.execute(client))
        self.assertEqual(client.downloads, [101,102,103])

    async def test_partial_checkpoint(self):
        client = Client([message(2,'1.mp3',b'abc')])
        self.assertFalse(await self.execute(client))
        self.assertIn('mtproto', json.loads(self.path.read_bytes())['tracks'][0])
        client.messages[3] = message(3,'2.mp3',b'def')
        self.assertTrue(await self.execute(client))
        self.assertEqual(client.downloads, [102,103])

    async def test_changed_document_rejected(self):
        client = Client([message(2,'1.mp3',b'abc'), message(3,'2.mp3',b'def')])
        self.assertTrue(await self.execute(client))
        before = self.path.read_bytes()
        client.messages[2].document.id = 999
        with self.assertRaises(ValueError):
            await self.execute(client)
        self.assertEqual(self.path.read_bytes(), before)

    async def test_metadata_then_verify(self):
        client = Client([message(2,'1.mp3',b'abc'), message(3,'2.mp3',b'def')])
        self.assertTrue(await register(client, None, -100123, self.path, 1, 10, False))
        self.assertEqual(client.downloads, [])
        self.assertIsNone(json.loads(self.path.read_bytes())['tracks'][0]['mtproto']['sha256'])
        self.assertTrue(await self.execute(client))
        self.assertEqual(client.downloads, [102,103])
        self.assertTrue(await register(client, None, -100123, self.path, 1, 10, False))
        self.assertEqual(client.downloads, [102,103])

    async def test_ambiguous_metadata_refused(self):
        client = Client([message(1,'1.mp3',b'bad'), message(2,'1.mp3',b'abc'), message(3,'2.mp3',b'def')])
        self.assertFalse(await register(client, None, -100123, self.path, 1, 10, False))
        self.assertEqual(client.downloads, [])
        self.assertNotIn('mtproto', json.loads(self.path.read_bytes())['tracks'][0])

    def test_external_catalog_change(self):
        before = self.path.read_bytes()
        self.path.write_bytes(b'changed')
        with self.assertRaises(RuntimeError):
            atomic_save(self.path, {}, before)
        self.assertEqual(self.path.read_bytes(), b'changed')
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
