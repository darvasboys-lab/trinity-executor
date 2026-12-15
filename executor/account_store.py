"""Private account settings and encrypted credentials."""
import os
import fcntl
import json
import re
import sqlite3
import stat
import tempfile
from contextlib import contextmanager
from pathlib import Path

from cryptography.fernet import Fernet
from .paths import private_directory

MODES = ('Manual Approval', 'Automatic', 'Paused')


def _check_file(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
            or info.st_mode & 0o077 or info.st_nlink != 1):
        raise PermissionError('Expected a private regular file')


def _create_once(path, data):
    # Caller holds the private directory initialization lock. Atomic rename
    # publishes one inode; no transient hardlink count or crash orphan alias.
    if path.exists() or path.is_symlink():
        _check_file(path)
        return
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)
    _check_file(path)



class AccountStore:
    """Internal storage; alias must come from the verified server session."""

    def __init__(self, root: Path, alias: str):
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', alias):
            raise ValueError('Invalid account alias')
        root = root.expanduser().absolute()
        if root.name != 'executor':
            raise ValueError('Invalid runtime root')
        directory = root / 'users' / alias
        for path in (root, root / 'users', directory):
            if not path.is_dir():
                raise FileNotFoundError('Account not provisioned')
            private_directory(path)
        self.db = directory / 'executor.sqlite3'
        self.key = directory / 'credentials.key'
        # Serialize initial publication, including key creation, across processes.
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            _create_once(self.db, b'')
            with self._connection() as conn:
                conn.execute('BEGIN IMMEDIATE')
                conn.execute("""CREATE TABLE IF NOT EXISTS preferences (
                    id INTEGER PRIMARY KEY CHECK(id=1),
                    mode TEXT NOT NULL CHECK(mode IN ('Manual Approval','Automatic','Paused')),
                    capital_paise INTEGER CHECK(capital_paise >= 0)
                )""")
                if 'resume_mode' not in {r[1] for r in conn.execute('PRAGMA table_info(preferences)')}:
                    conn.execute("ALTER TABLE preferences ADD COLUMN resume_mode TEXT NOT NULL DEFAULT 'Manual Approval'")
                if 'settings_generation' not in {r[1] for r in conn.execute('PRAGMA table_info(preferences)')}:
                    conn.execute('ALTER TABLE preferences ADD COLUMN settings_generation INTEGER NOT NULL DEFAULT 0')
                if 'product_mode' not in {r[1] for r in conn.execute('PRAGMA table_info(preferences)')}:
                    conn.execute("ALTER TABLE preferences ADD COLUMN product_mode TEXT NOT NULL DEFAULT 'CNC' CHECK(product_mode IN ('CNC','MTF'))")
                if 'live_selection' not in {r[1] for r in conn.execute('PRAGMA table_info(preferences)')}:
                    conn.execute("ALTER TABLE preferences ADD COLUMN live_selection TEXT DEFAULT NULL")
                conn.execute("INSERT OR IGNORE INTO preferences(id, mode, capital_paise) VALUES (1, 'Manual Approval', NULL)")
                conn.execute('CREATE TABLE IF NOT EXISTS secrets (id INTEGER PRIMARY KEY CHECK(id=1), ciphertext BLOB NOT NULL)')
                if conn.execute('SELECT 1 FROM secrets WHERE id=1').fetchone():
                    _check_file(self.key)
                else:
                    _create_once(self.key, Fernet.generate_key())
        finally:
            os.close(fd)

    @contextmanager
    def _connection(self):
        _check_file(self.db)
        for suffix in ('-journal', '-wal', '-shm'):
            sidecar = Path(str(self.db) + suffix)
            try:
                _check_file(sidecar)
            except FileNotFoundError:
                pass
        conn = sqlite3.connect(self.db, timeout=5)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    @contextmanager
    def setup_lock(self):
        """Serialize account identity changes across both private stores."""
        directory = self.db.parent.parent
        fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    @contextmanager
    def credential_lock(self):
        # One short per-account lock for setup and token refresh only.
        path = self.db.parent / 'credentials.lock'
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            _check_file(path)
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)

    def settings(self):
        with self._connection() as conn:
            mode, capital = conn.execute('SELECT mode, capital_paise FROM preferences WHERE id=1').fetchone()
        return {'mode': mode, 'capital_paise': capital}

    def product_mode(self):
        with self._connection() as conn:
            return conn.execute('SELECT product_mode FROM preferences WHERE id=1').fetchone()[0]

    def selected_live_release(self):
        with self._connection() as conn:
            return conn.execute('SELECT live_selection FROM preferences WHERE id=1').fetchone()[0]

    def set_live_release(self, release):
        """Private preference only; the release and account gate must also authorize."""
        if release is not None and (not isinstance(release,str) or len(release) not in (40,64)
                or any(c not in '0123456789abcdef' for c in release)):
            raise ValueError('Invalid live release selection')
        with self._connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            conn.execute('UPDATE preferences SET live_selection=?,settings_generation=settings_generation+1 WHERE id=1 AND live_selection IS NOT ?',
                         (release,release))

    def configure(self, *, mode=None, capital_paise=None, credentials=None, product=None):
        if product is not None and product not in ('CNC','MTF'):
            raise ValueError('Invalid product mode')
        if mode is not None and mode not in MODES:
            raise ValueError('Invalid trading preference')
        if capital_paise is not None and (type(capital_paise) is not int or not 0 <= capital_paise <= 2**53-1):
            raise ValueError('Invalid allocated capital')
        ciphertext = None
        if credentials is not None:
            if not isinstance(credentials, bytes) or not 0 < len(credentials) <= 65536:
                raise ValueError('Invalid credential payload')
            ciphertext = self._cipher().encrypt(credentials)
        with self._connection() as conn:
            conn.execute('BEGIN IMMEDIATE')
            old_mode,old_capital,old_product=conn.execute('SELECT mode,capital_paise,product_mode FROM preferences WHERE id=1').fetchone()
            # Invalidate approvals on identity/route change, not token renewal.
            changed_identity=False
            if credentials is not None:
                row=conn.execute('SELECT ciphertext FROM secrets WHERE id=1').fetchone()
                def binding(raw):
                    try:
                        cfg=json.loads(raw)
                        if isinstance(cfg,dict):
                            return tuple(cfg.get(k) for k in ('client_id','route','proxy_username','proxy_password'))
                    except (ValueError,TypeError,UnicodeError):pass
                    return None
                previous=binding(self._cipher().decrypt(row[0])) if row else None
                changed_identity=previous!=binding(credentials)
                if changed_identity and conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='broker_orders'").fetchone():
                    if conn.execute("SELECT 1 FROM broker_orders b JOIN order_intents i ON b.user=i.user AND b.version=i.version WHERE i.state IN ('CLAIMED','UNKNOWN','ACK','PARTIAL','CANCEL_PENDING') LIMIT 1").fetchone():
                        raise ValueError('Resolve open orders before changing account route or identity')
            changed_mode=mode is not None and mode!=old_mode
            changed_product=product is not None and product!=old_product
            if changed_identity or changed_mode or changed_product:
                # A new account, route, product or execution mode needs a fresh opt-in.
                conn.execute('UPDATE preferences SET live_selection=NULL WHERE id=1')
            if changed_identity or changed_mode or (capital_paise is not None and capital_paise!=old_capital) or changed_product:
                conn.execute('UPDATE preferences SET settings_generation=settings_generation+1 WHERE id=1')
            if mode == 'Paused':
                conn.execute("UPDATE preferences SET resume_mode=CASE WHEN mode='Paused' THEN resume_mode ELSE mode END, mode='Paused' WHERE id=1")
            elif mode is not None:
                conn.execute('UPDATE preferences SET mode=?, resume_mode=? WHERE id=1', (mode, mode))
            if capital_paise is not None:
                conn.execute('UPDATE preferences SET capital_paise=? WHERE id=1', (capital_paise,))
            if product is not None:
                conn.execute('UPDATE preferences SET product_mode=? WHERE id=1',(product,))
            if ciphertext is not None:
                conn.execute('INSERT OR REPLACE INTO secrets VALUES (1, ?)', (ciphertext,))

    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError('Invalid trading preference')
        self.configure(mode=mode)

    def set_capital(self, paise):
        if type(paise) is not int:
            raise ValueError('Invalid capital')
        self.configure(capital_paise=paise)

    def set_pause(self, paused):
        if type(paused) is not bool:
            raise ValueError('Invalid pause setting')
        if paused:
            self.set_mode('Paused')
        else:
            with self._connection() as conn:
                conn.execute("UPDATE preferences SET mode=resume_mode, settings_generation=settings_generation+1 WHERE id=1 AND mode='Paused'")

    def _cipher(self):
        _check_file(self.key)
        return Fernet(self.key.read_bytes())

    def save_credentials(self, payload: bytes):
        if not isinstance(payload, bytes):
            raise ValueError('Invalid credential payload')
        self.configure(credentials=payload)

    def has_credentials(self):
        with self._connection() as conn:
            return conn.execute('SELECT 1 FROM secrets WHERE id=1').fetchone() is not None

    def load_credentials(self):
        """Internal broker use only; never exposed by HTTP."""
        with self._connection() as conn:
            row = conn.execute('SELECT ciphertext FROM secrets WHERE id=1').fetchone()
        return None if row is None else self._cipher().decrypt(row[0])
