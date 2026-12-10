"""Purpose: Verify large Telegram audio downloads using MTProto.
Phase: 1.3.2 — Large MP3 and streaming.
Lifecycle: DEVELOPMENT.
Description: Owner runs locally to compare one channel message with a private catalog.
    The streaming source is also used by serve_static.py to read aligned blocks.
Side Effects: Authenticates a bot and reads Telegram media; uses an in-memory
    session and bounded buffers. Does not write audio, catalogs or session files,
    publish messages, or consume Bot API updates. Telegram may retain authorization.
"""
import argparse
import asyncio
import getpass
import hashlib
import json
from pathlib import Path
import re
import time
import threading
import warnings

ROOT = Path(__file__).resolve().parents[1]
CHUNK = 512 * 1024


def secret(prompt):
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        return getpass.getpass(prompt).strip()


def load_catalog(path):
    path = path.resolve(strict=True)
    if not path.is_relative_to(ROOT / 'library') or path.name != 'catalog.json':
        raise ValueError('Select a private library catalog')
    data = json.loads(path.read_text(encoding='utf-8'))
    if data['schemaVersion'] != 1:
        raise ValueError('Unsupported catalog version')
    return data


def parse_link(link):
    match = re.fullmatch(r'https://t\.me/c/([1-9][0-9]*)/([1-9][0-9]*)/?(?:\?single)?', link.strip())
    if not match:
        raise ValueError('Expected a private channel message link')
    return int('-100' + match[1]), int(match[2])


class StreamingSource:
    """One bot session on a dedicated event loop; no persistent media cache."""

    def __init__(self, track, channel, message_id, api_id, api_hash, token):
        self.size = track['sizeBytes']
        self.name = Path(track['sourceFile']).name
        self.channel = channel
        self.message_id = message_id
        self.credentials = (api_id, api_hash, token)
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.client = None
        self.closed = False

    @classmethod
    def from_catalog(cls, root):
        # The first streaming experiment intentionally uses one known chapter.
        catalog = load_catalog(root / 'library/sapiens/catalog.json')
        demo = load_catalog(root / 'library/telegram-demo/catalog.json')
        tracks = [t for t in catalog['tracks'] if t['sourceFile'] == '04_15.mp3']
        if catalog['bookId'] != 'sapiens' or len(tracks) != 1:
            raise ValueError('Expected the prepared streaming test chapter')
        track = tracks[0]
        if (type(track['sizeBytes']) is not int or not 0 < track['sizeBytes'] <= 100 * 1024 * 1024
                or not re.fullmatch(r'[0-9a-f]{64}', track['sha256'])):
            raise ValueError('Invalid streaming track metadata')
        channel, message_id = parse_link(secret('Private message link: '))
        if {t['telegram']['chatId'] for t in demo['tracks']} != {channel}:
            raise ValueError('Channel differs from registered demo channel')
        api_id = int(secret('API ID: '))
        api_hash = secret('API hash: ')
        token = secret('Bot token: ')
        if (api_id <= 0 or not re.fullmatch(r'[0-9a-fA-F]{32}', api_hash)
                or not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token)):
            raise ValueError('Invalid credential format')
        return cls(track, channel, message_id, api_id, api_hash, token)

    def _run(self):
        asyncio.set_event_loop(self.loop)
        try:
            self.loop.run_forever()
        finally:
            pending = asyncio.all_tasks(self.loop)
            for task in pending:
                task.cancel()
            if pending:
                self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            self.loop.close()

    def _call(self, coroutine, timeout):
        future = asyncio.run_coroutine_threadsafe(coroutine, self.loop)
        try:
            return future.result(timeout=timeout)
        except BaseException:
            future.cancel()
            raise

    async def _open(self):
        from telethon import TelegramClient
        from telethon.sessions import MemorySession
        api_id, api_hash, token = self.credentials
        self.credentials = None
        self.client = TelegramClient(MemorySession(), api_id, api_hash, receive_updates=False,
                                     timeout=15, request_retries=1, connection_retries=1,
                                     flood_sleep_threshold=0)
        await self.client.connect()
        me = await self.client.sign_in(bot_token=token)
        if not me.bot or me.id != int(token.split(':')[0]):
            raise RuntimeError('Unexpected identity')
        self.peer = await self.client.get_input_entity(self.channel)
        self.document_id = None
        await self._refresh()
        self.lock = asyncio.Lock()

    async def _refresh(self):
        message = await self.client.get_messages(self.peer, ids=self.message_id)
        if (not message or message.chat_id != self.channel or not message.document
                or message.document.size != self.size):
            raise RuntimeError('Unexpected message or size')
        name = message.file.name if message.file else None
        if name and name != self.name:
            raise RuntimeError('Unexpected file name')
        if self.document_id is not None and message.document.id != self.document_id:
            raise RuntimeError('Telegram document changed during playback')
        self.document_id = message.document.id
        self.document = message.document

    async def _fetch(self, offset):
        iterator = self.client.iter_download(self.document, offset=offset,
                                             request_size=CHUNK, chunk_size=CHUNK, limit=1)
        try:
            data = bytes(await iterator.__anext__())
        finally:
            await iterator.close()
        if len(data) != min(CHUNK, self.size - offset):
            raise RuntimeError('Unexpected streaming block size')
        print(f'MTProto block: offset={offset}, bytes={len(data)}', flush=True)
        return data

    async def _read(self, offset):
        from telethon.errors import FileReferenceExpiredError
        async with self.lock:
            try:
                return await self._fetch(offset)
            except FileReferenceExpiredError:
                await self._refresh()
                return await self._fetch(offset)

    def read_block(self, offset):
        if self.closed or not 0 <= offset < self.size or offset % CHUNK:
            raise ValueError('Invalid streaming offset or closed source')
        return self._call(self._read(offset), 45)

    def __enter__(self):
        self.thread.start()
        try:
            self._call(self._open(), 90)
        except BaseException:
            self.close()
            raise
        return self

    async def _disconnect(self):
        if self.client is not None:
            await self.client.disconnect()

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            self._call(self._disconnect(), 10)
        except Exception:
            pass
        finally:
            self.loop.call_soon_threadsafe(self.loop.stop)
            self.thread.join(timeout=15)

    def __exit__(self, *exc):
        self.close()


