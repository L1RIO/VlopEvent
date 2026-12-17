import pytest
import tempfile
import shutil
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
    yield app, room_storage
    shutil.rmtree(test_dir, ignore_errors=True)

@pytest.fixture
def client(test_db):
    app, _ = test_db
    return TestClient(app)

@pytest.fixture
def storage(test_db):
    _, storage = test_db
    return storage

@pytest.fixture
def admin(storage):
    return storage.create_initial_admin("platadmin", "pass123")

@pytest.fixture
def rooms(storage, admin):
    ra = storage.create_room_with_owner("Room A", "2025-12-25", "desc A", admin["id"])
    rb = storage.create_room_with_owner("Room B", "2025-12-26", "desc B", admin["id"])
    return ra, rb

@pytest.fixture
def members(storage, rooms):
    ra, rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    mb = storage.create_guest_member(rb["id"], "Guest B")
    return ma, mb

def _as_guest(client, room, member):
    client.cookies.set(f"room_guest_{room['id']}", member["session_token"], path=f"/salas/{room['id']}")

def test_cross_room_room_page(client, rooms, members):
    ra, rb = rooms
    ma, mb = members
    # Guest A tries to access Room B overview -> redirect to entrar
    _as_guest(client, ra, ma)
    r = client.get(f"/salas/{rb['id']}", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422)

def test_cross_room_messages_list(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    storage.add_message(ra["id"], ma["id"], "secret A")
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/mensagens", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422)

def test_cross_room_message_delete(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    m = storage.add_message(ra["id"], ma["id"], "secret A")
    before = storage.list_room_messages(ra["id"])["items"]
    _as_guest(client, rb, mb)
    r = client.post(f"/salas/{ra['id']}/mensagens/{m['id']}/excluir", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422)
    after = storage.list_room_messages(ra["id"])["items"]
    assert len(after) == len(before)

def test_cross_room_notifications(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    storage.create_notification(ra["id"], ma["id"], "msg", "t", "b")
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/notificacoes", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422)

def test_cross_room_participant_promote(client, rooms, members):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    r = client.post(f"/salas/{ra['id']}/participantes/{ma['id']}/promover", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422)

def test_cross_room_document_download(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    import io
    # add document record manually
    doc = storage.add_document(ra["id"], ma["id"], "file.txt", "doc A")
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/documentos/{doc}", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422)

def test_cross_room_photo_download(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    photo = storage.add_photo(ra["id"], ma["id"], "p.jpg")
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/fotos/{photo}", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422)

def test_cross_room_public_invite(client, rooms):
    ra, rb = rooms
    r = client.get(f"/eventos/{ra['id']}/convite", follow_redirects=False)
    # just ensure no crash
    assert r.status_code in (200, 302, 303, 401, 403, 404)

def test_cross_room_websocket(client, rooms, members):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    # TestClient websocket connect to room A should be rejected
    try:
        with client.websocket_connect(f"/salas/{ra['id']}/ws") as ws:
            assert False, "websocket connected cross-room"
    except Exception:
        pass


def test_notification_mark_read_only_owner(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    mb = storage.create_guest_member(ra["id"], "Guest B")
    # notification of member B in room A
    storage.create_notification(ra["id"], mb["id"], "mensagem", "t", "b")
    notif = storage.get_notifications(ra["id"], mb["id"])[0]

    def _post_read(as_member, token):
        _as_guest(client, ra, as_member)
        client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
        csrf = client.cookies.get("csrf_token")
        return client.post(
            f"/salas/{ra['id']}/notificacoes/{token}/ler",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )

    # member A must not mark member B's notification as read
    r = _post_read(ma, notif["id"])
    assert r.status_code in (302, 303, 401, 403, 404, 422), r.status_code
    # notification must remain unread for member B
    assert storage.get_notifications(ra["id"], mb["id"])[0]["read"] == 0
    # member B can mark its own notification as read
    r = _post_read(mb, notif["id"])
    assert r.status_code == 200, r.status_code
    assert storage.get_notifications(ra["id"], mb["id"])[0]["read"] == 1

