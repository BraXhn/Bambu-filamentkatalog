"""Skanning: uppslagning av koder och taggar, inlärda streckkoder, AMS-spolar och migrering av äldre databas."""
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

R = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, R)
from katalog import bambu, config, db, printers, scan, spools  # noqa: E402
from katalog.routes.spools import SpoolsRoutes  # noqa: E402

CATALOG = json.loads(Path(R, 'dist', 'data.json').read_text(encoding='utf-8'))


class Base(unittest.TestCase):
    def setUp(self):
        self.saved = {k: getattr(config, k) for k in ('DATA_DIR', 'DB_PATH', 'STATE_DIR', 'CATALOG_PATH')}
        self.tmp = Path(tempfile.mkdtemp())
        config.DATA_DIR, config.DB_PATH, config.STATE_DIR = self.tmp, self.tmp / 'katalog.db', self.tmp / 'state'
        config.CATALOG_PATH = Path(R, 'dist', 'data.json')
        db._local.conn = None

    def tearDown(self):
        db.conn().close()
        db._local.conn = None
        for k, v in self.saved.items():
            setattr(config, k, v)
        shutil.rmtree(self.tmp, ignore_errors=True)


class Scan(Base):
    def setUp(self):
        super().setUp()
        db.init()
        self.uid = db.create_user('bea', 'x')

    def test_normalize(self):
        self.assertEqual(scan.normalize_tag('04:a2:3b:4c'), '04A23B4C')
        self.assertIsNone(scan.normalize_tag('0000000000000000'))      # AMS: ingen Bambu-tagg
        self.assertIsNone(scan.normalize_tag('abc'))
        self.assertIsNone(scan.normalize_code('x' * 65))
        self.assertIsNone(scan.normalize_code('a\nb'))
        self.assertEqual(scan.normalize_code('  123 '), '123')

    def test_resolve_order(self):
        r = scan.resolve(self.uid, 'PLA Basic 10101 1kg', catalog=CATALOG)
        self.assertEqual((r['via'], r['item']['key']), ('färgnummer', 'PLA Basic|10101'))
        self.assertEqual(scan.resolve(self.uid, 'https://example/p?sku=A00-A0', catalog=CATALOG)['item']['key'], 'PLA Basic|10300')
        self.assertFalse(scan.resolve(self.uid, '6975337035077', catalog=CATALOG)['found'])   # EAN-13: inga lösa femsiffriga tal
        db.set_scan_code(self.uid, '6975337035077', 'PLA Basic|10300')
        self.assertEqual(scan.resolve(self.uid, '6975337035077', catalog=CATALOG)['via'], 'inlärd kod')
        other = db.create_user('cid', 'x')
        self.assertFalse(scan.resolve(other, '6975337035077', catalog=CATALOG)['found'])       # inlärda koder är personliga
        item = scan.describe(next(d for d in CATALOG if scan.key_of(d) == 'PLA Basic|10101'))
        sid, new = spools.add_from_catalog(self.uid, item, tag='04A23B4C', remain_pct=50)
        s = db.get_spool(self.uid, sid)
        self.assertTrue(new)
        self.assertEqual((s['remaining_g'], s['tare_g'], s['tag'], s['material']), (500, 250, '04A23B4C', 'PLA Basic'))
        self.assertIsNotNone(s['opened'])
        r = scan.resolve(self.uid, '', tag='04:a2:3b:4c', catalog=CATALOG)
        self.assertEqual((r['via'], r['spool']['id']), ('spole', sid))
        self.assertEqual(spools.add_from_catalog(self.uid, item, tag='04A23B4C'), (sid, False))
        self.assertIsNone(scan.resolve(other, '', tag='04A23B4C', catalog=CATALOG)['spool'])

    def test_learned_code_wins_and_export(self):
        from katalog import dataio
        qr = 'LOT 10101 2026'                                                    # fristående femsiffrigt tal som inte är färgen
        self.assertEqual(scan.resolve(self.uid, qr, catalog=CATALOG)['item']['key'], 'PLA Basic|10101')
        db.set_scan_code(self.uid, qr, 'PLA Basic|10300')                        # användaren kopplar om
        self.assertEqual(scan.resolve(self.uid, qr, catalog=CATALOG)['item']['key'], 'PLA Basic|10300')
        item = scan.describe(next(d for d in CATALOG if scan.key_of(d) == 'PLA Basic|10101'))
        spools.add_from_catalog(self.uid, item, tag='04A23B4C')
        with self.assertRaises(sqlite3.IntegrityError):                          # unikt index per användare och tagg
            db.add_spool(self.uid, key=item['key'], name='x', remaining_g=1, tag='04A23B4C')
        data = dataio.export({'id': self.uid, 'username': 'bea'})
        self.assertEqual(data['spools'][0]['tag'], '04A23B4C')
        self.assertEqual(data['scan_codes'], [{'code': qr, 'key': 'PLA Basic|10300'}])
        other = db.create_user('cid', 'x')
        names = {scan.key_of(d): d['name'] for d in CATALOG}
        n = dataio.import_data(other, data, names)
        self.assertEqual((n['spolar'], n['koder']), (1, 1))
        self.assertEqual(db.spool_by_tag(other, '04A23B4C')['name'], 'PLA Basic Black')
        self.assertEqual(db.get_scan_code(other, qr), 'PLA Basic|10300')

    def test_learned_code_limit(self):
        old = db.SCAN_CODES_MAX
        db.SCAN_CODES_MAX = 2
        try:
            self.assertTrue(db.set_scan_code(self.uid, 'a1', 'PLA Basic|10101'))
            self.assertTrue(db.set_scan_code(self.uid, 'a2', 'PLA Basic|10101'))
            self.assertFalse(db.set_scan_code(self.uid, 'a3', 'PLA Basic|10101'))
            self.assertTrue(db.set_scan_code(self.uid, 'a1', 'PLA Basic|10300'))      # ändra befintlig går alltid
            self.assertEqual(db.get_scan_code(self.uid, 'a1'), 'PLA Basic|10300')
        finally:
            db.SCAN_CODES_MAX = old

    def test_ams_candidates(self):
        db.save_printer(self.uid, 'SER1', 'Verkstad', 'P1S', 'cloud')
        pid = db.list_printers(self.uid)[0]['id']
        tray = {'id': '0', 'tray_type': 'PLA', 'tray_sub_brands': 'PLA Basic', 'tray_info_idx': 'GFA00', 'tray_color': '000000FF',
                'remain': 60, 'tray_uuid': 'A1B2C3D4E5F60718293A4B5C6D7E8F90'}
        empty = dict(tray, id='1', tray_uuid='00000000000000000000000000000000')
        printers._states[pid] = {'report': {'ams': {'ams': [{'id': '0', 'tray': [tray, empty]}], 'tray_now': '255'}}}
        try:
            found = SpoolsRoutes._ams_new(self.uid)
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0]['uuid'], 'A1B2C3D4E5F60718293A4B5C6D7E8F90')
            self.assertTrue(found[0]['slot'].startswith('Verkstad'))
            item = scan.describe(next(d for d in CATALOG if scan.key_of(d) == found[0]['key']))
            spools.add_from_catalog(self.uid, item, tag=found[0]['uuid'], remain_pct=60)
            self.assertEqual(SpoolsRoutes._ams_new(self.uid), [])
        finally:
            printers._states.pop(pid, None)


class Migration(Base):
    def test_old_database_gets_tag_column(self):
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        c = sqlite3.connect(config.DB_PATH)
        c.executescript("""CREATE TABLE spools (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, key TEXT, name TEXT NOT NULL,
            material TEXT, color TEXT, net_g INTEGER NOT NULL DEFAULT 1000, tare_g INTEGER NOT NULL DEFAULT 250,
            remaining_g REAL NOT NULL, opened TEXT, dried TEXT, location TEXT, note TEXT, archived INTEGER NOT NULL DEFAULT 0,
            created REAL NOT NULL, updated REAL NOT NULL);""")
        c.close()
        db.init()
        cols = {r[1] for r in db.conn().execute('PRAGMA table_info(spools)')}
        self.assertIn('tag', cols)
        uid = db.create_user('bea', 'x')
        self.assertTrue(db.set_scan_code(uid, '123', 'PLA Basic|10101'))


if __name__ == '__main__':
    unittest.main()
