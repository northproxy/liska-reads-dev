"""Purpose: Serve the local audiobook prototype without a build step.
Phase: 1.4.2 — Hosting Evaluation.
Lifecycle: DEVELOPMENT.
Description: Run from the project with Python 3.11+; listen only on loopback
    and serve explicit application assets and synthetic MP3 byte ranges.
    Telegram mode preloads two registered test tracks and verifies their bytes.
    MTProto modes serve one chapter or a registered book in bounded blocks.
    Explicit external mode validates Telegram identity and session cookies.
Side Effects: Opens a loopback HTTP socket on port 5173 or 5174 until stopped. Telegram
    mode reads the private demo catalog and downloads test audio into memory.
    MTProto mode uses an in-memory bot session and an eight MiB block cache.
    No files are written, no channel changes are made, and no updates are consumed.
"""

import argparse
from collections import OrderedDict
from contextlib import nullcontext
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
import json
import os
from pathlib import Path
import re
import stat
import threading

if __package__:
    from .register_telegram import KEYS, LIMIT, Telegram
    from .probe_mtproto import CHUNK, StreamingSource
    from .book_stream import BookSource
    from .telegram_config import secret
    from .external_access import ExternalAccess, MAX_INIT_DATA
else:
    from register_telegram import KEYS, LIMIT, Telegram
    from probe_mtproto import CHUNK, StreamingSource
    from book_stream import BookSource
    from telegram_config import secret
    from external_access import ExternalAccess, MAX_INIT_DATA

ROOT = Path(__file__).resolve().parents[1]
HOST = '127.0.0.1'
PORT = 5173
EXTERNAL_PORT = 5174
STREAM_URL = '/mtproto/audio/chapter.mp3'
STREAM_ASSETS = {
    '/mtproto/': '/',
    '/mtproto/style.css': '/style.css',
    '/mtproto/src/main.js': '/src/main.js',
    '/mtproto/src/progress.js': '/src/progress.js',
    '/mtproto/src/telegram.js': '/src/telegram.js',
}

# Do not serve directories, arbitrary paths, private catalog files, or dist/.
ROUTES = {
    '/': ('app/index.html', 'text/html; charset=utf-8'),
    '/index.html': ('app/index.html', 'text/html; charset=utf-8'),
    '/style.css': ('app/style.css', 'text/css; charset=utf-8'),
    '/src/main.js': ('app/src/main.js', 'text/javascript; charset=utf-8'),
    '/src/progress.js': ('app/src/progress.js', 'text/javascript; charset=utf-8'),
    '/src/telegram.js': ('app/src/telegram.js', 'text/javascript; charset=utf-8'),
    '/audio/chapter-01.mp3': ('app/public/audio/chapter-01.mp3', 'audio/mpeg'),
    '/audio/chapter-02.mp3': ('app/public/audio/chapter-02.mp3', 'audio/mpeg'),
}


# Exact public test recordings in main: size and Git blob identity.
# The private catalog additionally supplies the SHA-256 verified at registration.
DEMO_AUDIO = {
    'chapter-01.mp3': (660067, '02c826dc0974617875ecab56c09b37d31fc64550'),
    'chapter-02.mp3': (631646, '9a2e4670708662dc06162991950d59111874ddde'),
}


def approved_file(root, relative):
    """Reject symlinks and Windows reparse points along the approved path."""
    path = root
    for part in Path(relative).parts:
        path = path / part
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise FileNotFoundError('Linked assets are not served')
    if not stat.S_ISREG(info.st_mode):
        raise FileNotFoundError('Not a regular file')
    return path


