"""Shared MTProto session and public projection for a registered local book."""
import asyncio
import json
from pathlib import Path
import re

if __package__:
    from .probe_mtproto import StreamingSource, CHUNK, secret
    from .register_mtproto import private_catalog, validate_catalog, matches
else:
    from probe_mtproto import StreamingSource, CHUNK, secret
    from register_mtproto import private_catalog, validate_catalog, matches


class TrackSource:
    def __init__(self, book, track):
        self.book = book
        self.track = track
        self.size = track['sizeBytes']
        self.cache_id = track['mtproto']['documentId']

    def read_block(self, offset):
        if self.book.closed or not 0 <= offset < self.size or offset % CHUNK:
            raise ValueError('Invalid streaming offset or closed source')
        return self.book._call(self.book.read_track(self.track, offset), 45)


class BookSource(StreamingSource):
    def __init__(self, catalog, channel, credentials, cover=None):
        tracks = validate_catalog(catalog)
        seen_messages, seen_documents = set(), set()
        for track in tracks:
            m = track.get('mtproto')
            if (not isinstance(m, dict) or set(m) != {'chatId', 'messageId', 'documentId', 'sha256'}
                    or m['chatId'] != channel or type(m['messageId']) is not int or m['messageId'] <= 0
                    or not isinstance(m['documentId'], str) or not re.fullmatch(r'[1-9][0-9]*', m['documentId'])
                    or m['sha256'] not in (None, track['sha256'])
                    or m['messageId'] in seen_messages or m['documentId'] in seen_documents):
                raise ValueError('Invalid or incomplete MTProto registration')
            seen_messages.add(m['messageId'])
            seen_documents.add(m['documentId'])
        super().__init__(tracks[0], channel, tracks[0]['mtproto']['messageId'], *credentials)
        self.tracks = tracks
        self.documents = {}
        self.routes = {}
        chapters = []
        for track in tracks:
            url = f'/mtproto/audio/{track["sequence"]}.mp3'
            self.routes[url] = TrackSource(self, track)
            chapters.append(dict(id=track['trackId'], title=track['title'], url=url))
        self.cover = cover
        self.config = dict(bookId=catalog['bookId'], title=catalog['title'],
                           author=catalog.get('author'), narrator=catalog.get('narrator'),
                           cover='/mtproto/cover' if cover else None, chapters=chapters,
                           legacyChapterId=next((t['trackId'] for t in tracks if t['sourceFile'] == '04_15.mp3'), None))

    @classmethod
    def from_catalog(cls, root):
        path = private_catalog(root / 'library/sapiens/catalog.json', root)
        catalog = json.loads(path.read_bytes())
        demo = json.loads(private_catalog(root / 'library/telegram-demo/catalog.json', root).read_bytes())
        channels = {t['telegram']['chatId'] for t in demo['tracks']}
        if len(channels) != 1 or catalog['bookId'] != 'sapiens' or catalog['trackCount'] != 23:
            raise ValueError('Expected registered Sapiens catalog and demo channel')
        channel = channels.pop()
        cover = None
        if catalog.get('cover') in ('cover.jpg', 'cover.png'):
            from stat import S_ISREG, S_ISLNK, FILE_ATTRIBUTE_REPARSE_POINT
            target = path.parent / catalog['cover']
            info = target.lstat()
            if (not S_ISREG(info.st_mode) or S_ISLNK(info.st_mode)
                    or getattr(info, 'st_file_attributes', 0) & FILE_ATTRIBUTE_REPARSE_POINT
                    or info.st_size > 10 * 1024 * 1024):
                raise ValueError('Invalid cover file')
            data = target.read_bytes()
            png = target.suffix == '.png'
            if not data.startswith(b'\x89PNG\r\n\x1a\n' if png else b'\xff\xd8\xff'):
                raise ValueError('Invalid cover signature')
            cover = (data, 'image/png' if png else 'image/jpeg')
        api_id = int(secret('API ID: '))
        api_hash = secret('API hash: ')
        token = secret('Bot token: ')
        if api_id <= 0 or not re.fullmatch(r'[0-9a-fA-F]{32}', api_hash) or not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token):
            raise ValueError('Invalid credential format')
        return cls(catalog, channel, (api_id, api_hash, token), cover)

    async def _open(self):
        await super()._open()
        for track in self.tracks:
            await self.refresh_track(track)

    async def refresh_track(self, track):
        m = track['mtproto']
        message = await self.client.get_messages(self.peer, ids=m['messageId'])
        if (not matches(message, track, self.channel) or message.id != m['messageId']
                or str(message.document.id) != m['documentId']):
            raise RuntimeError('Registered Telegram document changed')
        self.documents[track['trackId']] = message.document

    async def fetch_track(self, track, offset):
        iterator = self.client.iter_download(self.documents[track['trackId']], offset=offset,
                                             request_size=CHUNK, chunk_size=CHUNK, limit=1)
        try:
            data = bytes(await iterator.__anext__())
        finally:
            await iterator.close()
        if len(data) != min(CHUNK, track['sizeBytes'] - offset):
            raise RuntimeError('Unexpected streaming block size')
        print(f'MTProto track {track["sequence"]}: offset={offset}, bytes={len(data)}', flush=True)
        return data

    async def read_track(self, track, offset):
        from telethon.errors import FileReferenceExpiredError
        async with self.lock:
            try:
                return await self.fetch_track(track, offset)
            except FileReferenceExpiredError:
                await self.refresh_track(track)
                return await self.fetch_track(track, offset)
