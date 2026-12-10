"""Purpose: Register uploaded audiobook tracks in a private catalog.
Phase: 1.3.1 — Telegram Connection; shared download helper for Phase 1.3.2.
Lifecycle: MAINTENANCE.
Description: Run before uploading tracks; verify downloaded bytes using SHA-256.
    The download helper can also copy verified-size bytes to a caller-owned sink.
Side Effects: Registration CLI consumes bot updates and atomically updates the
    selected private catalog; the shared helper may write to a caller-owned sink.
    The CLI creates no audio copies or uploads and makes no channel changes.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tempfile
from urllib.request import build_opener, HTTPRedirectHandler, Request
from urllib.parse import quote

if __package__:
    from .telegram_config import secret
else:
    from telegram_config import secret

ROOT = Path(__file__).resolve().parents[1]
LIMIT = 20 * 1024 * 1024
KEYS = ('chatId', 'messageId', 'fileId', 'fileUniqueId')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Telegram:
    def __init__(self, token):
        if not re.fullmatch(r'[0-9]+:[A-Za-z0-9_-]+', token):
            raise ValueError('Invalid bot token format')
        self.token = token
        self.opener = build_opener(NoRedirect())

    def call(self, method, **params):
        try:
            request = Request(f'https://api.telegram.org/bot{self.token}/{method}',
                              data=json.dumps(params).encode(),
                              headers={'Content-Type': 'application/json'})
            with self.opener.open(request, timeout=60) as response:
                result = json.load(response)
            if not result.get('ok'):
                raise ValueError('API error')
            return result['result']
        except Exception:
            raise RuntimeError(f'Telegram {method} failed; check connectivity, token or bot settings.') from None

    def digest(self, file_id, expected_size, *, sink=None):
        """Hash downloaded bytes; optionally copy them to a private sink."""
        if not 0 < expected_size <= LIMIT:
            raise ValueError('File exceeds the Cloud API test limit')
        info = self.call('getFile', file_id=file_id)
        path = info.get('file_path') if isinstance(info, dict) else None
        if not isinstance(path, str) or not re.fullmatch(r'[A-Za-z0-9_./-]+', path) or '..' in path.split('/') or path.startswith('/'):
            raise RuntimeError('Invalid Telegram file path')
        try:
            sha = hashlib.sha256()
            size = 0
            with self.opener.open(f'https://api.telegram.org/file/bot{self.token}/{quote(path)}', timeout=60) as response:
                while chunk := response.read(65536):
                    size += len(chunk)
                    if size > expected_size:
                        raise ValueError('Unexpected size')
                    sha.update(chunk)
                    if sink is not None:
                        sink.write(chunk)
            if size != expected_size:
                raise ValueError('Unexpected size')
            return sha.hexdigest()
        except Exception:
            raise RuntimeError('File download or size verification failed.') from None


def atomic_save(path, catalog):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent,
                                         delete=False) as stream:
            tmp = Path(stream.name)
            json.dump(catalog, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write('\n')
        tmp.replace(path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def register(post, catalog, channel_id, digest):
    if post.get('chat', {}).get('id') != channel_id or post['chat'].get('type') != 'channel':
        return False
    media = post.get('audio') or post.get('document') or {}
    candidates = [t for t in catalog['tracks'] if t['sizeBytes'] == media.get('file_size')]
    if not candidates or not media.get('file_id') or not media.get('file_unique_id'):
        return False
    sha = digest(media['file_id'], media['file_size'])
    for track in candidates:
        if track['sha256'] != sha:
            continue
        if any(track['telegram'].values()):
            return False
        track['telegram'] = dict(chatId=channel_id, messageId=post['message_id'],
                                 fileId=media['file_id'], fileUniqueId=media['file_unique_id'])
        return True
    return False


def main():
    parser = argparse.ArgumentParser(description='Register small Telegram audio files in a private catalog.')
    parser.add_argument('--catalog', required=True, type=Path)
    args = parser.parse_args()
    path = args.catalog.resolve(strict=True)
    library = ROOT / 'library'
    if library.resolve() != library or not path.is_relative_to(library) or path.name != 'catalog.json':
        raise ValueError('Catalog must be inside library/')
    catalog = json.loads(path.read_text(encoding='utf-8'))
    tracks = catalog['tracks']
    if catalog['schemaVersion'] != 1 or not tracks or len({t['sha256'] for t in tracks}) != len(tracks):
        raise ValueError('Invalid catalog')
    for t in tracks:
        if not 0 < t['sizeBytes'] <= LIMIT or set(t['telegram']) != set(KEYS):
            raise ValueError('Unsupported catalog or file size; use small test files')
        if any(t['telegram'].values()) and not all(t['telegram'].values()):
            raise ValueError('Incomplete Telegram mapping')
    if all(all(t['telegram'].values()) for t in tracks):
        print('All tracks already registered. No changes made.')
        return
    api = Telegram(secret('Bot token: '))
    bot = api.call('getMe')
    print(f'Connected to @{bot["username"]}')
    if api.call('getWebhookInfo').get('url'):
        raise ValueError('Bot has an active webhook; use a dedicated bot without a webhook')
    channel_id = None
    known = {t['telegram']['chatId'] for t in tracks if t['telegram']['chatId'] is not None}
    if len(known) > 1:
        raise ValueError('Catalog contains multiple channels')
    if known:
        channel_id = known.pop()
    print('Ready. Upload test MP3 files to your private channel now. Ctrl+C stops registration.', flush=True)
    offset = None
    while True:
        params = dict(timeout=25, allowed_updates=['channel_post'])
        if offset is not None:
            params['offset'] = offset
        for update in api.call('getUpdates', **params):
            post = update.get('channel_post', {})
            chat = post.get('chat', {})
            if channel_id is None and chat.get('type') == 'channel' and (post.get('audio') or post.get('document')):
                print('Channel:', chat.get('title', '(unknown)'))
                if input('Use this channel? [y/N] ').strip().lower() == 'y':
                    channel_id = chat['id']
            if channel_id is not None and register(post, catalog, channel_id, api.digest):
                atomic_save(path, catalog)
                count = sum(all(t['telegram'].values()) for t in tracks)
                print(f'Verified and saved: {count}/{len(tracks)}', flush=True)
                if count == len(tracks):
                    print('Registration complete.')
                    return
            offset = update['update_id'] + 1


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('\nStopped. Saved mappings are retained.')
        sys.exit(130)
    except (ValueError, RuntimeError, OSError, KeyError, TypeError):
        print('Registration failed. Check catalog, file sizes, bot configuration and connection.', file=sys.stderr)
        sys.exit(1)
