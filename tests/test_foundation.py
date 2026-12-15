import stat
from pathlib import Path
import pytest
from fastapi.testclient import TestClient
from executor.app import app
from executor.paths import initialize


def test_health():
    response = TestClient(app).get('/healthz')
    assert response.status_code == 200
    assert response.json() == {'service': 'trinity-executor', 'version': '0.1.0', 'status': 'ok', 'phase': '01'}


@pytest.mark.parametrize('path', ['/api/trinity-executor/setup', '/api/trinity-executor/approve', '/api/trinity-executor/status', '/orders', '/docs', '/openapi.json'])
def test_no_unimplemented_routes(path):
    client = TestClient(app)
    assert client.get(path).status_code == 404
    assert client.post(path, json={}).status_code == 404


def test_private_directories(tmp_path):
    root = tmp_path / 'executor'
    initialize(root, ("account-one", "account-two"))
    initialize(root, ("account-one", "account-two"))
    for path in (root, root/'users', root/'users'/'account-one', root/'users'/'account-two', root/'data', root/'keys', root/'backups'):
        assert path.is_dir()
        assert stat.S_IMODE(path.stat().st_mode) == 0o700
    assert not any(p.is_file() for p in root.rglob('*'))


def test_existing_permissions_not_changed(tmp_path):
    root = tmp_path / 'executor'
    root.mkdir(mode=0o755)
    root.chmod(0o755)
    with pytest.raises(PermissionError):
        initialize(root, ("account-one", "account-two"))
    assert stat.S_IMODE(root.stat().st_mode) == 0o755


def test_symlink_rejected(tmp_path):
    root = tmp_path / 'executor'
    root.mkdir(mode=0o700)
    other = tmp_path / 'other'
    other.mkdir(mode=0o700)
    (root/'users').symlink_to(other, target_is_directory=True)
    with pytest.raises(ValueError):
        initialize(root, ("account-one", "account-two"))
    assert not list(other.iterdir())


def test_wrong_root_rejected(tmp_path):
    with pytest.raises(ValueError):
        initialize(tmp_path/'v2', ('account-one',))
    assert not (tmp_path/'v2').exists()


@pytest.mark.parametrize("users", [(), ("../other",), ("same", "same"), ("a/b",), (".hidden",)])
def test_invalid_account_aliases(tmp_path, users):
    with pytest.raises(ValueError):
        initialize(tmp_path / "executor", users)
    assert not (tmp_path / "executor").exists()
