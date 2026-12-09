"""Prepare private audiobook metadata without modifying source audio."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import stat

from mutagen.mp3 import MP3
from mutagen import MutagenError

ROOT = Path(__file__).resolve().parents[1]


def natural_key(name):
    return tuple((1, int(part)) if part.isdecimal() else (0, part.casefold())
                 for part in re.split(r'(\d+)', name)) + ((0, name),)


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def tag_text(tags, key):
    frame = tags.get(key) if tags else None
    return ' / '.join(str(x).strip() for x in frame.text).strip() or None if frame else None


def number(value):
    if value and re.fullmatch(r'[0-9]+(?:/[0-9]+)?', value):
        n = int(value.split('/')[0])
        return n if n > 0 else None
    return None


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def is_link(path):
    info = path.lstat()
    return path.is_symlink() or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def scan(source):
    paths = []
    def fail(error):
        raise error
    for folder, dirs, names in os.walk(source, followlinks=False, onerror=fail):
        dirs[:] = [d for d in dirs if not is_link(Path(folder) / d)]
        for name in names:
            path = Path(folder) / name
            if path.suffix.casefold() == '.mp3':
                if is_link(path) or not path.is_file() or not path.resolve().is_relative_to(source):
                    raise ValueError(f'Unsafe source file: {path.name}')
                relative = path.relative_to(source).as_posix()
                if '\n' in relative or '\r' in relative or '\\' in relative:
                    raise ValueError('Unsupported filename characters')
                paths.append(path)
    return sorted(paths, key=lambda p: natural_key(p.relative_to(source).as_posix()))


def read_track(path, source, book_id):
    before = path.stat()
    audio = MP3(path)
    duration = audio.info.length
    if not math.isfinite(duration) or duration <= 0:
        raise ValueError('Invalid duration')
    tags = {name: tag_text(audio.tags, key) for name, key in {
        'title': 'TIT2', 'album': 'TALB', 'artist': 'TPE1', 'albumArtist': 'TPE2',
        'track': 'TRCK', 'disc': 'TPOS', 'composer': 'TCOM', 'genre': 'TCON', 'date': 'TDRC'}.items()}
    digest = sha256(path)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError('Source changed during import')
    pictures = []
    for frame in audio.tags.getall('APIC') if audio.tags else []:
        data = frame.data
        ext = 'jpg' if data.startswith(b'\xff\xd8\xff') else 'png' if data.startswith(b'\x89PNG\r\n\x1a\n') else None
        if ext:
            pictures.append((0 if frame.type == 3 else 1, ext, data))
    track = dict(trackId=f'{book_id}-{digest}', title=tags['title'] or path.stem,
                 sourceFile=path.relative_to(source).as_posix(), durationSeconds=round(duration, 3),
                 sizeBytes=before.st_size, sha256=digest, id3=tags,
                 telegram=dict(chatId=None, messageId=None, fileId=None, fileUniqueId=None))
    return track, min(pictures, key=lambda p: p[0], default=None)


def prepare(source, output, book_id, expected=None, title=None, author=None, narrator=None, order='auto', root=ROOT):
    source = Path(source).resolve(strict=True)
    output = Path(output).resolve()
    library = Path(root).resolve() / 'library'
    if not source.is_dir():
        raise ValueError('Source must be a directory')
    if not re.fullmatch(r'[a-z0-9]+(?:[-_][a-z0-9]+)*', book_id):
        raise ValueError('Invalid book ID')
    if (library.exists() or library.is_symlink()) and is_link(library):
        raise ValueError('Library directory must not be a link')
    if not output.is_relative_to(library) or output == library:
        raise ValueError('Output must be inside repository library/ (not a symlink outside it)')
    if source.is_relative_to(output) or output.is_relative_to(source):
        raise ValueError('Source and output must not overlap')
    if expected is not None and expected < 1:
        raise ValueError('Expected track count must be positive')
    output.mkdir(parents=True, exist_ok=False)
    report = dict(status='failed', foundTracks=0, readTracks=0, warnings=[], errors=[])
    tracks = []
    cover = None
    try:
        paths = scan(source)
        report['foundTracks'] = len(paths)
        if not paths:
            report['errors'].append('No MP3 files found')
        if expected is not None and len(paths) != expected:
            report['errors'].append(f'Expected {expected} tracks, found {len(paths)}')
        seen = set()
        for path in paths:
            try:
                track, picture = read_track(path, source, book_id)
                report['readTracks'] += 1
                if track['sha256'] in seen:
                    report['errors'].append(f'Duplicate content: {track["sourceFile"]}')
                seen.add(track['sha256'])
                if not all(track['id3'][k] for k in ('title', 'album', 'artist', 'track')):
                    report['warnings'].append(f'Missing ID3 fields: {track["sourceFile"]}')
                tracks.append((track, picture))
            except (OSError, MutagenError, ValueError) as exc:
                report['errors'].append(f'{path.relative_to(source)}: {exc}')
        if report['errors']:
            return report
        keys = [(number(t['id3']['disc']) or 1, number(t['id3']['track'])) for t, _ in tracks]
        valid_discs = all(t['id3']['disc'] is None or number(t['id3']['disc']) for t, _ in tracks)
        if order == 'auto' and valid_discs and all(k[1] for k in keys) and len(set(keys)) == len(keys):
            tracks = [pair for _, pair in sorted(zip(keys, tracks), key=lambda x: x[0])]
            report['order'] = 'id3'
        else:
            report['order'] = 'filename'
            if order == 'auto':
                report['warnings'].append('Missing or ambiguous ID3 numbering; using natural filename order')
        pictures = [p for _, p in tracks if p is not None]
        tracks = [t for t, _ in tracks]
        for i, t in enumerate(tracks, 1):
            t['sequence'] = i
        def consensus(key):
            values = {t['id3'][key] for t in tracks if t['id3'][key]}
            if len(values) > 1:
                report['warnings'].append(f'Conflicting ID3 field: {key}')
            return next(iter(values)) if len(values) == 1 else None
        album, artist = consensus('album'), consensus('artist')
        if pictures:
            _, ext, data = min(pictures, key=lambda p: p[0])
            cover = f'cover.{ext}'
            (output / cover).write_bytes(data)
        else:
            report['warnings'].append('No supported embedded cover found')
        catalog = dict(schemaVersion=1, bookId=book_id, title=title or album or source.name,
                       author=author or artist, narrator=narrator, cover=cover, trackCount=len(tracks),
                       totalDurationSeconds=round(sum(t['durationSeconds'] for t in tracks), 3), tracks=tracks)
        lines = ['#EXTM3U']
        for t in tracks:
            label = ' '.join(t['title'].splitlines())
            lines.extend([f'#EXTINF:{t["durationSeconds"]:.3f},{label}', (source / t['sourceFile']).as_uri()])
        (output / 'playlist.m3u8').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        (output / 'checksums.sha256').write_text(''.join(f'{t["sha256"]}  {t["sourceFile"]}\n' for t in tracks), encoding='utf-8')
        write_json(output / 'catalog.json', catalog)
        report['status'] = 'success'
        return report
    except (OSError, ValueError) as exc:
        report['errors'].append(str(exc))
        for name in ('catalog.json', 'playlist.m3u8', 'checksums.sha256', 'cover.jpg', 'cover.png'):
            (output / name).unlink(missing_ok=True)
        return report
    finally:
        write_json(output / 'import-report.json', report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--book-id', required=True)
    parser.add_argument('--expected-tracks', type=int)
    parser.add_argument('--title')
    parser.add_argument('--author')
    parser.add_argument('--narrator')
    parser.add_argument('--order', choices=['auto', 'filename'], default='auto')
    args = parser.parse_args()
    try:
        report = prepare(args.source, args.output, args.book_id, args.expected_tracks,
                         args.title, args.author, args.narrator, args.order)
    except (OSError, ValueError) as exc:
        print(f'Import failed: {exc}', file=sys.stderr)
        return 1
    print(f'Import {report["status"]}: {report["readTracks"]}/{report["foundTracks"]} tracks; '
          f'{len(report["warnings"])} warnings, {len(report["errors"])} errors. See import-report.json.')
    return 0 if report['status'] == 'success' else 1


if __name__ == '__main__':
    sys.exit(main())
