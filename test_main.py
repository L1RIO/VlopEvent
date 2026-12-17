import pytest
import tempfile
import shutil
from pathlib import Path

from fastapi.testclient import TestClient

import sys
sys.path.insert(0, str(Path(__file__).parent))


@pytest.fixture(scope="function")
def test_db():
    """Create a fresh test database for each test function."""
    test_dir = tempfile.mkdtemp()
    test_db_path = Path(test_dir) / "test_salas.sqlite3"
    test_uploads = Path(test_dir) / "test_uploads"

    # Import and monkey-patch room_storage BEFORE importing main
    import room_storage
    room_storage.DATA_DIRECTORY = Path(test_dir)
    room_storage.DATABASE_PATH = test_db_path
    room_storage.UPLOAD_DIRECTORY = test_uploads

    room_storage.initialize_storage()

    # Now import main (which uses room_storage)
    from main import app

    yield app, room_storage

    # Cleanup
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
def admin_user(storage):
    """Create an initial admin user and return credentials."""
    username = "testadmin"
    password = "testpassword123"
    admin = storage.create_initial_admin(username, password)
    return {"username": username, "password": password, "admin": admin}


@pytest.fixture
def room(storage, admin_user):
    """Create a test room."""
    admin = admin_user["admin"]
    room = storage.create_room_with_owner(
        "Test Event",
        "2025-12-25",
        "A test event description",
        admin["id"]
    )
    return room


@pytest.fixture
def guest_member(storage, room):
    """Create a guest member in the room."""
    member = storage.create_guest_member(room["id"], "Test Guest")
    return member


class TestAdminAuth:
    def test_create_initial_admin(self, storage, admin_user):
        assert admin_user["admin"] is not None
        assert admin_user["admin"]["username"] == "testadmin"
        assert admin_user["admin"]["is_platform_owner"] is True

    def test_duplicate_admin_creation_fails(self, storage, admin_user):
        with pytest.raises(ValueError):
            storage.create_initial_admin("another", "password123")

    def test_authenticate_admin_success(self, storage, admin_user):
        admin = storage.authenticate_admin("testadmin", "testpassword123")
        assert admin is not None
        assert admin["username"] == "testadmin"
        assert admin["is_platform_owner"] is True

    def test_authenticate_admin_wrong_password(self, storage, admin_user):
        admin = storage.authenticate_admin("testadmin", "wrongpassword")
        assert admin is None

    def test_authenticate_admin_nonexistent(self, storage, admin_user):
        admin = storage.authenticate_admin("nonexistent", "password123")
        assert admin is None

    def test_admin_session_creation(self, storage, admin_user):
        session_token = storage.create_admin_session(admin_user["admin"]["id"])
        assert session_token is not None
        assert len(session_token) > 0

    def test_get_admin_by_session(self, storage, admin_user):
        session_token = storage.create_admin_session(admin_user["admin"]["id"])
        admin = storage.get_admin_by_session(session_token)
        assert admin is not None
        assert admin["id"] == admin_user["admin"]["id"]

    def test_get_admin_by_invalid_session(self, storage, admin_user):
        admin = storage.get_admin_by_session("invalid_token")
        assert admin is None

    def test_delete_admin_session(self, storage, admin_user):
        session_token = storage.create_admin_session(admin_user["admin"]["id"])
        storage.delete_admin_session(session_token)
        admin = storage.get_admin_by_session(session_token)
        assert admin is None


