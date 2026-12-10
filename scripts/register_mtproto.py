"""Purpose: Register verified Telegram documents for a prepared private book.
Phase: 1.3.2 — Full Book Integration.
Lifecycle: MAINTENANCE.
Description: Owner runs locally after uploading original audio. Scan an explicit
    message ID interval, match metadata, optionally verify SHA-256, and resume registered tracks.
Side Effects: Atomically updates the selected private catalog after each registered
    track; uses a temporary catalog file and an in-memory Telegram session.
    No audio or session files are saved; no Telegram messages are changed.
"""
import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile

if __package__:
    from .probe_mtproto import CHUNK, ROOT, parse_link, secret
else:
    from probe_mtproto import CHUNK, ROOT, parse_link, secret


def private_catalog(path, root=ROOT):
    root = root.resolve(strict=True)
    path = Path(os.path.abspath(path))
    if path.name != 'catalog.json' or not path.is_relative_to(root / 'library'):
        raise ValueError('Expected private library catalog')
    current = root
    for part in path.relative_to(root).parts:
        current = current / part
        info = current.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError('Linked catalog path')
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('Expected regular catalog file')
    return path


def validate_catalog(data):
    book = data['bookId']
    tracks = data['tracks']
    if (data['schemaVersion'] != 1 or not re.fullmatch(r'[a-z0-9]+(?:[-_][a-z0-9]+)*', book)
            or not isinstance(tracks, list) or not tracks or data['trackCount'] != len(tracks)):
        raise ValueError('Invalid catalog')
    seen = set()
    for i, t in enumerate(tracks, 1):
        digest = t['sha256']
        if (not re.fullmatch(r'[0-9a-f]{64}', digest) or digest in seen
                or t['trackId'] != f'{book}-{digest}' or t['sequence'] != i
                or type(t['sizeBytes']) is not int or not 0 < t['sizeBytes'] <= 100 * 1024 * 1024
                or not isinstance(t['sourceFile'], str) or not t['sourceFile'].casefold().endswith('.mp3')):
            raise ValueError('Invalid track metadata')
        seen.add(digest)
    return tracks


def atomic_save(path, data, previous):
    payload = (json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n').encode('utf-8')
    fd, name = tempfile.mkstemp(prefix='.mtproto-', suffix='.tmp', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        if path.read_bytes() != previous:
            raise RuntimeError('Catalog changed during registration')
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)
    return payload


def matches(message, track, channel):
    return (message is not None and message.chat_id == channel and message.document is not None
            and message.document.size == track['sizeBytes']
            and message.file is not None and message.file.name == Path(track['sourceFile']).name)


def mapping(message, track, channel, verified=True):
    return dict(chatId=channel, messageId=message.id, documentId=str(message.document.id),
                sha256=track['sha256'] if verified else None)


async def verify(client, document, track):
    digest = hashlib.sha256()
    count = 0
    iterator = client.iter_download(document, request_size=CHUNK, chunk_size=CHUNK)
    try:
        async for block in iterator:
            count += len(block)
            if count > track['sizeBytes']:
                raise RuntimeError('Unexpected download size')
            digest.update(block)
    finally:
        await iterator.close()
    return count == track['sizeBytes'] and digest.hexdigest() == track['sha256']


async def register(client, peer, channel, path, first, last, verify_sha256=True):
    previous = path.read_bytes()
    data = json.loads(previous)
    tracks = validate_catalog(data)
    if not 1 <= first <= last <= 2147483647 or last - first >= 500:
        raise ValueError('Expected at most 500 positive message IDs')
    messages = []
    for start in range(first, last + 1, 50):
        ids = list(range(start, min(start + 50, last + 1)))
        batch = await client.get_messages(peer, ids=ids)
        messages.extend(m for m in batch if m is not None and m.id in ids and m.chat_id == channel)
    used = set()
    # Validate all existing checkpoints before making changes.
    for track in tracks:
        old = track.get('mtproto')
        if old is None:
            continue
        candidates = [m for m in messages if matches(m, track, channel) and mapping(m, track, channel, old.get('sha256') is not None) == old]
        if len(candidates) != 1 or old['messageId'] in used:
            raise ValueError('Existing registration no longer matches; check interval or catalog')
        used.add(old['messageId'])
    for track in tracks:
        old = track.get('mtproto')
        if old is not None and (not verify_sha256 or old['sha256'] is not None):
            print(f'Track {track["sequence"]}: previously registered; identity confirmed', flush=True)
            continue
        candidates = [m for m in messages if matches(m, track, channel)
                      and (m.id == old['messageId'] if old else m.id not in used)]
        if not verify_sha256 and len(candidates) != 1:
            print(f'Track {track["sequence"]}: ambiguous or missing metadata match', flush=True)
            continue
        for candidate in sorted(candidates, key=lambda m: m.id):
            # Refresh metadata immediately before reading, not the old scan reference.
            message = await client.get_messages(peer, ids=candidate.id)
            if not matches(message, track, channel) or message.document.id != candidate.document.id:
                continue
            if verify_sha256 and not await verify(client, message.document, track):
                continue
            track['mtproto'] = mapping(message, track, channel, verify_sha256)
            previous = atomic_save(path, data, previous)
            used.add(message.id)
            print(f'Track {track["sequence"]}: ' + ('SHA-256 PASS' if verify_sha256 else 'metadata PASS'), flush=True)
            break
        else:
            print(f'Track {track["sequence"]}: no verified match', flush=True)
    count = sum(t.get('mtproto') is not None and (not verify_sha256 or t['mtproto']['sha256'] is not None) for t in tracks)
    print(f'Registration: {count}/{len(tracks)} ' + ('verified' if verify_sha256 else 'registered'), flush=True)
    return count == len(tracks)


async def run(args):
    from telethon import TelegramClient
    from telethon.sessions import MemorySession
    path = private_catalog(args.catalog)
    validate_catalog(json.loads(path.read_bytes()))
    demo = json.loads(private_catalog(ROOT / 'library/telegram-demo/catalog.json').read_bytes())
    channel, _ = parse_link(secret('Private message link: '))
    if {t['telegram']['chatId'] for t in demo['tracks']} != {channel}:
        raise ValueError('Channel differs from registered demo channel')
    api_id = int(secret('API ID: '))
    api_hash = secret('API hash: ')
    token = secret('Bot token: ')
    if api_id <= 0 or not re.fullmatch(r'[0-9a-fA-F]{32}', api_hash) or not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token):
        raise ValueError('Invalid credential format')
    client = TelegramClient(MemorySession(), api_id, api_hash, receive_updates=False,
                            timeout=15, request_retries=1, connection_retries=1, flood_sleep_threshold=0)
    try:
        await client.connect()
        me = await client.sign_in(bot_token=token)
        if not me.bot or me.id != int(token.split(':')[0]):
            raise RuntimeError('Unexpected bot identity')
        peer = await client.get_input_entity(channel)
        return await register(client, peer, channel, path, args.first_id, args.last_id, args.verify_sha256)
    finally:
        await client.disconnect()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', required=True, type=Path)
    parser.add_argument('--first-id', required=True, type=int)
    parser.add_argument('--last-id', required=True, type=int)
    parser.add_argument('--verify-sha256', action='store_true', help='Download and verify full audio content')
    args = parser.parse_args()
    try:
        return 0 if asyncio.run(run(args)) else 1
    except KeyboardInterrupt:
        print('Stopped; verified checkpoints retained.')
        return 130
    except Exception as exc:
        print(f'Registration failed: {type(exc).__name__}. Check input, interval and connectivity.')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
