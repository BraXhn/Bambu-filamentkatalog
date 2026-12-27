"""SQLite-lagring för användare, sessioner, ägda filament och prisuppdateringar."""
import json
import os
import sqlite3
import threading
import time
from contextlib import contextmanager

from . import config

_lock = threading.RLock()
_local = threading.local()

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    pw_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    last_login REAL,
    failed_logins INTEGER NOT NULL DEFAULT 0,
    locked_until REAL NOT NULL DEFAULT 0,
    must_change_pw INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,                -- sha256 av sessionstoken (själva token lagras aldrig)
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf TEXT NOT NULL,
    created REAL NOT NULL,
    last_seen REAL NOT NULL,
    ip TEXT,
    user_agent TEXT
);
CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
CREATE TABLE IF NOT EXISTS owned (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    items TEXT NOT NULL,
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS cart (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key TEXT NOT NULL,                  -- katalognyckel, t.ex. "PLA Basic|10101"
    qty INTEGER NOT NULL DEFAULT 1,
    pack TEXT NOT NULL DEFAULT 'any',   -- any | Spole | Refill
    added REAL NOT NULL,
    PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY,
    started REAL NOT NULL,
    finished REAL,
    trigger TEXT NOT NULL,
    status TEXT NOT NULL,              -- running | ok | partial | failed
    summary TEXT,                      -- JSON per källa
    log TEXT
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS bambu_links (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    account TEXT NOT NULL,
    region TEXT NOT NULL DEFAULT 'global',
    token TEXT,                         -- Bambu-token (~90 dagar), visas aldrig i gränssnittet
    token_expires REAL,
    linked REAL NOT NULL,
    status TEXT NOT NULL DEFAULT 'ok',  -- ok | expired | error
    error TEXT,
    last_sync REAL,
    last_attempt REAL,
    matched TEXT,                       -- JSON {katalognyckel: {grams, total, spools}}
    unmatched TEXT                      -- JSON [{name, color, grams}]
);
CREATE TABLE IF NOT EXISTS wish (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    items TEXT NOT NULL,                -- JSON-lista med katalognycklar
    updated REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS prefs (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key TEXT NOT NULL,                  -- t.ex. budget, low_grams
    value TEXT NOT NULL,
    PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS alerts (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key TEXT NOT NULL,                  -- katalognyckel på önskelistan
    target INTEGER,                     -- målpris i kr inkl. frakt, eller NULL
    min_discount INTEGER,               -- minsta rabatt i procent, eller NULL
    notified TEXT,                      -- senast aviserade träff ("pris|rabatt"), NULL = ingen träff aviserad
    PRIMARY KEY (user_id, key)
);
CREATE TABLE IF NOT EXISTS purchases (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ts REAL NOT NULL,
    shop TEXT NOT NULL,
    key TEXT NOT NULL,
    qty INTEGER NOT NULL,
    unit_price INTEGER NOT NULL,        -- kr per enhet (efter mängdrabatt), utan frakt
    pack TEXT,
    url TEXT,
    weight INTEGER                      -- gram per enhet (för kr/kg i kostnadsräknaren)
);
CREATE INDEX IF NOT EXISTS purchases_user ON purchases(user_id, ts);
CREATE TABLE IF NOT EXISTS prints (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    ts REAL NOT NULL,                   -- start
    name TEXT NOT NULL,
    printer TEXT,
    hours REAL NOT NULL DEFAULT 0,
    grams TEXT NOT NULL,                -- JSON {katalognyckel eller "": gram}
    filament REAL NOT NULL DEFAULT 0,   -- kr
    el REAL NOT NULL DEFAULT 0,
    kwh REAL NOT NULL DEFAULT 0,
    wear REAL NOT NULL DEFAULT 0,
    total REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'ok',  -- ok | failed | cancelled
    source TEXT NOT NULL DEFAULT 'manual',  -- manual | bambu
    ext_id TEXT,                        -- Bambu-molnets uppgifts-id
    UNIQUE (user_id, source, ext_id)
);
CREATE INDEX IF NOT EXISTS prints_user ON prints(user_id, ts);
CREATE TABLE IF NOT EXISTS printers (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    serial TEXT NOT NULL,
    model TEXT,
    mode TEXT NOT NULL DEFAULT 'cloud',  -- cloud (Bambu-molnet) | lan (direkt mot skrivaren)
    host TEXT,                           -- skrivarens IP-adress i lokala nätet
    access_code TEXT,                    -- skrivarens åtkomstkod (LAN), visas aldrig
    watts INTEGER,
    created REAL NOT NULL,
    UNIQUE (user_id, serial)
);
CREATE TABLE IF NOT EXISTS projects (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    customer TEXT,
    colors TEXT NOT NULL DEFAULT '[]',   -- JSON-lista med katalognycklar (färgpalett)
    note TEXT,
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS api_tokens (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,     -- sha256 av token (själva token lagras aldrig)
    created REAL NOT NULL,
    last_used REAL
);
CREATE TABLE IF NOT EXISTS price_daily (
    key TEXT NOT NULL,                   -- katalognyckel
    day TEXT NOT NULL,                   -- YYYY-MM-DD
    best INTEGER NOT NULL,               -- lägsta varupris (kr, 1 kg-förpackning) den dagen
    PRIMARY KEY (key, day)
);
CREATE TABLE IF NOT EXISTS spools (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key TEXT,                            -- katalognyckel, eller NULL för andra märken
    name TEXT NOT NULL,                  -- visningsnamn (t.ex. "Polymaker PolyTerra Charcoal")
    material TEXT,                       -- PLA, PETG ... (för materialguide och torkning)
    color TEXT,                          -- #RRGGBB
    net_g INTEGER NOT NULL DEFAULT 1000, -- filament när spolen var ny
    tare_g INTEGER NOT NULL DEFAULT 250, -- tom spole
    remaining_g REAL NOT NULL,
    opened TEXT,                         -- YYYY-MM-DD
    dried TEXT,                          -- YYYY-MM-DD
    location TEXT,
    note TEXT,
    archived INTEGER NOT NULL DEFAULT 0,
    created REAL NOT NULL,
    updated REAL NOT NULL,
    tag TEXT                             -- RFID/NFC-taggens id (hex, versaler), t.ex. från AMS eller en egen NFC-tagg
);
CREATE INDEX IF NOT EXISTS spools_user ON spools(user_id, archived);
CREATE TABLE IF NOT EXISTS scan_codes (   -- streckkoder som användaren kopplat till en katalogfärg
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code TEXT NOT NULL,
    key TEXT NOT NULL,
    created REAL NOT NULL,
    PRIMARY KEY (user_id, code)
);
CREATE TABLE IF NOT EXISTS maintenance (
    printer_id INTEGER NOT NULL REFERENCES printers(id) ON DELETE CASCADE,
    task TEXT NOT NULL,
    done_ts REAL NOT NULL,
    done_hours REAL NOT NULL,
    PRIMARY KEY (printer_id, task)
);
CREATE TABLE IF NOT EXISTS cart_shares (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,    -- sha256 av delningslänkens token (själva token lagras aldrig)
    created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS bambu_pending (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    account TEXT NOT NULL,
    region TEXT NOT NULL,
    step TEXT NOT NULL,                 -- code | tfa
    tfa_key TEXT,
    created REAL NOT NULL
);
"""


def _connect():
    conn = sqlite3.connect(str(config.DB_PATH), timeout=15, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys=ON')
    # WAL kräver delat minne (mmap) som Unraids /mnt/user (FUSE) inte hanterar pålitligt.
    # Vanlig journal räcker gott för den här mängden skrivningar.
    conn.execute('PRAGMA journal_mode=' + ('WAL' if os.environ.get('SQLITE_WAL', '').lower() == 'true' else 'DELETE'))
    conn.execute('PRAGMA busy_timeout=15000')
    conn.execute('PRAGMA synchronous=NORMAL')
    return conn


def close_thread_conn():
    """Stänger trådens anslutning (anropas när en förfrågan är klar)."""
    c = getattr(_local, 'conn', None)
    if c is not None:
        _local.conn = None
        try:
            c.close()
        except Exception:  # noqa: BLE001
            pass


def conn():
    c = getattr(_local, 'conn', None)
    if c is None:
        c = _connect()
        _local.conn = c
    return c


@contextmanager
def tx():
    c = conn()
    with _lock:
        c.execute('BEGIN IMMEDIATE')
        try:
            yield c
            c.execute('COMMIT')
        except BaseException:
            c.execute('ROLLBACK')
            raise


def init():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        conn().executescript(SCHEMA)
        _migrate(conn())
        try:  # databasen innehåller inloggningsnycklar: bara containeranvändaren får läsa den
            import os
            os.chmod(config.DB_PATH, 0o600)
        except OSError:
            pass


def _migrate(c):
    """Kolumner som tillkommit efter att tabellen skapats (CREATE TABLE IF NOT EXISTS ändrar inte befintliga)."""
    # Samtycke för Home Assistant/Spoolman infördes efter att kopplingarna fanns: den som redan var vald behåller
    # kopplingen (en gång; drar användaren tillbaka samtycket senare gäller det).
    if not c.execute("SELECT 1 FROM settings WHERE key='integrations_migrated'").fetchone():
        for setting in ('ha_user_id', 'spoolman_user_id'):
            r = c.execute('SELECT value FROM settings WHERE key=?', (setting,)).fetchone()
            if r and str(r[0]).isdigit() and c.execute('SELECT 1 FROM users WHERE id=?', (int(r[0]),)).fetchone():
                c.execute("INSERT OR IGNORE INTO prefs(user_id,key,value) VALUES(?, 'integrations_ok', '1')", (int(r[0]),))
        c.execute("INSERT OR REPLACE INTO settings(key,value) VALUES('integrations_migrated','1')")
    cols = {r[1] for r in c.execute('PRAGMA table_info(purchases)')}
    if 'weight' not in cols:
        c.execute('ALTER TABLE purchases ADD COLUMN weight INTEGER')
    pcols = {r[1] for r in c.execute('PRAGMA table_info(prints)')}
    for col, typ in (('reason', 'TEXT'), ('project_id', 'INTEGER')):
        if col not in pcols:
            c.execute(f'ALTER TABLE prints ADD COLUMN {col} {typ}')
    ccols = {r[1] for r in c.execute('PRAGMA table_info(cart)')}
    if 'shop' not in ccols:
        c.execute('ALTER TABLE cart ADD COLUMN shop TEXT')    # låst butik för raden (NULL = valfri)
    if 'receipt' not in cols:
        c.execute('ALTER TABLE purchases ADD COLUMN receipt TEXT')   # filnamn under /data/receipts/<användare>/
    scols = {r[1] for r in c.execute('PRAGMA table_info(spools)')}
    if 'tag' not in scols:
        c.execute('ALTER TABLE spools ADD COLUMN tag TEXT')
    c.execute('DROP INDEX IF EXISTS spools_tag')
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS spools_tag_u ON spools(user_id, tag) WHERE tag IS NOT NULL')


def recover_runs():
    """Körningar som stod som pågående när servern startade avbröts av omstarten. Bara serverprocessen
    får anropa detta – ett CLI-kommando medan servern kör skulle annars avbryta en pågående uppdatering."""
    with _lock:
        conn().execute("UPDATE runs SET status='failed', finished=?, log=COALESCE(log,'')||'\nAvbruten (omstart).' "
                       "WHERE status='running'", (time.time(),))


# --- settings ---
def get_setting(key, default=None):
    r = conn().execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
    return r['value'] if r else default


def set_setting(key, value):
    with tx() as c:
        c.execute('INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                  (key, value))


def delete_setting(key):
    with tx() as c:
        c.execute('DELETE FROM settings WHERE key=?', (key,))


# --- users ---
def user_count():
    return conn().execute('SELECT COUNT(*) FROM users').fetchone()[0]


def admin_count():
    return conn().execute('SELECT COUNT(*) FROM users WHERE is_admin=1').fetchone()[0]


def get_user(user_id):
    return conn().execute('SELECT * FROM users WHERE id=?', (user_id,)).fetchone()


def get_user_by_name(username):
    return conn().execute('SELECT * FROM users WHERE username=? COLLATE NOCASE', (username,)).fetchone()


def list_users():
    return conn().execute(
        'SELECT u.*, (SELECT COUNT(*) FROM sessions s WHERE s.user_id=u.id) AS sessions '
        'FROM users u ORDER BY u.username COLLATE NOCASE').fetchall()


def create_user(username, pw_hash, is_admin=False, must_change_pw=False):
    with tx() as c:
        cur = c.execute('INSERT INTO users(username,pw_hash,is_admin,created,must_change_pw) VALUES(?,?,?,?,?)',
                        (username, pw_hash, 1 if is_admin else 0, time.time(), 1 if must_change_pw else 0))
        return cur.lastrowid


def update_user(user_id, **fields):
    allowed = {'pw_hash', 'is_admin', 'last_login', 'failed_logins', 'locked_until', 'must_change_pw'}
    keys = [k for k in fields if k in allowed]
    if not keys:
        return
    with tx() as c:
        c.execute(f"UPDATE users SET {', '.join(k + '=?' for k in keys)} WHERE id=?",
                  [fields[k] for k in keys] + [user_id])


def delete_user(user_id):
    with tx() as c:
        c.execute('DELETE FROM users WHERE id=?', (user_id,))


def delete_user_keep_admin(user_id):
    """Tar bort användaren om det fortfarande finns minst en annan administratör. Atomiskt."""
    with tx() as c:
        return c.execute('DELETE FROM users WHERE id=? AND (is_admin=0 OR '
                         '(SELECT COUNT(*) FROM users WHERE is_admin=1) > 1)', (user_id,)).rowcount == 1


def toggle_admin_keep_one(user_id):
    """Växlar admin-roll; nekar om det skulle lämna noll administratörer. Atomiskt."""
    with tx() as c:
        return c.execute('UPDATE users SET is_admin = 1 - is_admin WHERE id=? AND (is_admin=0 OR '
                         '(SELECT COUNT(*) FROM users WHERE is_admin=1) > 1)', (user_id,)).rowcount == 1


def register_failure(user_id, max_fails, lock_seconds, now):
    """Atomisk ökning av misslyckade försök; låser kontot vid gränsen."""
    with tx() as c:
        c.execute('UPDATE users SET failed_logins = failed_logins + 1 WHERE id=?', (user_id,))
        c.execute('UPDATE users SET locked_until=?, failed_logins=0 WHERE id=? AND failed_logins>=?',
                  (now + lock_seconds, user_id, max_fails))


# --- sessions ---
def create_session(sid_hash, user_id, csrf, ip, user_agent):
    now = time.time()
    with tx() as c:
        c.execute('INSERT INTO sessions(id,user_id,csrf,created,last_seen,ip,user_agent) VALUES(?,?,?,?,?,?,?)',
                  (sid_hash, user_id, csrf, now, now, ip, (user_agent or '')[:200]))


def get_session(sid_hash):
    return conn().execute(
        'SELECT s.*, u.username, u.is_admin, u.must_change_pw FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.id=?',
        (sid_hash,)).fetchone()


def touch_session(sid_hash, ts):
    with tx() as c:
        c.execute('UPDATE sessions SET last_seen=? WHERE id=?', (ts, sid_hash))


def delete_session(sid_hash):
    with tx() as c:
        c.execute('DELETE FROM sessions WHERE id=?', (sid_hash,))


def delete_user_sessions(user_id, except_id=None):
    with tx() as c:
        if except_id:
            c.execute('DELETE FROM sessions WHERE user_id=? AND id<>?', (user_id, except_id))
        else:
            c.execute('DELETE FROM sessions WHERE user_id=?', (user_id,))


def purge_sessions(idle_before, created_before):
    with tx() as c:
        c.execute('DELETE FROM sessions WHERE last_seen<? OR created<?', (idle_before, created_before))


# --- owned ---
def get_owned(user_id):
    r = conn().execute('SELECT items FROM owned WHERE user_id=?', (user_id,)).fetchone()
    return json.loads(r['items']) if r else None


def set_owned(user_id, items):
    with tx() as c:
        c.execute('INSERT INTO owned(user_id,items,updated) VALUES(?,?,?) '
                  'ON CONFLICT(user_id) DO UPDATE SET items=excluded.items, updated=excluded.updated',
                  (user_id, json.dumps(items, ensure_ascii=False), time.time()))


# --- önskelista ---
def get_wish(user_id):
    r = conn().execute('SELECT items FROM wish WHERE user_id=?', (user_id,)).fetchone()
    return json.loads(r['items']) if r else []


def set_wish(user_id, items):
    with tx() as c:
        c.execute('INSERT INTO wish(user_id,items,updated) VALUES(?,?,?) '
                  'ON CONFLICT(user_id) DO UPDATE SET items=excluded.items, updated=excluded.updated',
                  (user_id, json.dumps(items, ensure_ascii=False), time.time()))


# --- prisbevakning ---
def get_alerts(user_id):
    return {r['key']: r for r in conn().execute('SELECT * FROM alerts WHERE user_id=?', (user_id,))}


def set_alert(user_id, key, target, min_discount):
    with tx() as c:
        if target is None and min_discount is None:
            c.execute('DELETE FROM alerts WHERE user_id=? AND key=?', (user_id, key))
        else:
            c.execute('INSERT INTO alerts(user_id,key,target,min_discount,notified) VALUES(?,?,?,?,NULL) '
                      'ON CONFLICT(user_id,key) DO UPDATE SET target=excluded.target, min_discount=excluded.min_discount, '
                      'notified=NULL', (user_id, key, target, min_discount))


def set_alert_notified(user_id, key, value):
    with tx() as c:
        c.execute('UPDATE alerts SET notified=? WHERE user_id=? AND key=?', (value, user_id, key))


def alert_users():
    return [r['user_id'] for r in conn().execute('SELECT DISTINCT user_id FROM alerts')]


# --- köphistorik ---
def add_purchases(user_id, rows):
    """rows: [(shop, key, qty, unit_price, pack, url, weight)]"""
    now = time.time()
    with tx() as c:
        c.executemany('INSERT INTO purchases(user_id,ts,shop,key,qty,unit_price,pack,url,weight) VALUES(?,?,?,?,?,?,?,?,?)',
                      [(user_id, now) + tuple(r) for r in rows])


def last_paid(user_id):
    """{katalognyckel: (kr per enhet, gram per enhet)} från det senaste köpet av varje färg."""
    out = {}
    for r in conn().execute('SELECT key, unit_price, weight FROM purchases WHERE user_id=? ORDER BY ts', (user_id,)):
        out[r['key']] = (r['unit_price'], r['weight'] or 1000)
    return out


def get_purchases(user_id, limit=200):
    return conn().execute('SELECT * FROM purchases WHERE user_id=? ORDER BY ts DESC, id LIMIT ?', (user_id, limit)).fetchall()


def purchase_batch(user_id, purchase_id):
    """Alla rader från samma köp (samma tid och butik) som raden purchase_id."""
    r = conn().execute('SELECT ts, shop FROM purchases WHERE id=? AND user_id=?', (purchase_id, user_id)).fetchone()
    if not r:
        return []
    return conn().execute('SELECT * FROM purchases WHERE user_id=? AND ts=? AND shop=? ORDER BY id',
                          (user_id, r['ts'], r['shop'])).fetchall()


def set_receipt(user_id, purchase_id, filename):
    rows = purchase_batch(user_id, purchase_id)
    with tx() as c:
        for r in rows:
            c.execute('UPDATE purchases SET receipt=? WHERE id=?', (filename, r['id']))
    return bool(rows)


# --- utskriftslogg ---
def add_print(user_id, ts, name, printer, hours, grams, filament, el, kwh, wear, total, status='ok', source='manual', ext_id=None):
    with tx() as c:
        cur = c.execute('INSERT OR IGNORE INTO prints(user_id,ts,name,printer,hours,grams,filament,el,kwh,wear,total,status,source,ext_id) '
                        'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                        (user_id, ts, name[:120], printer, hours, json.dumps(grams, ensure_ascii=False), filament, el, kwh,
                         wear, total, status, source, ext_id))
        return cur.lastrowid if cur.rowcount > 0 else 0


def get_prints(user_id, since=0, limit=1000):
    return conn().execute('SELECT * FROM prints WHERE user_id=? AND ts>=? ORDER BY ts DESC LIMIT ?',
                          (user_id, since, limit)).fetchall()


def delete_print(user_id, print_id):
    with tx() as c:
        c.execute('DELETE FROM prints WHERE id=? AND user_id=?', (print_id, user_id))


def print_ext_ids(user_id, source='bambu'):
    return {r['ext_id'] for r in conn().execute('SELECT ext_id FROM prints WHERE user_id=? AND source=?', (user_id, source))}


def restore_from(path):
    """Ersätter databasens innehåll med en säkerhetskopia (SQLite backup-API, säkert medan servern kör)."""
    import sqlite3
    src = sqlite3.connect(str(path))
    try:
        with _lock:
            src.backup(conn())
    finally:
        src.close()
    with _lock:
        conn().executescript(SCHEMA)   # en äldre kopia saknar nyare tabeller
        _migrate(conn())


# --- skrivare ---
def list_printers(user_id=None):
    if user_id is None:
        return conn().execute('SELECT * FROM printers ORDER BY id').fetchall()
    return conn().execute('SELECT * FROM printers WHERE user_id=? ORDER BY id', (user_id,)).fetchall()


def get_printer(user_id, printer_id):
    return conn().execute('SELECT * FROM printers WHERE id=? AND user_id=?', (printer_id, user_id)).fetchone()


def save_printer(user_id, serial, name, model=None, mode='cloud', host=None, access_code=None, watts=None):
    with tx() as c:
        c.execute('INSERT INTO printers(user_id,name,serial,model,mode,host,access_code,watts,created) VALUES(?,?,?,?,?,?,?,?,?) '
                  'ON CONFLICT(user_id,serial) DO UPDATE SET name=excluded.name, model=COALESCE(excluded.model, model), '
                  'mode=excluded.mode, host=COALESCE(excluded.host, host), access_code=COALESCE(excluded.access_code, access_code), '
                  'watts=COALESCE(excluded.watts, watts)',
                  (user_id, name[:60], serial, model, mode, host, access_code, watts, time.time()))


def update_printer(user_id, printer_id, **fields):
    allowed = {k: v for k, v in fields.items() if k in ('name', 'mode', 'host', 'access_code', 'watts')}
    if allowed:
        with tx() as c:
            c.execute(f'UPDATE printers SET {", ".join(k + "=?" for k in allowed)} WHERE id=? AND user_id=?',
                      (*allowed.values(), printer_id, user_id))


def delete_printer(user_id, printer_id):
    with tx() as c:
        c.execute('DELETE FROM printers WHERE id=? AND user_id=?', (printer_id, user_id))


# --- projekt ---
def list_projects(user_id):
    return conn().execute('SELECT * FROM projects WHERE user_id=? ORDER BY created DESC', (user_id,)).fetchall()


def get_project(user_id, project_id):
    return conn().execute('SELECT * FROM projects WHERE id=? AND user_id=?', (project_id, user_id)).fetchone()


def create_project(user_id, name, customer=None):
    with tx() as c:
        return c.execute('INSERT INTO projects(user_id,name,customer,created) VALUES(?,?,?,?)',
                         (user_id, name[:80], (customer or '')[:120] or None, time.time())).lastrowid


def update_project(user_id, project_id, **fields):
    allowed = {k: v for k, v in fields.items() if k in ('name', 'customer', 'colors', 'note')}
    if 'colors' in allowed:
        allowed['colors'] = json.dumps(allowed['colors'], ensure_ascii=False)
    if allowed:
        with tx() as c:
            c.execute(f'UPDATE projects SET {", ".join(k + "=?" for k in allowed)} WHERE id=? AND user_id=?',
                      (*allowed.values(), project_id, user_id))


def delete_project(user_id, project_id):
    with tx() as c:
        c.execute('UPDATE prints SET project_id=NULL WHERE user_id=? AND project_id=?', (user_id, project_id))
        c.execute('DELETE FROM projects WHERE id=? AND user_id=?', (project_id, user_id))


def update_print(user_id, print_id, **fields):
    allowed = {k: v for k, v in fields.items() if k in ('status', 'reason', 'project_id', 'name')}
    if allowed:
        with tx() as c:
            c.execute(f'UPDATE prints SET {", ".join(k + "=?" for k in allowed)} WHERE id=? AND user_id=?',
                      (*allowed.values(), print_id, user_id))


# --- personliga API-nycklar (genvägar, röstassistenter) ---
def create_api_token(user_id, name, token_hash):
    with tx() as c:
        c.execute('INSERT INTO api_tokens(user_id,name,token_hash,created) VALUES(?,?,?,?)', (user_id, name[:60], token_hash, time.time()))


def list_api_tokens(user_id):
    return conn().execute('SELECT id, name, created, last_used FROM api_tokens WHERE user_id=? ORDER BY id', (user_id,)).fetchall()


def delete_api_token(user_id, token_id):
    with tx() as c:
        c.execute('DELETE FROM api_tokens WHERE id=? AND user_id=?', (token_id, user_id))


def api_token_user(token_hash):
    r = conn().execute('SELECT id, user_id FROM api_tokens WHERE token_hash=?', (token_hash,)).fetchone()
    if not r:
        return None
    with tx() as c:
        c.execute('UPDATE api_tokens SET last_used=? WHERE id=?', (time.time(), r['id']))
    return get_user(r['user_id'])


# --- dagligt lägsta pris (för säsongsmönster; sparas längre än prishistoriken) ---
def save_daily_prices(day, best_by_key):
    with tx() as c:
        c.executemany('INSERT INTO price_daily(key,day,best) VALUES(?,?,?) ON CONFLICT(key,day) DO UPDATE SET best=MIN(best, excluded.best)',
                      [(k, day, int(v)) for k, v in best_by_key.items()])
        c.execute("DELETE FROM price_daily WHERE day < date(?, '-800 days')", (day,))


def daily_prices(key):
    return conn().execute('SELECT day, best FROM price_daily WHERE key=? ORDER BY day', (key,)).fetchall()


# --- spolar ---
SPOOL_FIELDS = ('key', 'name', 'material', 'color', 'net_g', 'tare_g', 'remaining_g', 'opened', 'dried', 'location', 'note', 'archived', 'tag')


def list_spools(user_id, archived=False):
    return conn().execute('SELECT * FROM spools WHERE user_id=? AND archived=? ORDER BY material, name',
                          (user_id, 1 if archived else 0)).fetchall()


def get_spool(user_id, spool_id):
    return conn().execute('SELECT * FROM spools WHERE id=? AND user_id=?', (spool_id, user_id)).fetchone()


def add_spool(user_id, **f):
    now = time.time()
    f = {k: v for k, v in f.items() if k in SPOOL_FIELDS}
    with tx() as c:
        return c.execute(f'INSERT INTO spools(user_id,{",".join(f)},created,updated) VALUES(?,{",".join("?" * len(f))},?,?)',
                         (user_id, *f.values(), now, now)).lastrowid


def update_spool(user_id, spool_id, **f):
    f = {k: v for k, v in f.items() if k in SPOOL_FIELDS}
    if f:
        with tx() as c:
            c.execute(f'UPDATE spools SET {", ".join(k + "=?" for k in f)}, updated=? WHERE id=? AND user_id=?',
                      (*f.values(), time.time(), spool_id, user_id))


def delete_spool(user_id, spool_id):
    with tx() as c:
        c.execute('DELETE FROM spools WHERE id=? AND user_id=?', (spool_id, user_id))


def spool_by_tag(user_id, tag):
    return conn().execute('SELECT * FROM spools WHERE user_id=? AND tag=? ORDER BY archived, id LIMIT 1', (user_id, tag)).fetchone()


# --- inlärda streckkoder ---
SCAN_CODES_MAX = 1000


def get_scan_code(user_id, code):
    r = conn().execute('SELECT key FROM scan_codes WHERE user_id=? AND code=?', (user_id, code)).fetchone()
    return r['key'] if r else None


def count_scan_codes(user_id):
    return conn().execute('SELECT COUNT(*) FROM scan_codes WHERE user_id=?', (user_id,)).fetchone()[0]


def list_scan_codes(user_id):
    return [dict(r) for r in conn().execute('SELECT code, key FROM scan_codes WHERE user_id=? ORDER BY created', (user_id,))]


def set_scan_code(user_id, code, key):
    """Returnerar False om användaren redan har för många inlärda koder."""
    with tx() as c:
        exists = c.execute('SELECT 1 FROM scan_codes WHERE user_id=? AND code=?', (user_id, code)).fetchone()
        if not exists and c.execute('SELECT COUNT(*) FROM scan_codes WHERE user_id=?', (user_id,)).fetchone()[0] >= SCAN_CODES_MAX:
            return False
        c.execute('INSERT INTO scan_codes(user_id,code,key,created) VALUES(?,?,?,?) '
                  'ON CONFLICT(user_id,code) DO UPDATE SET key=excluded.key', (user_id, code, key, time.time()))
    return True


# --- underhåll ---
def maintenance_done(printer_id):
    return {r['task']: r for r in conn().execute('SELECT * FROM maintenance WHERE printer_id=?', (printer_id,))}


def set_maintenance_done(printer_id, task, hours):
    with tx() as c:
        c.execute('INSERT INTO maintenance(printer_id,task,done_ts,done_hours) VALUES(?,?,?,?) ON CONFLICT(printer_id,task) '
                  'DO UPDATE SET done_ts=excluded.done_ts, done_hours=excluded.done_hours', (printer_id, task, time.time(), hours))


def set_cart_shop(user_id, key, shop):
    with tx() as c:
        c.execute('UPDATE cart SET shop=? WHERE user_id=? AND key=?', (shop, user_id, key))


# --- inställningar per användare ---
def get_pref(user_id, key, default=None):
    r = conn().execute('SELECT value FROM prefs WHERE user_id=? AND key=?', (user_id, key)).fetchone()
    return r['value'] if r else default


def set_pref(user_id, key, value):
    with tx() as c:
        if value is None:
            c.execute('DELETE FROM prefs WHERE user_id=? AND key=?', (user_id, key))
        else:
            c.execute('INSERT INTO prefs(user_id,key,value) VALUES(?,?,?) '
                      'ON CONFLICT(user_id,key) DO UPDATE SET value=excluded.value', (user_id, key, str(value)))


# --- delad inköpslista ---
def get_share(user_id):
    return conn().execute('SELECT * FROM cart_shares WHERE user_id=?', (user_id,)).fetchone()


def set_share(user_id, token_hash):
    with tx() as c:
        c.execute('INSERT INTO cart_shares(user_id,token_hash,created) VALUES(?,?,?) ON CONFLICT(user_id) '
                  'DO UPDATE SET token_hash=excluded.token_hash, created=excluded.created', (user_id, token_hash, time.time()))


def delete_share(user_id):
    with tx() as c:
        c.execute('DELETE FROM cart_shares WHERE user_id=?', (user_id,))


def share_user(token_hash):
    r = conn().execute('SELECT user_id FROM cart_shares WHERE token_hash=?', (token_hash,)).fetchone()
    return r['user_id'] if r else None


def carts_in_use():
    return [r['user_id'] for r in conn().execute('SELECT DISTINCT user_id FROM cart')]


def backup_to(path):
    """Konsekvent kopia av databasen (SQLite backup-API, fungerar medan servern skriver)."""
    import sqlite3
    dst = sqlite3.connect(str(path))
    try:
        with _lock:
            conn().backup(dst)
    finally:
        dst.close()


# --- runs ---
def start_run(trigger):
    with tx() as c:
        if c.execute("SELECT 1 FROM runs WHERE status='running'").fetchone():
            return None
        return c.execute("INSERT INTO runs(started,trigger,status) VALUES(?,?,'running')",
                         (time.time(), trigger)).lastrowid


def finish_run(run_id, status, summary, log):
    with tx() as c:
        c.execute('UPDATE runs SET finished=?, status=?, summary=?, log=? WHERE id=?',
                  (time.time(), status, json.dumps(summary, ensure_ascii=False), log, run_id))
        # Spara de 60 senaste körningarna.
        c.execute('DELETE FROM runs WHERE id NOT IN (SELECT id FROM runs ORDER BY id DESC LIMIT 60)')


def recent_runs(limit=10):
    return conn().execute('SELECT * FROM runs ORDER BY id DESC LIMIT ?', (limit,)).fetchall()


def running_run():
    return conn().execute("SELECT * FROM runs WHERE status='running' ORDER BY id DESC LIMIT 1").fetchone()


def complete_login(user_id, now):
    """Registrerar lyckad inloggning, men bara om kontot inte hann spärras under kontrollen."""
    with tx() as c:
        return c.execute('UPDATE users SET failed_logins=0, last_login=? WHERE id=? AND locked_until<=?',
                         (now, user_id, now)).rowcount == 1


# --- Bambu Lab-koppling ---
def get_bambu(user_id):
    return conn().execute('SELECT * FROM bambu_links WHERE user_id=?', (user_id,)).fetchone()


def list_bambu():
    return conn().execute('SELECT * FROM bambu_links WHERE token IS NOT NULL').fetchall()


def save_bambu_token(user_id, account, region, token, expires):
    now = time.time()
    with tx() as c:
        c.execute('INSERT INTO bambu_links(user_id,account,region,token,token_expires,linked,status,error) '
                  "VALUES(?,?,?,?,?,?,'ok',NULL) ON CONFLICT(user_id) DO UPDATE SET account=excluded.account, "
                  "region=excluded.region, token=excluded.token, token_expires=excluded.token_expires, "
                  "status='ok', error=NULL, "
                  # Annat konto: det gamla kontots innehav får inte ligga kvar.
                  "matched=CASE WHEN account=excluded.account THEN matched END, "
                  "unmatched=CASE WHEN account=excluded.account THEN unmatched END, "
                  "last_sync=CASE WHEN account=excluded.account THEN last_sync END, "
                  "linked=CASE WHEN account=excluded.account THEN linked ELSE excluded.linked END", (user_id, account, region, token, expires, now))
        c.execute('DELETE FROM bambu_pending WHERE user_id=?', (user_id,))


def save_bambu_sync(user_id, status, error=None, matched=None, unmatched=None, token=None):
    now = time.time()
    # Med token: uppdatera bara om det är det token som användes – kopplas kontot om under synken
    # ska varken det nya tokenet eller det nya kontots innehav skrivas över.
    where, args = (' WHERE user_id=? AND token IS ?', (user_id, token)) if token is not None else (' WHERE user_id=?', (user_id,))
    with tx() as c:
        if status == 'ok':
            c.execute("UPDATE bambu_links SET status='ok', error=NULL, last_sync=?, last_attempt=?, matched=?, "
                      'unmatched=?' + where, (now, now, json.dumps(matched, ensure_ascii=False),
                                              json.dumps(unmatched, ensure_ascii=False)) + args)
        else:
            # Behåll senast synkade innehav; bara status/fel ändras.
            c.execute('UPDATE bambu_links SET status=?, error=?, last_attempt=?' +
                      (', token=NULL' if status == 'expired' else '') + where,
                      (status, (error or '')[:300], now) + args)


def delete_bambu(user_id):
    with tx() as c:
        c.execute('DELETE FROM bambu_links WHERE user_id=?', (user_id,))
        c.execute('DELETE FROM bambu_pending WHERE user_id=?', (user_id,))


def set_bambu_pending(user_id, account, region, step, tfa_key=None):
    with tx() as c:
        c.execute('INSERT INTO bambu_pending(user_id,account,region,step,tfa_key,created) VALUES(?,?,?,?,?,?) '
                  'ON CONFLICT(user_id) DO UPDATE SET account=excluded.account, region=excluded.region, '
                  'step=excluded.step, tfa_key=excluded.tfa_key, created=excluded.created',
                  (user_id, account, region, step, tfa_key, time.time()))


def get_bambu_pending(user_id, max_age=900):
    r = conn().execute('SELECT * FROM bambu_pending WHERE user_id=?', (user_id,)).fetchone()
    if r and r['created'] < time.time() - max_age:
        with tx() as c:
            c.execute('DELETE FROM bambu_pending WHERE user_id=?', (user_id,))
        return None
    return r


def clear_bambu_pending(user_id):
    with tx() as c:
        c.execute('DELETE FROM bambu_pending WHERE user_id=?', (user_id,))


# --- inköpslista ---
CART_MAX_ITEMS = 200
CART_MAX_QTY = 50


def get_cart(user_id):
    return conn().execute('SELECT key, qty, pack, shop FROM cart WHERE user_id=? ORDER BY added', (user_id,)).fetchall()


def set_cart_item(user_id, key, qty, pack='any'):
    """qty <= 0 tar bort raden. Returnerar False om listan är full."""
    with tx() as c:
        if qty <= 0:
            c.execute('DELETE FROM cart WHERE user_id=? AND key=?', (user_id, key))
            return True
        exists = c.execute('SELECT 1 FROM cart WHERE user_id=? AND key=?', (user_id, key)).fetchone()
        if not exists and c.execute('SELECT COUNT(*) FROM cart WHERE user_id=?', (user_id,)).fetchone()[0] >= CART_MAX_ITEMS:
            return False
        c.execute('INSERT INTO cart(user_id,key,qty,pack,added) VALUES(?,?,?,?,?) '
                  'ON CONFLICT(user_id,key) DO UPDATE SET qty=excluded.qty, pack=excluded.pack',
                  (user_id, key, min(int(qty), CART_MAX_QTY), pack, time.time()))
        return True


def clear_cart(user_id):
    with tx() as c:
        c.execute('DELETE FROM cart WHERE user_id=?', (user_id,))