class TestRoomManagement:
    def test_create_room_with_owner(self, storage, admin_user):
        admin = admin_user["admin"]
        room = storage.create_room_with_owner(
            "My Wedding",
            "2025-06-15",
            "Our special day",
            admin["id"]
        )
        assert room is not None
        assert room["name"] == "My Wedding"
        assert room["event_date"] == "2025-06-15"
        assert room["description"] == "Our special day"
        assert len(room["access_code"]) == 12
        assert room["owner_id"] is not None

    def test_get_room(self, storage, room):
        retrieved = storage.get_room(room["id"])
        assert retrieved is not None
        assert retrieved["id"] == room["id"]
        assert retrieved["name"] == room["name"]

    def test_get_room_by_code(self, storage, room):
        retrieved = storage.get_room_by_code(room["access_code"])
        assert retrieved is not None
        assert retrieved["id"] == room["id"]

    def test_get_nonexistent_room(self, storage):
        retrieved = storage.get_room("nonexistent_id")
        assert retrieved is None

    def test_update_room_details(self, storage, room):
        storage.update_room_details(room["id"], "Updated Name", "2025-07-01", "Updated description")
        updated = storage.get_room(room["id"])
        assert updated["name"] == "Updated Name"
        assert updated["event_date"] == "2025-07-01"
        assert updated["description"] == "Updated description"

    def test_list_rooms_for_admin(self, storage, admin_user, room):
        rooms = storage.list_rooms_for_admin(admin_user["admin"]["id"])
        assert len(rooms) >= 1
        assert any(r["id"] == room["id"] for r in rooms)


class TestMemberManagement:
    def test_create_guest_member(self, storage, room):
        member = storage.create_guest_member(room["id"], "John Doe")
        assert member is not None
        assert member["id"] is not None
        assert member["session_token"] is not None

    def test_get_member(self, storage, room, guest_member):
        member = storage.get_member(room["id"], guest_member["session_token"])
        assert member is not None
        assert member["id"] == guest_member["id"]
        assert member["display_name"] == "Test Guest"
        assert member["role"] == "guest"

    def test_get_member_invalid_token(self, storage, room):
        member = storage.get_member(room["id"], "invalid_token")
        assert member is None

    def test_list_room_members(self, storage, room, guest_member):
        members = storage.list_room_members(room["id"])
        assert members["total"] >= 2  # owner + guest
        roles = [m["role"] for m in members["items"]]
        assert "owner" in roles
        assert "guest" in roles

    def test_set_member_helper_promote(self, storage, room, guest_member):
        # First promote to admin via helper
        with storage.get_connection() as conn:
            conn.execute(
                "UPDATE members SET is_helper = 1 WHERE id = ?",
                (guest_member["id"],)
            )
        result = storage.set_member_helper(room["id"], guest_member["id"], False)
        assert result is True
        members = storage.list_room_members(room["id"])
        guest = next(m for m in members["items"] if m["id"] == guest_member["id"])
        assert guest["role"] == "guest"
        assert guest["has_admin_account"] == 0

    def test_remove_guest_member(self, storage, room, guest_member):
        removed = storage.remove_guest_member(room["id"], guest_member["id"])
        assert removed is not None
        members = storage.list_room_members(room["id"])
        assert not any(m["id"] == guest_member["id"] for m in members["items"])

    def test_cannot_remove_owner(self, storage, room):
        members = storage.list_room_members(room["id"])
        owner = next(m for m in members["items"] if m["role"] == "owner")
        removed = storage.remove_guest_member(room["id"], owner["id"])
        assert removed is None


class TestMessages:
    def test_add_message(self, storage, room, guest_member):
        message = storage.add_message(room["id"], guest_member["id"], "Hello, world!")
        assert message is not None
        assert message["body"] == "Hello, world!"
        assert message["member_id"] == guest_member["id"]

    def test_list_room_messages(self, storage, room, guest_member):
        storage.add_message(room["id"], guest_member["id"], "First message")
        storage.add_message(room["id"], guest_member["id"], "Second message")
        messages = storage.list_room_messages(room["id"])
        assert messages["total"] >= 2
        assert messages["items"][0]["body"] == "Second message"  # DESC order
        assert messages["items"][1]["body"] == "First message"

    def test_delete_message(self, storage, room, guest_member):
        message = storage.add_message(room["id"], guest_member["id"], "To be deleted")
        result = storage.delete_message(room["id"], message["id"])
        assert result is True
        messages = storage.list_room_messages(room["id"])
        assert not any(m["id"] == message["id"] for m in messages["items"])

    def test_delete_nonexistent_message(self, storage, room):
        result = storage.delete_message(room["id"], "nonexistent_id")
        assert result is False


