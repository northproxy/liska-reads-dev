import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from mutagen.id3 import ID3, TIT2, TALB, TPE1, TRCK, APIC
from scripts.prepare_book import prepare

# MPEG-1 Layer III, 128 kbps, 44.1 kHz; silent synthetic frames.
FRAME = bytes.fromhex('fffb9000') + bytes(413)

class PreparationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.source = self.root / 'Книга'
        self.source.mkdir()
        self.output = self.root / 'library' / 'book'

    def audio(self, name, track=None, cover=False, count=50):
        p = self.source / name
        p.write_bytes(FRAME * count)
        if track is not None:
            tags = ID3()
            for frame in (TIT2(encoding=3,text=name), TALB(encoding=3,text='Book'), TPE1(encoding=3,text='Author'), TRCK(encoding=3,text=str(track))):
                tags.add(frame)
            if cover:
                import base64
                png = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jRZkAAAAASUVORK5CYII=')
                tags.add(APIC(encoding=3,mime='image/png',type=3,desc='Front',data=png))
            tags.save(p)
        return p

    def run_import(self, **kw):
        return prepare(self.source,self.output,'book',root=self.root,**kw)

    def catalog(self):
        return json.loads((self.output/'catalog.json').read_text(encoding='utf-8'))

    def test_metadata_cover_hash_and_originals(self):
        a=self.audio('10.mp3',1,True)
        b=self.audio('2.MP3',2,count=60)
        originals={p:(p.read_bytes(),p.stat().st_mtime_ns) for p in (a,b)}
        report=self.run_import(expected=2,narrator='Reader')
        self.assertEqual(report['status'],'success')
        c=self.catalog(); self.assertEqual(c['title'],'Book'); self.assertEqual(c['author'],'Author'); self.assertEqual(c['narrator'],'Reader')
        self.assertEqual(c['cover'],'cover.png'); self.assertTrue((self.output/'cover.png').exists())
        self.assertEqual([t['sourceFile'] for t in c['tracks']],['10.mp3','2.MP3'])
        self.assertAlmostEqual(c['tracks'][0]['durationSeconds'],50*1152/44100,places=2)
        self.assertEqual(c['totalDurationSeconds'],round(sum(t['durationSeconds'] for t in c['tracks']),3))
        for t,p in zip(c['tracks'],(a,b)):
            self.assertEqual(t['sha256'],hashlib.sha256(originals[p][0]).hexdigest())
            self.assertTrue(all(v is None for v in t['telegram'].values()))
            self.assertEqual((p.read_bytes(),p.stat().st_mtime_ns),originals[p])
        self.assertIn(a.as_uri(),(self.output/'playlist.m3u8').read_text(encoding='utf-8'))
        self.assertIn(c['tracks'][0]['sha256'],(self.output/'checksums.sha256').read_text(encoding='utf-8'))

    def test_natural_order_and_missing_tags(self):
        self.audio('10.mp3',count=55); self.audio('2.mp3')
        r=self.run_import(); self.assertEqual(r['order'],'filename'); self.assertTrue(r['warnings'])
        self.assertEqual([t['sourceFile'] for t in self.catalog()['tracks']],['2.mp3','10.mp3'])
        self.assertIsNone(self.catalog()['cover'])

    def test_duplicate_content(self):
        a=self.audio('1.mp3'); shutil.copyfile(a,self.source/'2.mp3')
        self.assertEqual(self.run_import()['status'],'failed'); self.assertFalse((self.output/'catalog.json').exists())

    def test_corrupt_file(self):
        (self.source/'bad.mp3').write_bytes(b'bad')
        self.assertEqual(self.run_import()['status'],'failed'); self.assertTrue((self.output/'import-report.json').exists())

    def test_count_mismatch(self):
        self.audio('1.mp3'); self.assertEqual(self.run_import(expected=23)['status'],'failed')
        self.assertFalse((self.output/'playlist.m3u8').exists())

    def test_empty(self):
        self.assertEqual(self.run_import()['status'],'failed')

    def test_no_overwrite(self):
        self.audio('1.mp3'); self.run_import(); before=(self.output/'catalog.json').read_bytes()
        with self.assertRaises(FileExistsError): self.run_import()
        self.assertEqual((self.output/'catalog.json').read_bytes(),before)

    def test_output_outside_library(self):
        with self.assertRaises(ValueError): prepare(self.source,self.root/'app'/'public'/'book','book',root=self.root)

    def test_noncanonical_root(self):
        self.audio('1.mp3')
        alias = self.source / '..'
        report = prepare(self.source, self.output, 'book', root=alias)
        self.assertEqual(report['status'], 'success')

    def test_nested_disc_and_override(self):
        (self.source/'disc').mkdir(); self.audio('disc/1.mp3',2); self.audio('2.mp3',1,count=60)
        self.assertEqual(self.run_import(order='filename',title='Override')['status'],'success')
        self.assertEqual(self.catalog()['title'],'Override')
        self.assertEqual(self.catalog()['tracks'][1]['sourceFile'],'disc/1.mp3')

if __name__ == '__main__': unittest.main()
