"""Phase 02: private settings and encrypted secrets; no broker or web routes."""
import os
import re
import sqlite3
import stat
from contextlib import contextmanager
from pathlib import Path

from cryptography.fernet import Fernet
from .paths import private_directory

MODES = ("Manual Approval", "Automatic", "Paused")


def _check_file(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("Expected a private regular file")
    if info.st_nlink != 1:
        raise PermissionError("Hard-linked private file")


def _create_once(path, data):
    # Publish only a complete file, even if two initializers run together.
    import tempfile
    fd, name = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(name, path)
        except FileExistsError:
            pass
    finally:
        os.unlink(name)
    _check_file(path)


class AccountStore:
    """Internal storage for a server-verified account alias, never a request parameter."""

    def __init__(self, root: Path, alias: str):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", alias):
            raise ValueError("Invalid account alias")
        root = root.expanduser().absolute()
        if root.name != "executor":
            raise ValueError("Invalid runtime root")
        directory = root / "users" / alias
        for path in (root, root / "users", directory):
            if not path.is_dir():
                raise FileNotFoundError("Account not provisioned")
            private_directory(path)
        self.db = directory / "executor.sqlite3"
        self.key = directory / "credentials.key"
        _create_once(self.db, b"")
        with self._connection() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS preferences (
                id INTEGER PRIMARY KEY CHECK(id=1),
                mode TEXT NOT NULL CHECK(mode IN ('Manual Approval','Automatic','Paused')),
                capital_paise INTEGER CHECK(capital_paise >= 0)
            )""")
            conn.execute("INSERT OR IGNORE INTO preferences VALUES (1, 'Manual Approval', NULL)")
            conn.execute("""CREATE TABLE IF NOT EXISTS secrets (
                id INTEGER PRIMARY KEY CHECK(id=1), ciphertext BLOB NOT NULL
            )""")
            if conn.execute("SELECT 1 FROM secrets WHERE id=1").fetchone():
                # Never silently generate a replacement key for existing secrets.
                _check_file(self.key)
            else:
                _create_once(self.key, Fernet.generate_key())

    @contextmanager
    def _connection(self):
        _check_file(self.db)
        conn = sqlite3.connect(self.db, timeout=5)
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def settings(self):
        with self._connection() as conn:
            mode, capital = conn.execute(
                "SELECT mode, capital_paise FROM preferences WHERE id=1"
            ).fetchone()
        return {"mode": mode, "capital_paise": capital}

    def set_mode(self, mode):
        if mode not in MODES:
            raise ValueError("Invalid trading preference")
        with self._connection() as conn:
            conn.execute("UPDATE preferences SET mode=? WHERE id=1", (mode,))

    def set_capital(self, paise):
        # Initial allocated capital only; actual equity will come from the existing ledger.
        if type(paise) is not int or not 0 <= paise <= 2**63 - 1:
            raise ValueError("Capital must be nonnegative integer paise")
        with self._connection() as conn:
            conn.execute("UPDATE preferences SET capital_paise=? WHERE id=1", (paise,))

    def _cipher(self):
        _check_file(self.key)
        return Fernet(self.key.read_bytes())

    def save_credentials(self, payload: bytes):
        if not isinstance(payload, bytes) or not payload or len(payload) > 65536:
            raise ValueError("Invalid credential payload")
        ciphertext = self._cipher().encrypt(payload)
        with self._connection() as conn:
            conn.execute("INSERT OR REPLACE INTO secrets VALUES (1, ?)", (ciphertext,))

    def has_credentials(self):
        with self._connection() as conn:
            return conn.execute("SELECT 1 FROM secrets WHERE id=1").fetchone() is not None

    def load_credentials(self):
        """Internal broker use only; never return plaintext from a web endpoint."""
        with self._connection() as conn:
            row = conn.execute("SELECT ciphertext FROM secrets WHERE id=1").fetchone()
        return None if row is None else self._cipher().decrypt(row[0])