class TestDocuments:
    def test_add_document(self, storage, room, guest_member):
        doc_id = storage.add_document(room["id"], guest_member["id"], "test.pdf", "Test Document")
        assert doc_id is not None

    def test_list_room_documents(self, storage, room, guest_member):
        storage.add_document(room["id"], guest_member["id"], "doc1.pdf", "Document 1")
        storage.add_document(room["id"], guest_member["id"], "doc2.pdf", "Document 2")
        documents = storage.list_room_documents(room["id"])
        assert documents["total"] >= 2
        assert documents["items"][0]["display_name"] == "Document 2"  # DESC order
        assert documents["items"][1]["display_name"] == "Document 1"

    def test_get_document(self, storage, room, guest_member):
        doc_id = storage.add_document(room["id"], guest_member["id"], "test.pdf", "Test Document")
        document = storage.get_document(room["id"], doc_id)
        assert document is not None
        assert document["filename"] == "test.pdf"
        assert document["display_name"] == "Test Document"

    def test_delete_document(self, storage, room, guest_member):
        doc_id = storage.add_document(room["id"], guest_member["id"], "test.pdf", "Test Document")
        filename = storage.delete_document(room["id"], doc_id)
        assert filename == "test.pdf"
        document = storage.get_document(room["id"], doc_id)
        assert document is None


class TestPhotos:
    def test_add_photo(self, storage, room, guest_member):
        photo_id = storage.add_photo(room["id"], guest_member["id"], "photo.jpg")
        assert photo_id is not None

    def test_list_room_photos(self, storage, room, guest_member):
        storage.add_photo(room["id"], guest_member["id"], "photo1.jpg")
        storage.add_photo(room["id"], guest_member["id"], "photo2.jpg")
        photos = storage.list_room_photos(room["id"])
        assert photos["total"] >= 2
        assert photos["items"][0]["filename"] == "photo2.jpg"  # DESC order
        assert photos["items"][1]["filename"] == "photo1.jpg"

    def test_get_photo(self, storage, room, guest_member):
        photo_id = storage.add_photo(room["id"], guest_member["id"], "test.jpg")
        photo = storage.get_photo(room["id"], photo_id)
        assert photo is not None
        assert photo["filename"] == "test.jpg"

    def test_delete_photo(self, storage, room, guest_member):
        photo_id = storage.add_photo(room["id"], guest_member["id"], "test.jpg")
        filename = storage.delete_photo(room["id"], photo_id)
        assert filename == "test.jpg"
        photo = storage.get_photo(room["id"], photo_id)
        assert photo is None


class TestAvatar:
    def test_update_member_avatar(self, storage, room, guest_member):
        old_filename = storage.update_member_avatar(room["id"], guest_member["id"], "avatar.jpg")
        assert old_filename is None  # No previous avatar

        new_filename = storage.update_member_avatar(room["id"], guest_member["id"], "new_avatar.jpg")
        assert new_filename == "avatar.jpg"

    def test_get_member_avatar(self, storage, room, guest_member):
        storage.update_member_avatar(room["id"], guest_member["id"], "avatar.jpg")
        filename = storage.get_member_avatar(room["id"], guest_member["id"])
        assert filename == "avatar.jpg"


class TestAdminActivation:
    def test_create_admin_activation(self, storage, room, guest_member):
        activation = storage.create_admin_activation(room["id"], guest_member["id"])
        assert activation is not None
        assert activation["id"] is not None
        assert len(activation["code"]) == 10

    def test_get_admin_activation(self, storage, room, guest_member):
        activation = storage.create_admin_activation(room["id"], guest_member["id"])
        retrieved = storage.get_admin_activation(activation["id"])
        assert retrieved is not None
        assert retrieved["id"] == activation["id"]
        assert retrieved["room_id"] == room["id"]
        assert retrieved["display_name"] == guest_member["display_name"]

    def test_complete_admin_activation(self, storage, room, guest_member):
        activation = storage.create_admin_activation(room["id"], guest_member["id"])
        result = storage.complete_admin_activation(
            activation["id"],
            activation["code"],
            "newadmin",
            "newpassword123"
        )
        assert result is not None
        assert "admin" in result
        assert "room_id" in result
        assert "session_token" in result
        assert result["admin"]["username"] == "newadmin"

    def test_complete_admin_activation_wrong_code(self, storage, room, guest_member):
        activation = storage.create_admin_activation(room["id"], guest_member["id"])
        with pytest.raises(ValueError, match="código de ativação está incorreto"):
            storage.complete_admin_activation(
                activation["id"],
                "WRONGCODE",
                "newadmin",
                "newpassword123"
            )

    def test_complete_admin_activation_duplicate_username(self, storage, room, guest_member):
        activation = storage.create_admin_activation(room["id"], guest_member["id"])
        storage.complete_admin_activation(
            activation["id"],
            activation["code"],
            "newadmin",
            "newpassword123"
        )
        # Create another activation
        member2 = storage.create_guest_member(room["id"], "Another Guest")
        activation2 = storage.create_admin_activation(room["id"], member2["id"])
        with pytest.raises(ValueError, match="nome de usuário já está em uso"):
            storage.complete_admin_activation(
                activation2["id"],
                activation2["code"],
                "newadmin",
                "newpassword123"
            )


