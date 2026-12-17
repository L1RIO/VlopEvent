import pytest
import tempfile
import shutil
import sqlite3
from pathlib import Path
from fastapi.testclient import TestClient

import sys
sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture(scope="function")
def test_db():
    test_dir = tempfile.mkdtemp()
    test_db_path = Path(test_dir) / "test_salas.sqlite3"
    test_uploads = Path(test_dir) / "test_uploads"
    import room_storage
    room_storage.DATA_DIRECTORY = Path(test_dir)
    room_storage.DATABASE_PATH = test_db_path
    room_storage.UPLOAD_DIRECTORY = test_uploads
    room_storage.initialize_storage()
    from main import app
    yield app, room_storage, test_db_path
    shutil.rmtree(test_dir, ignore_errors=True)


@pytest.fixture
def client(test_db):
    app, _, _ = test_db
    return TestClient(app)


@pytest.fixture
def storage(test_db):
    _, storage, _ = test_db
    return storage


@pytest.fixture
def room(storage):
    admin = storage.create_initial_admin("platadmin", "pass123")
    return storage.create_room_with_owner("Room A", "2025-12-25", "desc A", admin["id"])


def _as_owner(client, room):
    client.cookies.set("admin_session", room["session_token"], path="/")


def test_rotas_convite_digital_removidas(client, room):
    _as_owner(client, room)
    r = client.get(f"/salas/{room['id']}/convite-digital", follow_redirects=False)
    assert r.status_code == 404, r.status_code
    r = client.post(f"/salas/{room['id']}/convite-digital", follow_redirects=False)
    assert r.status_code == 404, r.status_code
    r = client.get(f"/salas/{room['id']}/convite-digital/imagem", follow_redirects=False)
    assert r.status_code == 404, r.status_code


def test_sidebar_sem_convite_digital(client, storage, room):
    member = storage.create_guest_member(room["id"], "Guest A")
    client.cookies.set(f"room_guest_{room['id']}", member["session_token"], path=f"/salas/{room['id']}")
    r = client.get(f"/salas/{room['id']}/evento", follow_redirects=False)
    assert r.status_code == 200, r.status_code
    assert "convite-digital" not in r.text
    assert "Convite Digital" not in r.text


def test_acesso_normal_preservado(client, room):
    r = client.get(f"/entrar/{room['id']}", follow_redirects=False)
    assert r.status_code == 200, r.status_code


def test_tabela_digital_nao_criada(test_db):
    _, storage, db_path = test_db
    assert not hasattr(storage, "get_digital_invite")
    assert not hasattr(storage, "save_digital_invite")
    conn = sqlite3.connect(db_path)
    try:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='digital_invites'"
        ).fetchone()
    finally:
        conn.close()
    assert row is None
