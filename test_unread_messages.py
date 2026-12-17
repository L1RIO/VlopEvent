import pytest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture(scope="function")
def test_db():
    import tempfile
    import shutil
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
    from fastapi.testclient import TestClient
    return TestClient(app)


@pytest.fixture
def storage(test_db):
    _, storage = test_db
    return storage


@pytest.fixture
def admin_user(storage):
    username = "testadmin"
    password = "testpassword123"
    admin = storage.create_initial_admin(username, password)
    return {"username": username, "password": password, "admin": admin}


@pytest.fixture
def room(storage, admin_user):
    admin = admin_user["admin"]
    room = storage.create_room_with_owner(
        "Test Event",
        "2025-12-25",
        "A test event description",
        admin["id"],
    )
    return room


def _login_guest(client, storage, room, nome="Usuario A"):
    client.get(f"/entrar/{room['id']}")
    csrf = client.cookies.get("csrf_token", "")
    resp = client.post("/confirmar-acesso", data={
        "usuario": nome,
        "codigo": room["access_code"],
        "room_id": room["id"],
        "csrf_token": csrf,
    }, follow_redirects=False)
    assert resp.status_code == 303
    return client


def _csrf(client, path="/"):
    client.get(path)
    return client.cookies.get("csrf_token", "")


class TestUnreadMessagesStorage:
    def test_author_message_not_unread_for_author(self, storage, room):
        admin = None
        with storage.get_connection() as conn:
            admin = conn.execute("SELECT id FROM admin_users LIMIT 1").fetchone()
        # create owner member
        member = storage.create_guest_member(room["id"], "Autor")
        storage.add_message(room["id"], member["id"], "Ola do autor")
        # Author count = 0 (read entry created at send time)
        assert storage.count_unread_messages(room["id"], member["id"]) == 0
        # Another member has 1 unread
        outro = storage.create_guest_member(room["id"], "Outro")
        assert storage.count_unread_messages(room["id"], outro["id"]) == 1

    def test_mark_all_messages_read_zeros_count(self, storage, room):
        autor = storage.create_guest_member(room["id"], "Autor")
        leitor = storage.create_guest_member(room["id"], "Leitor")
        storage.add_message(room["id"], autor["id"], "msg 1")
        storage.add_message(room["id"], autor["id"], "msg 2")
        assert storage.count_unread_messages(room["id"], leitor["id"]) == 2
        storage.mark_all_messages_read(room["id"], leitor["id"])
        assert storage.count_unread_messages(room["id"], leitor["id"]) == 0

    def test_new_messages_recounted_after_read(self, storage, room):
        autor = storage.create_guest_member(room["id"], "Autor")
        leitor = storage.create_guest_member(room["id"], "Leitor")
        storage.add_message(room["id"], autor["id"], "msg 1")
        storage.mark_all_messages_read(room["id"], leitor["id"])
        assert storage.count_unread_messages(room["id"], leitor["id"]) == 0
        storage.add_message(room["id"], autor["id"], "msg 2")
        assert storage.count_unread_messages(room["id"], leitor["id"]) == 1


class TestUnreadMessagesEndpoints:
    def test_count_endpoint_requires_auth(self, client, room):
        response = client.get(f"/salas/{room['id']}/mensagens/nao-lidas/count", follow_redirects=False)
        assert response.status_code in (303, 401)

    def test_count_endpoint_returns_unread(self, client, storage, room):
        _login_guest(client, storage, room, nome="Leitor")
        autor = storage.create_guest_member(room["id"], "Autor")
        storage.add_message(room["id"], autor["id"], "mensagem nao lida")
        session_token = client.cookies.get(f"room_guest_{room['id']}")
        member = storage.get_member(room["id"], session_token)
        response = client.get(f"/salas/{room['id']}/mensagens/nao-lidas/count")
        assert response.status_code == 200
        assert response.json()["unread"] == 1

    def test_count_zero_after_opening_messages_page(self, client, storage, room):
        _login_guest(client, storage, room, nome="Leitor")
        autor = storage.create_guest_member(room["id"], "Autor")
        storage.add_message(room["id"], autor["id"], "mensagem nao lida")
        # Leitor is already logged in; opening mensagens marks all read
        response = client.get(f"/salas/{room['id']}/mensagens")
        assert response.status_code == 200
        count = client.get(f"/salas/{room['id']}/mensagens/nao-lidas/count")
        assert count.json()["unread"] == 0


class TestMessageNotifications:
    def test_new_message_creates_notification_for_other_member(
        self, client, storage, room
    ):
        app = client.app
        from fastapi.testclient import TestClient

        # Leitor client (verifica notificacoes)
        leitor_client = _login_guest(TestClient(app), storage, room, nome="Leitor")
        leitor_session = leitor_client.cookies.get(f"room_guest_{room['id']}")
        leitor = storage.get_member(room["id"], leitor_session)

        # Autor client (envia mensagem)
        autor_client = _login_guest(TestClient(app), storage, room, nome="Autor")
        autor_session = autor_client.cookies.get(f"room_guest_{room['id']}")
        autor = storage.get_member(room["id"], autor_session)

        csrf = autor_client.cookies.get("csrf_token", "")
        autor_client.post(
            f"/salas/{room['id']}/mensagens",
            data={"texto": "nova mensagem", "csrf_token": csrf},
            follow_redirects=False,
        )

        notifications = storage.get_notifications(room["id"], leitor["id"])
        assert len(notifications) == 1
        assert notifications[0]["type"] == "mensagem"
        assert notifications[0]["read"] == 0

    def test_sender_does_not_get_own_message_notification(
        self, client, storage, room
    ):
        app = client.app
        from fastapi.testclient import TestClient

        autor_client = _login_guest(TestClient(app), storage, room, nome="Autor")
        autor_session = autor_client.cookies.get(f"room_guest_{room['id']}")
        autor = storage.get_member(room["id"], autor_session)

        csrf = autor_client.cookies.get("csrf_token", "")
        autor_client.post(
            f"/salas/{room['id']}/mensagens",
            data={"texto": "nova mensagem", "csrf_token": csrf},
            follow_redirects=False,
        )

        notifications = storage.get_notifications(room["id"], autor["id"])
        assert notifications == []