class TestWebEndpoints:
    def test_landing_page(self, client):
        response = client.get("/")
        assert response.status_code == 200
        assert "Gestão de Eventos" in response.text

    def test_room_access_flow(self, client, storage, room):
        # Access room login page
        response = client.get(f"/entrar/{room['id']}")
        assert response.status_code == 200

        # Confirm access
        csrf_token = client.cookies.get("csrf_token", "")
        response = client.post("/confirmar-acesso", data={
            "usuario": "Test User",
            "codigo": room["access_code"],
            "room_id": room["id"],
            "csrf_token": csrf_token
        }, follow_redirects=False)
        assert response.status_code == 303
        assert f"/salas/{room['id']}" in response.headers.get("location", "")

    def test_room_pages_require_auth(self, client, room):
        pages = [
            f"/salas/{room['id']}/evento",
            f"/salas/{room['id']}/convidados",
            f"/salas/{room['id']}/memorias",
            f"/salas/{room['id']}/mensagens",
            f"/salas/{room['id']}/documentos",
            f"/salas/{room['id']}/configuracoes",
            f"/salas/{room['id']}/perfil",
            f"/salas/{room['id']}/localizacao",
        ]
        for page in pages:
            response = client.get(page, follow_redirects=False)
            # Should redirect to login
            assert response.status_code in (303, 401)