def load_telegram_audio(root, api):
    """Load only the two registered public samples; fail before serving any bytes."""
    path = approved_file(root, 'library/telegram-demo/catalog.json')
    catalog = json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(catalog, dict) or catalog.get('schemaVersion') != 1
            or catalog.get('bookId') != 'telegram-demo'
            or catalog.get('trackCount') != len(DEMO_AUDIO)
            or not isinstance(catalog.get('tracks'), list)
            or len(catalog['tracks']) != len(DEMO_AUDIO)):
        raise ValueError('Invalid Telegram demo catalog')
    tracks = {}
    for track in catalog['tracks']:
        if not isinstance(track, dict):
            raise ValueError('Invalid Telegram demo track')
        name = track.get('sourceFile')
        if not isinstance(name, str) or name not in DEMO_AUDIO or name in tracks:
            raise ValueError('Unexpected or duplicate demo recording')
        expected_size, _ = DEMO_AUDIO[name]
        size = track.get('sizeBytes')
        digest = track.get('sha256')
        if (type(size) is not int or size != expected_size or not 0 < size <= LIMIT
                or not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest)
                or track.get('trackId') != f'telegram-demo-{digest}'):
            raise ValueError('Invalid demo recording metadata')
        mapping = track.get('telegram')
        if (not isinstance(mapping, dict) or set(mapping) != set(KEYS)
                or type(mapping['chatId']) is not int or mapping['chatId'] >= 0
                or type(mapping['messageId']) is not int or mapping['messageId'] <= 0
                or any(not isinstance(mapping[key], str) or not mapping[key].strip()
                       for key in ('fileId', 'fileUniqueId'))):
            raise ValueError('Incomplete Telegram mapping')
        tracks[name] = track
    mappings = [track['telegram'] for track in tracks.values()]
    if (len({m['chatId'] for m in mappings}) != 1
            or any(len({m[key] for m in mappings}) != len(DEMO_AUDIO)
                   for key in ('messageId', 'fileId', 'fileUniqueId'))):
        raise ValueError('Inconsistent Telegram mappings')

    verified = {}
    for name, (expected_size, expected_blob) in DEMO_AUDIO.items():
        track = tracks[name]
        with BytesIO() as buffer:
            digest = api.digest(track['telegram']['fileId'], expected_size, sink=buffer)
            data = buffer.getvalue()
        if len(data) != expected_size or digest != track['sha256']:
            raise ValueError('Telegram audio does not match the catalog')
        # Git blob identity is an additional allowlist, not a replacement for SHA-256.
        blob = hashlib.sha1(f'blob {len(data)}\0'.encode() + data).hexdigest()
        if blob != expected_blob:
            raise ValueError('Telegram audio is not an approved public sample')
        verified[f'/audio/{name}'] = data
    return verified


def byte_range(value, size):
    """Return inclusive bounds for one byte range; reject invalid ranges."""
    match = re.fullmatch(r'bytes=([0-9]*)-([0-9]*)', value) if len(value) <= 128 else None
    if not match or size <= 0 or not any(match.groups()):
        raise ValueError('Invalid byte range')
    first, last = match.groups()
    if first:
        start = int(first)
        end = min(int(last), size - 1) if last else size - 1
    else:
        start, end = max(0, size - int(last)), size - 1
    if not 0 <= start <= end < size:
        raise ValueError('Unsatisfiable byte range')
    return start, end


class StaticHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Do not log request URLs or headers.
        pass

    def do_GET(self):
        self.serve_asset(head_only=False)

    def do_HEAD(self):
        self.serve_asset(head_only=True)

    def method_not_allowed(self):
        self.send_response(405)
        self.send_header('Allow', 'GET, HEAD')
        self.send_header('Content-Length', '0')
        self.end_headers()

    do_PUT = do_PATCH = do_DELETE = do_OPTIONS = method_not_allowed

    def external_empty(self, status, cookie=None):
        self.send_response(status)
        if status != 204:
            self.send_header('Content-Length', '0')
        self.send_header('Cache-Control', 'private, no-store')
        self.send_header('Referrer-Policy', 'no-referrer')
        if cookie is not None:
            self.send_header('Set-Cookie', cookie)
        self.end_headers()

    def external_request_allowed(self, require_origin=False):
        access = self.server.external_access
        origins = self.headers.get_all('Origin', [])
        sites = self.headers.get_all('Sec-Fetch-Site', [])
        return (self.headers.get_all('Host') == [access.host]
                and (origins == [access.origin] or (not require_origin and not origins))
                and sites in ([], ['none'], ['same-origin']))

    def do_POST(self):
        access = self.server.external_access
        if access is None or self.path != '/mtproto/auth':
            self.method_not_allowed()
            return
        if not self.external_request_allowed(require_origin=True):
            self.external_empty(403)
            return
        lengths = self.headers.get_all('Content-Length', [])
        if (len(lengths) != 1 or not re.fullmatch(r'[0-9]{1,10}', lengths[0])
                or self.headers.get_all('Transfer-Encoding')
                or self.headers.get_all('Content-Encoding')
                or len(self.headers.get_all('Content-Type', [])) != 1
                or self.headers.get_content_type() != 'text/plain'):
            self.external_empty(400)
            return
        length = int(lengths[0])
        if not 0 < length <= MAX_INIT_DATA:
            self.external_empty(413)
            return
        try:
            self.connection.settimeout(10)
            body = self.rfile.read(length)
            if len(body) != length:
                self.external_empty(400)
                return
            raw = body.decode('utf-8')
        except (OSError, UnicodeError):
            self.external_empty(400)
            return
        token = access.authorize(raw, self.headers.get_all('Cookie', []))
        if token is None:
            self.external_empty(403, access.clear_cookie())
        else:
            self.external_empty(204, access.set_cookie(token) if token else None)


    def stream_request_allowed(self):
        # Prevent browser cross-origin access and DNS rebinding in this local-only mode.
        expected = f'{HOST}:{self.server.server_port}'
        return (self.headers.get_all('Host') == [expected]
                and self.headers.get('Sec-Fetch-Site') in (None, 'none', 'same-origin')
                and self.headers.get('Origin') in (None, f'http://{expected}'))

    def serve_stream(self, head_only, source=None):
        source = self.server.stream_source if source is None else source
        size = source.size
        start, end, status = 0, size - 1, 200
        ranges = [] if head_only else self.headers.get_all('Range', [])
        if ranges:
            try:
                if len(ranges) != 1:
                    raise ValueError('Multiple Range headers')
                start, end = byte_range(ranges[0], size)
                status = 206
            except ValueError:
                self.send_response(416)
                self.send_header('Accept-Ranges', 'bytes')
                self.send_header('Content-Range', f'bytes */{size}')
                self.send_header('Content-Length', '0')
                self.send_header('Cache-Control', 'private, no-store' if self.server.external_access else 'no-store')
                self.end_headers()
                return
        try:
            if not head_only:
                self.connection.settimeout(20)
                offset = start // CHUNK * CHUNK
                try:
                    block = self.stream_block(source, offset)
                except Exception as exc:
                    print(f"MTProto first block failed: {type(exc).__name__}", flush=True)
                    self.send_error(502)
                    return
            self.send_response(status)
            self.send_header('Content-Type', 'audio/mpeg')
            self.send_header('Content-Length', str(end - start + 1))
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Cache-Control', 'private, no-store' if self.server.external_access else 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('X-Liska-Media-Source', 'mtproto')
            if status == 206:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.end_headers()
            if head_only:
                return
            position = start
            while position <= end:
                left = position - offset
                right = min(len(block), end - offset + 1)
                self.wfile.write(memoryview(block)[left:right])
                position = offset + right
                if position <= end:
                    offset += CHUNK
                    # Drop the previous block before requesting the next one.
                    del block
                    block = self.stream_block(source, offset)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        except Exception as exc:
            print(f"MTProto response interrupted: {type(exc).__name__}", flush=True)
            # After headers, an upstream failure or cancelled seek truncates the
            # response. Never substitute local audio or fabricate remaining bytes.
            self.close_connection = True

    def stream_block(self, source, offset):
        # Serialize only a block fetch, not the whole HTTP response.
        # A browser can open a new range while an old socket is still active.
        with self.server.stream_lock:
            cache = self.server.stream_cache
            key = (source.cache_id, offset) if hasattr(source, "cache_id") else offset
            if key in cache:
                cache.move_to_end(key)
                return cache[key]
            block = source.read_block(offset)
            if not isinstance(block, bytes) or len(block) != min(CHUNK, source.size - offset):
                raise RuntimeError('Invalid upstream block')
            cache[key] = block
            if len(cache) > 16:
                cache.popitem(last=False)
            return block

    def serve_private_bytes(self, data, mime, head_only):
        self.send_response(200)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'private, no-store' if self.server.external_access else 'no-store')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        if not head_only:
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def serve_asset(self, head_only):
        url = self.path.partition('?')[0]
        access = self.server.external_access
        if access is not None:
            if self.headers.get_all('Host') != [access.host]:
                self.external_empty(403)
                return
            # Only the Mini App shell is public. Guard all other MTProto routes
            # before looking up a book, track, size or byte range.
            if url not in STREAM_ASSETS:
                if not url.startswith('/mtproto/'):
                    self.external_empty(404)
                    return
                if (not self.external_request_allowed()
                        or not access.session_valid(self.headers.get_all('Cookie', []))):
                    self.external_empty(403)
                    return
        if url.startswith('/mtproto/'):
            if self.server.stream_source is None:
                self.send_error(404)
                return
            if access is None and not self.stream_request_allowed():
                self.send_error(403)
                return
            book = self.server.book_source
            if book is not None:
                if url in book.routes:
                    self.serve_stream(head_only, book.routes[url])
                    return
                if url == '/mtproto/catalog.json':
                    self.serve_private_bytes(json.dumps(book.config, ensure_ascii=False).encode('utf-8'),
                                             'application/json; charset=utf-8', head_only)
                    return
                if url == '/mtproto/cover' and book.cover:
                    self.serve_private_bytes(*book.cover, head_only)
                    return
            elif url == STREAM_URL:
                self.serve_stream(head_only)
                return
            url = STREAM_ASSETS.get(url, '')
        route = ROUTES.get(url)
        if route is None:
            self.send_error(404)
            return
        relative, content_type = route
        media_source = None
        if content_type == 'audio/mpeg' and self.server.telegram_audio is not None:
            data = self.server.telegram_audio.get(url)
            if data is None:
                self.send_error(503)
                return
            stream = BytesIO(data)
            media_source = 'telegram'
        else:
            try:
                stream = approved_file(self.server.project_root, relative).open('rb')
            except OSError:
                self.send_error(404)
                return
            if content_type == 'audio/mpeg':
                media_source = 'local'
        with stream:
            size = len(data) if media_source == 'telegram' else os.fstat(stream.fileno()).st_size
            start, end, status = 0, size - 1, 200
            # Range applies only to GET. HEAD returns full resource headers.
            ranges = [] if head_only else self.headers.get_all('Range', [])
            if ranges:
                try:
                    if len(ranges) != 1:
                        raise ValueError('Multiple Range headers')
                    start, end = byte_range(ranges[0], size)
                    status = 206
                except ValueError:
                    self.send_response(416)
                    self.send_header('Accept-Ranges', 'bytes')
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.send_header('Content-Length', '0')
                    self.send_header('Cache-Control', 'private, no-store' if self.server.external_access else 'no-store')
                    self.end_headers()
                    return
            length = end - start + 1
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(length))
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Cache-Control', 'private, no-store' if self.server.external_access else 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            if media_source is not None:
                self.send_header('X-Liska-Media-Source', media_source)
                self.send_header('Cross-Origin-Resource-Policy', 'same-origin')
            if status == 206:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            try:
                self.end_headers()
                if head_only:
                    return
                stream.seek(start)
                remaining = length
                while remaining:
                    chunk = stream.read(min(remaining, 64 * 1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError):
                # Seeking or closing a browser tab can cancel a media request.
                return


def create_server(project_root=ROOT, port=PORT, *, telegram_api=None, stream_source=None,
                  book_source=None, external_access=None):
    if external_access is not None and (not isinstance(external_access, ExternalAccess)
                                        or book_source is None):
        raise ValueError('External access is supported only for a registered book')
    if sum(x is not None for x in (telegram_api, stream_source, book_source)) > 1:
        raise ValueError('Select one Telegram transport')
    root = Path(project_root).resolve(strict=True)
    audio = None if telegram_api is None else load_telegram_audio(root, telegram_api)
    server = ThreadingHTTPServer((HOST, port), StaticHandler)
    server.project_root = root
    server.telegram_audio = audio
    server.stream_source = stream_source if book_source is None else book_source
    server.book_source = book_source
    server.external_access = external_access
    server.stream_lock = threading.Lock()
    server.stream_cache = OrderedDict()
    return server


def main():
    parser = argparse.ArgumentParser(description='Serve the local audiobook prototype.')
    parser.add_argument('--mode', choices=('local', 'telegram', 'mtproto', 'mtproto-book'), default='local')
    parser.add_argument('--external', action='store_true', help='Enable protected Quick Tunnel mode on port 5174')
    parser.add_argument('--external-host', help='Exact Quick Tunnel hostname, without https:// or a path')
    args = parser.parse_args()
    if args.external != bool(args.external_host) or (args.external and args.mode != 'mtproto-book'):
        parser.error('--external and --external-host must be used together with --mode mtproto-book')
    try:
        access = ExternalAccess.from_config(ROOT, args.external_host) if args.external else None
        api = None
        if args.mode == 'telegram':
            api = Telegram(secret('Bot token: '))
            print('Downloading registered Telegram test tracks...', flush=True)
        source_context = (StreamingSource.from_catalog(ROOT) if args.mode == 'mtproto'
                          else BookSource.from_catalog(ROOT) if args.mode == 'mtproto-book' else nullcontext())
        with source_context as source, create_server(telegram_api=api, stream_source=source if args.mode == 'mtproto' else None,
                                                    book_source=source if args.mode == 'mtproto-book' else None,
                                                    external_access=access, port=EXTERNAL_PORT if access else PORT) as server:
            if args.mode == 'telegram':
                print('Telegram playback: 2/2 tracks verified (SHA-256).', flush=True)
            suffix = 'mtproto/' if args.mode.startswith('mtproto') else ''
            if args.mode == 'mtproto':
                print('MTProto message and size verified; no full download at startup.', flush=True)
            if args.mode == 'mtproto-book':
                print(f'MTProto book: {len(source.tracks)} registered tracks; no full download at startup.', flush=True)
            if access:
                print(f'Protected Quick Tunnel mode: https://{access.host}/mtproto/ (loopback {HOST}:{EXTERNAL_PORT})', flush=True)
            else:
                print(f'{args.mode.capitalize()} prototype: http://{HOST}:{PORT}/{suffix}', flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print('\nServer stopped.')
    except KeyboardInterrupt:
        print('\nStartup cancelled.')
        return 130
    except Exception as exc:
        if args.external:
            print(f'Protected startup failed: {type(exc).__name__}. Check .env, two user IDs, tunnel hostname, catalog, connectivity and port 5174.')
        elif args.mode.startswith('mtproto'):
            print(f'MTProto startup failed: {type(exc).__name__}. Check credentials, catalog, message and connectivity.')
        elif args.mode == 'telegram':
            print('Telegram playback could not start. Check the registered demo catalog, '
                  'bot token, connectivity and local port 5173.')
        else:
            print('Could not start the local server. Check whether port 5173 is in use.')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
