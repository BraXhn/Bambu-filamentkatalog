"""Skanning: streckkod, QR-kod, artikelnummer eller RFID/NFC-tagg -> katalogfärg och/eller egen spole.

Ordning: egen spole med taggen, färgnummer (fem siffror), Bambus artikelnummer (t.ex. A00-K0),
streckkod som användaren tidigare kopplat till en färg. Bambus egna RFID-taggar är krypterade och kan
inte läsas av en webbläsare; deras id kommer i stället från AMS:en (tray_uuid) när spolen sitter i den.
"""
import json
import re
from pathlib import Path

from . import config, db

CODE_MAX = 64
_skus = {}


def normalize_tag(raw):
    """'04:A2:3B:...' eller '04a23b...' -> '04A23B...' (bara hex). None om det inte är ett rimligt tagg-id."""
    t = re.sub(r'[^0-9A-Fa-f]', '', str(raw or '')).upper()
    if not 8 <= len(t) <= 32 or set(t) == {'0'}:
        return None
    return t


def normalize_code(raw):
    """Streckkodens text, utan blanksteg i början och slutet. None om den är tom, för lång eller har styrtecken."""
    c = str(raw or '').strip()
    if not c or len(c) > CODE_MAX or any(ord(ch) < 32 for ch in c):
        return None
    return c


def skus():
    if not _skus:
        try:
            _skus.update(json.loads((Path(__file__).parent / 'prices' / 'bambu_skus.json').read_text(encoding='utf-8')))
        except (OSError, ValueError):
            pass
    return _skus


def _catalog():
    try:
        return json.loads(config.CATALOG_PATH.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []


def key_of(d):
    return d['type'] + '|' + (d['code'] or d['name'])


def describe(d):
    return {'key': key_of(d), 'type': d['type'], 'name': d['name'], 'code': d.get('code') or '',
            'hex': [h for h in (d.get('hex') or []) if re.fullmatch(r'#[0-9A-Fa-f]{3,8}', str(h))][:4]}


def _spool(s):
    return {'id': s['id'], 'name': s['name'], 'remaining': round(s['remaining_g']), 'archived': bool(s['archived'])}


def resolve(user_id, raw, tag=None, catalog=None):
    """{'found': bool, 'via': ..., 'item': {...} | None, 'spool': {...} | None, 'code': ..., 'tag': ...}"""
    catalog = catalog if catalog is not None else _catalog()
    by_key = {key_of(d): d for d in catalog}
    by_code = {}
    for d in catalog:
        if d.get('code'):
            by_code.setdefault(d['code'], d)
    out = {'found': False, 'via': None, 'item': None, 'spool': None, 'code': normalize_code(raw), 'tag': normalize_tag(tag)}

    def hit(via, d, spool=None):
        out.update(found=True, via=via, item=describe(d) if d else None, spool=_spool(spool) if spool else None)
        return out

    if out['tag']:
        s = db.spool_by_tag(user_id, out['tag'])
        if s:
            return hit('spole', by_key.get(s['key']), s)
    code = out['code']
    if not code:
        return out
    learned = db.get_scan_code(user_id, code)       # inlärd kod först: användarens eget val går före gissningar
    if learned and learned in by_key:
        return hit('inlärd kod', by_key[learned])
    upper = code.upper()
    for c in re.findall(r'(?<!\d)\d{5}(?!\d)', upper):
        if c in by_code:
            return hit('färgnummer', by_code[c])
    for sku in re.findall(r'[A-Z]\d{2}-[A-Z0-9]{2}', upper):
        c = skus().get(sku)
        if c and c in by_code:
            return hit('artikelnummer', by_code[c])
    return out