class TestLocationStorage:
    def test_set_and_get_room_location(self, storage, room):
        loc = storage.set_room_location(
            room["id"], "Rua das Flores, 123", -23.5505, -46.6333
        )
        assert loc is not None
        assert loc["address"] == "Rua das Flores, 123"
        assert loc["latitude"] == -23.5505
        assert loc["longitude"] == -46.6333

        retrieved = storage.get_room_location(room["id"])
        assert retrieved is not None
        assert retrieved["address"] == "Rua das Flores, 123"

    def test_update_room_location(self, storage, room):
        storage.set_room_location(room["id"], "End A", -1.0, -2.0)
        storage.set_room_location(room["id"], "End B", -3.0, -4.0)
        loc = storage.get_room_location(room["id"])
        assert loc["address"] == "End B"
        assert loc["latitude"] == -3.0
        assert loc["longitude"] == -4.0

    def test_delete_room_location(self, storage, room):
        storage.set_room_location(room["id"], "End A", -1.0, -2.0)
        storage.delete_room_location(room["id"])
        assert storage.get_room_location(room["id"]) is None

    def test_location_permissions_defaults(self, storage, room):
        perms = storage.get_location_permissions(room["id"])
        assert perms["evento"] == "todos"
        assert perms["equipe"] == "equipe"
        assert perms["convidados"] == "equipe"

    def test_set_location_permission(self, storage, room):
        storage.set_location_permission(room["id"], "evento", "dono")
        perms = storage.get_location_permissions(room["id"])
        assert perms["evento"] == "dono"
        assert perms["equipe"] == "equipe"

    def test_set_invalid_permission_raises(self, storage, room):
        with pytest.raises(ValueError):
            storage.set_location_permission(room["id"], "evento", "invalido")
        with pytest.raises(ValueError):
            storage.set_location_permission(room["id"], "invalida", "todos")

    def test_member_location_share_pause_stop(self, storage, room, guest_member):
        mid = guest_member["id"]
        loc = storage.set_member_location(
            room["id"], mid, True, False, -23.5505, -46.6333, 10.0
        )
        assert loc["sharing_enabled"] == 1
        assert loc["sharing_paused"] == 0
        assert loc["latitude"] == -23.5505
        assert loc["longitude"] == -46.6333
        assert loc["started_at"] is not None
        assert loc["expires_at"] is not None

        paused = storage.set_member_location(room["id"], mid, True, True)
        assert paused["sharing_paused"] == 1

        stopped = storage.stop_member_location(room["id"], mid)
        assert stopped["sharing_enabled"] == 0
        assert stopped["sharing_paused"] == 0
        assert stopped["latitude"] is None
        assert stopped["longitude"] is None
        assert stopped["expires_at"] is None

    def test_member_location_invalid_coords(self, storage, room, guest_member):
        with pytest.raises(ValueError):
            storage.set_member_location(
                room["id"], guest_member["id"], True, False, 200.0, -46.0
            )

    def test_get_viewable_locations_isolation(self, storage, room):
        # Two different rooms, members should not leak across rooms
        with storage.get_connection() as conn:
            admin_row = conn.execute(
                "SELECT id FROM admin_users LIMIT 1"
            ).fetchone()
            admin_id = admin_row["id"]
        room2 = storage.create_room_with_owner("Outra Sala", "2025-12-01", "desc", admin_id)
        m1 = storage.create_guest_member(room["id"], "Membro Sala 1")
        m2 = storage.create_guest_member(room2["id"], "Membro Sala 2")

        storage.set_member_location(room["id"], m1["id"], True, False, -23.5505, -46.6333)
        storage.set_member_location(room2["id"], m2["id"], True, False, -22.9, -43.2)

        visiveis = storage.get_viewable_locations(room["id"], m1["id"])
        ids = [v["member_id"] for v in visiveis]
        assert m1["id"] in ids
        assert m2["id"] not in ids


