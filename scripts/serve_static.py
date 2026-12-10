"""Purpose: Serve the local audiobook prototype without a build step.
Phase: 1.3 — Node.js removal, local prototype and regression testing.
Lifecycle: DEVELOPMENT.
Description: Run from the project with Python 3.11+; listen only on loopback
    and serve explicit application assets and synthetic MP3 byte ranges.
Side Effects: Opens a local HTTP socket on port 5173 until stopped. Reads
    approved files only; does not write files or contact Telegram.
"""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
from pathlib import Path
import re
import stat

ROOT = Path(__file__).resolve().parents[1]
HOST = '127.0.0.1'
PORT = 5173

# Do not serve directories, arbitrary paths, private catalog files, or dist/.
ROUTES = {
    '/': ('app/index.html', 'text/html; charset=utf-8'),
    '/index.html': ('app/index.html', 'text/html; charset=utf-8'),
    '/style.css': ('app/style.css', 'text/css; charset=utf-8'),
    '/src/main.js': ('app/src/main.js', 'text/javascript; charset=utf-8'),
    '/src/progress.js': ('app/src/progress.js', 'text/javascript; charset=utf-8'),
    '/audio/chapter-01.mp3': ('app/public/audio/chapter-01.mp3', 'audio/mpeg'),
    '/audio/chapter-02.mp3': ('app/public/audio/chapter-02.mp3', 'audio/mpeg'),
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

    do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = method_not_allowed

    def serve_asset(self, head_only):
        route = ROUTES.get(self.path.partition('?')[0])
        if route is None:
            self.send_error(404)
            return
        relative, content_type = route
        try:
            stream = approved_file(self.server.project_root, relative).open('rb')
        except OSError:
            self.send_error(404)
            return
        with stream:
            size = os.fstat(stream.fileno()).st_size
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
                    self.send_header('Cache-Control', 'no-store')
                    self.end_headers()
                    return
            length = end - start + 1
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(length))
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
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


def create_server(project_root=ROOT, port=PORT):
    root = Path(project_root).resolve(strict=True)
    server = ThreadingHTTPServer((HOST, port), StaticHandler)
    server.project_root = root
    return server


def main():
    try:
        with create_server() as server:
            print(f'Local prototype: http://{HOST}:{PORT}/', flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print('\nServer stopped.')
    except OSError:
        print('Could not start the local server. Check whether port 5173 is in use.')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