async def probe(args):
    from telethon import TelegramClient
    from telethon.sessions import MemorySession
    catalog = load_catalog(args.catalog)
    demo = load_catalog(ROOT / 'library/telegram-demo/catalog.json')
    channel, message_id = parse_link(secret('Private message link: '))
    if {t['telegram']['chatId'] for t in demo['tracks']} != {channel}:
        raise ValueError('Channel differs from registered demo channel')
    tracks = [t for t in catalog['tracks'] if t['sourceFile'] == args.track]
    if len(tracks) != 1:
        raise ValueError('Track must match exactly one catalog sourceFile')
    track = tracks[0]
    size = track['sizeBytes']
    if type(size) is not int or not 0 < size <= 100 * 1024 * 1024:
        raise ValueError('Probe supports files up to 100 MiB')
    if not re.fullmatch(r'[0-9a-f]{64}', track['sha256']):
        raise ValueError('Invalid catalog digest')
    api_id = int(secret('API ID: '))
    api_hash = secret('API hash: ')
    token = secret('Bot token: ')
    if api_id <= 0 or not re.fullmatch(r'[0-9a-fA-F]{32}', api_hash) or not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token):
        raise ValueError('Invalid credential format')
    client = TelegramClient(MemorySession(), api_id, api_hash, receive_updates=False,
                            timeout=15, request_retries=1, connection_retries=1,
                            flood_sleep_threshold=0)
    stage = 'bot authorization'
    try:
        await client.connect()
        me = await client.sign_in(bot_token=token)
        if not me.bot or me.id != int(token.split(':')[0]):
            raise RuntimeError('Unexpected identity')
        print('Bot authorization: PASS', flush=True)
        stage = 'private channel resolution'
        peer = await client.get_input_entity(channel)
        stage = 'message retrieval'
        message = await client.get_messages(peer, ids=message_id)
        if not message or message.chat_id != channel or not message.document:
            raise RuntimeError('Unexpected message')
        if message.document.size != size:
            raise RuntimeError('Size mismatch')
        print('Message and size: PASS', flush=True)
        stage = 'full download and SHA-256'
        offset = (size // 2 // CHUNK) * CHUNK
        sample_size = min(CHUNK, size - offset)
        sample = bytearray()
        digest = hashlib.sha256()
        count = 0
        start = time.monotonic()
        async for chunk in client.iter_download(message.document, request_size=CHUNK):
            end = count + len(chunk)
            if end > size:
                raise RuntimeError('Unexpected download size')
            digest.update(chunk)
            left, right = max(count, offset), min(end, offset + sample_size)
            if left < right:
                sample.extend(chunk[left-count:right-count])
            count = end
        elapsed = max(time.monotonic() - start, 0.001)
        if count != size or digest.hexdigest() != track['sha256']:
            raise RuntimeError('Integrity mismatch')
        print(f'Full download: {count} bytes; SHA-256: PASS', flush=True)
        print(f'Time: {elapsed:.2f} s; throughput: {count / elapsed / 1048576:.2f} MiB/s', flush=True)
        stage = 'independent offset download'
        received = bytearray()
        async for chunk in client.iter_download(message.document, offset=offset,
                                                request_size=CHUNK, limit=1):
            received.extend(chunk)
        if received != sample or len(received) != sample_size:
            raise RuntimeError('Offset mismatch')
        print(f'Offset download: PASS ({len(received)} bytes at offset {offset})')
        return 0
    except Exception as exc:
        print(f'FAIL at {stage}: {type(exc).__name__}')
        return 1
    finally:
        await client.disconnect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', required=True, type=Path)
    parser.add_argument('--track', required=True, help='Exact sourceFile from catalog')
    args = parser.parse_args()
    try:
        return asyncio.run(asyncio.wait_for(probe(args), timeout=600))
    except KeyboardInterrupt:
        print('Stopped.')
        return 130
    except Exception as exc:
        print(f'Probe failed: {type(exc).__name__}. Check input, dependency and catalog.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
