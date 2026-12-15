import sqlite3
import pytest
from cryptography.fernet import InvalidToken
from executor.paths import initialize
from executor.account_store import AccountStore


@pytest.fixture
def stores(tmp_path):
    root = tmp_path / "executor"
    initialize(root, ("account-one", "account-two"))
    return root, AccountStore(root, "account-one"), AccountStore(root, "account-two")


def test_defaults_and_independent_settings(stores):
    root, one, two = stores
    assert one.settings() == {"mode": "Manual Approval", "capital_paise": None}
    one.set_mode("Automatic")
    one.set_capital(12345)
    assert two.settings() == {"mode": "Manual Approval", "capital_paise": None}
    assert AccountStore(root, "account-one").settings() == {
        "mode": "Automatic", "capital_paise": 12345}
    one.set_mode("Paused")
    assert one.settings()["mode"] == "Paused"


def test_secrets_encrypted_and_separate(stores):
    root, one, two = stores
    payload = b"example-secret-for-unit-test"
    assert not one.has_credentials()
    one.save_credentials(payload)
    assert one.has_credentials() and not two.has_credentials()
    assert AccountStore(root, "account-one").load_credentials() == payload
    assert two.load_credentials() is None
    assert payload not in one.db.read_bytes()
    assert one.key.read_bytes() != two.key.read_bytes()
    with sqlite3.connect(one.db) as conn:
        ciphertext = conn.execute("SELECT ciphertext FROM secrets").fetchone()[0]
    with pytest.raises(InvalidToken):
        two._cipher().decrypt(ciphertext)


@pytest.mark.parametrize("value", [-1, 1.5, True, 2**63, "12"])
def test_reject_invalid_capital(stores, value):
    with pytest.raises(ValueError):
        stores[1].set_capital(value)


@pytest.mark.parametrize("value", ["DRY_RUN", "MTF", "", None])
def test_reject_invalid_mode(stores, value):
    with pytest.raises(ValueError):
        stores[1].set_mode(value)


def test_unknown_account_and_path_traversal(stores):
    root, _, _ = stores
    with pytest.raises(FileNotFoundError):
        AccountStore(root, "unknown")
    with pytest.raises(ValueError):
        AccountStore(root, "../account-two")


def test_permissions_and_symlinks(stores):
    root, one, two = stores
    for path in (one.db, one.key, two.db, two.key):
        assert path.stat().st_mode & 0o077 == 0
    one.key.unlink()
    one.key.symlink_to(two.key)
    with pytest.raises(PermissionError):
        AccountStore(root, "account-one")


def test_missing_key_is_not_replaced(stores):
    root, one, _ = stores
    one.save_credentials(b"test-secret")
    one.key.unlink()
    with pytest.raises(FileNotFoundError):
        AccountStore(root, "account-one")
    assert not one.key.exists()