class TestLocationEndpoints:
    def _login_guest(self, client, room, storage, nome="Usuario Teste"):
        # Acessa a página de login para definir o cookie CSRF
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

    def test_localizacao_page_requires_auth(self, client, room):
        response = client.get(f"/salas/{room['id']}/localizacao", follow_redirects=False)
        assert response.status_code in (303, 401)

    def test_api_posicoes_requires_auth(self, client, room):
        response = client.get(f"/salas/{room['id']}/localizacao/api/posicoes", follow_redirects=False)
        assert response.status_code in (303, 401)

    def test_definir_localizacao_requires_manager(self, client, storage, room, guest_member):
        self._login_guest(client, room, storage)
        csrf = client.cookies.get("csrf_token", "")
        response = client.post(
            f"/salas/{room['id']}/localizacao/definir",
            data={"endereco": "X", "latitude": "-1", "longitude": "-2", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert response.status_code in (303, 403)

    def test_compartilhar_localizacao_flow(self, client, storage, room, guest_member):
        self._login_guest(client, room, storage)
        # O login cria um novo membro via sessão; recupera o membro pelo cookie
        session_token = client.cookies.get(f"room_guest_{room['id']}")
        member = storage.get_member(room["id"], session_token)
        assert member is not None

        csrf = client.cookies.get("csrf_token", "")
        response = client.post(
            f"/salas/{room['id']}/localizacao/compartilhar",
            data={
                "acao": "iniciar",
                "latitude": "-23.5505",
                "longitude": "-46.6333",
                "precisao": "10",
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert response.status_code in (303, 403)

        loc = storage.get_member_location(room["id"], member["id"])
        assert loc is not None
        assert loc["sharing_enabled"] == 1
        assert loc["latitude"] == -23.5505

        # Encerrar
        response = client.post(
            f"/salas/{room['id']}/localizacao/compartilhar",
            data={"acao": "encerrar", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert response.status_code in (303, 403)
        loc = storage.get_member_location(room["id"], member["id"])
        assert loc["sharing_enabled"] == 0


class TestOrganizerAccountFlow:
    """Cadastro da organizadora, criação da sala, login e isolamento de acesso."""

    def _create_room_with_admin(self, storage, username="maria", password="senha-forte-123"):
        return storage.create_event_room(
            "Meu Casamento",
            "Casamento",
            "2025-12-25",
            "Detalhes do evento",
            "Maria Silva",
            "privada",
            None,
            admin_username=username,
            admin_password=password,
        )

    def test_create_event_room_creates_admin_account(self, storage):
        room = self._create_room_with_admin(storage)
        assert room["admin"] is not None
        assert room["admin"]["username"] == "maria"

        admin = storage.authenticate_admin("maria", "senha-forte-123")
        assert admin is not None
        assert admin["username"] == "maria"
        assert admin["is_platform_owner"] is False

    def test_room_is_linked_to_organizer(self, storage):
        room = self._create_room_with_admin(storage)
        admin = storage.authenticate_admin("maria", "senha-forte-123")

        rooms = storage.list_rooms_for_admin(admin["id"])
        assert any(r["id"] == room["id"] and r["role"] == "owner" for r in rooms)

        member = storage.get_room_member_for_admin(room["id"], admin["id"])
        assert member is not None
        assert member["role"] == "owner"

    def test_login_wrong_password_fails(self, storage):
        self._create_room_with_admin(storage)
        assert storage.authenticate_admin("maria", "senha-errada") is None

    def test_duplicate_admin_username_rejected(self, storage):
        self._create_room_with_admin(storage, username="maria")
        with pytest.raises(ValueError, match="já está em uso"):
            self._create_room_with_admin(storage, username="maria")

    def test_admin_password_not_stored_in_plain_text(self, storage):
        self._create_room_with_admin(storage, password="senha-forte-123")
        with storage.get_connection() as conn:
            row = conn.execute(
                "SELECT password_hash, password_salt FROM admin_users WHERE username = 'maria'"
            ).fetchone()
        assert row is not None
        assert "senha-forte-123" not in row["password_hash"]
        assert row["password_salt"]

    def test_guest_password_differs_from_admin_password(self, storage):
        room = storage.create_event_room(
            "Festa",
            "Aniversário",
            None,
            "",
            "Ana",
            "privada",
            "senha-convidados",
            admin_username="ana",
            admin_password="senha-admin-123",
        )
        # Senha de convidados funciona para o acesso; senha admin não é a de convidados.
        assert storage.validate_room_access(room["id"], "CODIGOINVALIDO", "senha-convidados") is not None
        assert storage.validate_room_access(room["id"], "CODIGOINVALIDO", "senha-admin-123") is None
        # A senha administrativa autentica o login, não o acesso de convidado.
        assert storage.authenticate_admin("ana", "senha-admin-123") is not None

    def test_persistence_across_connections(self, storage):
        room = self._create_room_with_admin(storage)
        # Reabre a conexão (dados persistidos no SQLite).
        with storage.get_connection() as conn:
            row = conn.execute("SELECT id FROM rooms WHERE id = ?", (room["id"],)).fetchone()
        assert row is not None
        assert storage.authenticate_admin("maria", "senha-forte-123") is not None


class TestOrganizerEndpoints:
    def _csrf(self, client, path="/gerar-sala"):
        client.get(path)
        return client.cookies.get("csrf_token", "")

    def test_create_event_and_login_flow(self, client, storage):
        csrf = self._csrf(client)
        response = client.post(
            "/eventos",
            data={
                "nome": "Meu Casamento",
                "tipo_evento": "Casamento",
                "data_evento": "2025-12-25",
                "descricao": "Detalhes",
                "responsavel": "Maria Silva",
                "privacidade": "privada",
                "senha": "",
                "admin_usuario": "maria",
                "admin_senha": "senha-forte-123",
                "admin_confirmar_senha": "senha-forte-123",
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert "/convite" in response.headers["location"]
        # Conta administrativa foi criada e a sessão de admin foi definida.
        assert client.cookies.get("admin_session")
        admin = storage.authenticate_admin("maria", "senha-forte-123")
        assert admin is not None

        # A organizadora consegue abrir o painel administrativo da própria sala.
        room_id = response.headers["location"].split("/eventos/")[1].split("/")[0]
        page = client.get(f"/salas/{room_id}/evento")
        assert page.status_code == 200

    def test_login_with_correct_credentials(self, client, storage):
        self._create_room_with_admin(storage)
        csrf = self._csrf(client, "/login")
        response = client.post(
            "/login",
            data={"usuario": "maria", "senha": "senha-forte-123", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/inicio"
        assert client.cookies.get("admin_session")

    def test_login_with_wrong_password(self, client, storage):
        self._create_room_with_admin(storage)
        csrf = self._csrf(client, "/login")
        response = client.post(
            "/login",
            data={"usuario": "maria", "senha": "errada", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert response.status_code == 400
        assert "inválidos" in response.text

    def test_admin_cannot_open_others_room(self, client, storage):
        room_a = self._create_room_with_admin(storage, username="maria")
        room_b = storage.create_event_room(
            "Festa de Outra Pessoa", "Outros", None, "", "Outra", "privada", None,
            admin_username="outra", admin_password="outra-senha-123",
        )
        # Login como maria.
        csrf = self._csrf(client, "/login")
        client.post(
            "/login",
            data={"usuario": "maria", "senha": "senha-forte-123", "csrf_token": csrf},
            follow_redirects=False,
        )
        # Não consegue abrir a sala de outra pessoa (redireciona para entrada).
        response = client.get(f"/salas/{room_b['id']}/evento", follow_redirects=False)
        assert response.status_code == 303
        assert f"/entrar/{room_b['id']}" in response.headers["location"]
        # Mas abre a própria sala.
        own = client.get(f"/salas/{room_a['id']}/evento", follow_redirects=False)
        assert own.status_code == 200

    def test_guest_entry_by_code_still_works(self, client, storage):
        room = self._create_room_with_admin(storage)
        csrf = self._csrf(client, f"/entrar/{room['id']}")
        response = client.post(
            "/confirmar-acesso",
            data={
                "usuario": "Convidado",
                "codigo": room["access_code"],
                "room_id": room["id"],
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert f"/salas/{room['id']}" in response.headers["location"]

    def _create_room_with_admin(self, storage, username="maria", password="senha-forte-123"):
        return storage.create_event_room(
            "Meu Casamento", "Casamento", "2025-12-25", "Detalhes",
            "Maria Silva", "privada", None,
            admin_username=username, admin_password=password,
        )


class TestNewRoutes:
    """Cobre as rotas que faltavam para o sistema funcionar de ponta a ponta."""

    def _csrf(self, client, path="/"):
        client.get(path)
        return client.cookies.get("csrf_token", "")

    def _create_platform_owner(self, storage, username="dono", password="senha-forte-123-dono"):
        return storage.create_initial_admin(username, password)

    def _login(self, client, username, password):
        csrf = self._csrf(client, "/login")
        resp = client.post(
            "/login",
            data={"usuario": username, "senha": password, "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert resp.headers["location"] == "/inicio"
        assert client.cookies.get("admin_session")
        return client

    def test_landing_page(self, client):
        response = client.get("/", follow_redirects=False)
        assert response.status_code == 200
        assert "Gestão de Eventos" in response.text

    def test_login_page_and_flow(self, client, storage):
        storage.create_event_room(
            "Evento", "Casamento", "2025-12-25", "d", "Resp", "privada", None,
            admin_username="maria", admin_password="senha-forte-123",
        )
        response = client.get("/login", follow_redirects=False)
        assert response.status_code == 200
        csrf = self._csrf(client, "/login")
        response = client.post(
            "/login",
            data={"usuario": "maria", "senha": "senha-forte-123", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/inicio"
        assert client.cookies.get("admin_session")
        csrf = self._csrf(client, "/login")
        response = client.post(
            "/login",
            data={"usuario": "maria", "senha": "errada", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert response.status_code == 400
        assert "inválidos" in response.text

    def test_configurar_admin_flow(self, client, storage):
        # Nenhum admin ainda: página aberta e define cookie CSRF
        response = client.get("/configurar-admin", follow_redirects=False)
        assert response.status_code == 200
        # Senha curta é rejeitada (nenhum admin criado ainda)
        csrf = self._csrf(client, "/configurar-admin")
        response = client.post(
            "/configurar-admin",
            data={
                "usuario": "outro",
                "senha": "curta",
                "confirmar_senha": "curta",
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert response.status_code == 400
        assert storage.has_admin_users() is False
        # Cadastro válido
        csrf = self._csrf(client, "/configurar-admin")
        response = client.post(
            "/configurar-admin",
            data={
                "usuario": "dono",
                "senha": "senha-forte-123-dono",
                "confirmar_senha": "senha-forte-123-dono",
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/inicio"
        assert client.cookies.get("admin_session")
        assert storage.has_admin_users() is True
        # Após criado, redireciona para /login
        response = client.get("/configurar-admin", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"

    def test_entrar_page(self, client, storage, room):
        response = client.get(f"/entrar/{room['id']}", follow_redirects=False)
        assert response.status_code == 200
        response = client.get("/entrar/naoexiste", follow_redirects=False)
        assert response.status_code == 404

    def test_gerar_sala_page(self, client):
        response = client.get("/gerar-sala", follow_redirects=False)
        assert response.status_code == 200

    def test_create_evento_flow(self, client, storage):
        csrf = self._csrf(client, "/gerar-sala")
        response = client.post(
            "/eventos",
            data={
                "nome": "Meu Casamento",
                "tipo_evento": "Casamento",
                "data_evento": "2025-12-25",
                "descricao": "Detalhes",
                "responsavel": "Maria Silva",
                "privacidade": "privada",
                "senha": "",
                "admin_usuario": "maria",
                "admin_senha": "senha-forte-123",
                "admin_confirmar_senha": "senha-forte-123",
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert "/convite" in response.headers["location"]
        assert client.cookies.get("admin_session")
        assert storage.authenticate_admin("maria", "senha-forte-123") is not None

    def test_create_evento_rejects_short_password(self, client, storage):
        csrf = self._csrf(client, "/gerar-sala")
        response = client.post(
            "/eventos",
            data={
                "nome": "Evento",
                "tipo_evento": "Outros",
                "data_evento": "",
                "descricao": "",
                "responsavel": "Resp",
                "privacidade": "privada",
                "senha": "",
                "admin_usuario": "maria",
                "admin_senha": "curta",
                "admin_confirmar_senha": "curta",
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert response.status_code == 400
        assert "senha administrativa" in response.text

    def test_salas_configuracoes_requires_auth(self, client, room):
        response = client.get(f"/salas/{room['id']}/configuracoes", follow_redirects=False)
        assert response.status_code in (303, 401)

    def test_salas_perfil_requires_auth(self, client, room):
        response = client.get(f"/salas/{room['id']}/perfil", follow_redirects=False)
        assert response.status_code in (303, 401)

    def test_salas_nova_requires_platform_owner(self, client, storage):
        # Admin comum (não dono da plataforma) criado por evento
        storage.create_event_room(
            "Evento", "Casamento", "2025-12-25", "d", "Resp", "privada", None,
            admin_username="comum", admin_password="senha-forte-123",
        )
        self._login(client, "comum", "senha-forte-123")
        response = client.get("/salas/nova", follow_redirects=False)
        assert response.status_code == 403

    def test_salas_nova_flow(self, client, storage):
        self._create_platform_owner(storage)
        self._login(client, "dono", "senha-forte-123-dono")
        response = client.get("/salas/nova", follow_redirects=False)
        assert response.status_code == 200
        csrf = self._csrf(client, "/salas/nova")
        response = client.post(
            "/salas",
            data={
                "nome": "Sala da Plataforma",
                "data_evento": "2025-12-25",
                "descricao": "criada pelo dono",
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert response.status_code == 303
        location = response.headers["location"]
        assert location.startswith("/salas/") and location.endswith("/evento")
        room_id = location.split("/salas/")[1].split("/")[0]
        page = client.get(f"/salas/{room_id}/evento", follow_redirects=False)
        assert page.status_code == 200


if __name__ == "__main__":
    pytest.main([__file__, "-v"])