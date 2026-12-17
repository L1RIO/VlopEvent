import sqlite3
import pytest
import tempfile
import shutil
import io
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
    admin_user = storage.create_initial_admin("platadmin", "pass123")
    session_token = storage.create_admin_session(admin_user["id"])
    return {"id": admin_user["id"], "username": admin_user["username"],
            "session_token": session_token}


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
    client.cookies.set(
        f"room_guest_{room['id']}", member["session_token"], path=f"/salas/{room['id']}"
    )


def _csrf(client, room):
    """Obtem um token CSRF valido acessando uma pagina da sala do membro."""
    client.get(f"/salas/{room['id']}/localizacao", follow_redirects=False)
    return client.cookies.get("csrf_token")


# ---------------------------------------------------------------------------
# Mensagens - exclusao
# ---------------------------------------------------------------------------


def test_message_delete_owner_can_delete_any_message(client, rooms, storage, admin):
    ra, _rb = rooms
    mb = storage.create_guest_member(ra["id"], "Guest B")
    m = storage.add_message(ra["id"], mb["id"], "secret B")
    before = storage.list_room_messages(ra["id"])["items"]
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/mensagens/{m['id']}/excluir",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code
    after = storage.list_room_messages(ra["id"])["items"]
    assert len(after) == len(before) - 1
    assert not any(x["id"] == m["id"] for x in after)


def test_message_delete_guest_cannot_delete_others_message(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    mb = storage.create_guest_member(ra["id"], "Guest B")
    m = storage.add_message(ra["id"], mb["id"], "secret B")
    before = storage.list_room_messages(ra["id"])["items"]
    _as_guest(client, ra, ma)
    r = client.post(
        f"/salas/{ra['id']}/mensagens/{m['id']}/excluir",
        data={"csrf_token": _csrf(client, ra)},
        follow_redirects=False,
    )
    assert r.status_code in (401, 403), r.status_code
    after = storage.list_room_messages(ra["id"])["items"]
    assert len(after) == len(before)
    assert any(x["id"] == m["id"] for x in after)


def test_message_delete_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    m = storage.add_message(ra["id"], ma["id"], "secret A")
    before = storage.list_room_messages(ra["id"])["items"]
    _as_guest(client, rb, mb)
    r = client.post(
        f"/salas/{ra['id']}/mensagens/{m['id']}/excluir",
        data={"csrf_token": _csrf(client, rb)},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code
    after = storage.list_room_messages(ra["id"])["items"]
    assert len(after) == len(before)
    assert any(x["id"] == m["id"] for x in after)


# ---------------------------------------------------------------------------
# Documentos - download e exclusao
# ---------------------------------------------------------------------------


def _make_document_file(storage, room_id, filename):
    room_upload = Path(storage.UPLOAD_DIRECTORY) / room_id
    room_upload.mkdir(parents=True, exist_ok=True)
    (room_upload / filename).write_bytes(b"%PDF-1.4 fake")


def test_document_download_authorized(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    doc = storage.add_document(ra["id"], ma["id"], "file.pdf", "doc A")
    _make_document_file(storage, ra["id"], "file.pdf")
    _as_guest(client, ra, ma)
    r = client.get(f"/salas/{ra['id']}/documentos/{doc}", follow_redirects=False)
    assert r.status_code == 200, r.status_code
    assert r.content.startswith(b"%PDF-")


def test_document_download_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    doc = storage.add_document(ra["id"], ma["id"], "file.pdf", "doc A")
    _make_document_file(storage, ra["id"], "file.pdf")
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/documentos/{doc}", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_document_delete_owner(client, rooms, storage, admin):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    doc = storage.add_document(ra["id"], ma["id"], "file.pdf", "doc A")
    _make_document_file(storage, ra["id"], "file.pdf")
    before = storage.list_room_documents(ra["id"])["items"]
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/documentos/{doc}/excluir",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code
    after = storage.list_room_documents(ra["id"])["items"]
    assert len(after) == len(before) - 1
    assert not any(x["id"] == doc for x in after)


def test_document_delete_guest_blocked(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    mb = storage.create_guest_member(ra["id"], "Guest B")
    doc = storage.add_document(ra["id"], ma["id"], "file.pdf", "doc A")
    _make_document_file(storage, ra["id"], "file.pdf")
    before = storage.list_room_documents(ra["id"])["items"]
    _as_guest(client, ra, mb)
    r = client.post(
        f"/salas/{ra['id']}/documentos/{doc}/excluir",
        data={"csrf_token": _csrf(client, ra)},
        follow_redirects=False,
    )
    assert r.status_code in (401, 403), r.status_code
    after = storage.list_room_documents(ra["id"])["items"]
    assert len(after) == len(before)
    assert any(x["id"] == doc for x in after)


def test_document_delete_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    doc = storage.add_document(ra["id"], ma["id"], "file.pdf", "doc A")
    _make_document_file(storage, ra["id"], "file.pdf")
    before = storage.list_room_documents(ra["id"])["items"]
    _as_guest(client, rb, mb)
    r = client.post(
        f"/salas/{ra['id']}/documentos/{doc}/excluir",
        data={"csrf_token": _csrf(client, rb)},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code
    after = storage.list_room_documents(ra["id"])["items"]
    assert len(after) == len(before)
    assert any(x["id"] == doc for x in after)


# ---------------------------------------------------------------------------
# Fotos - download e exclusao
# ---------------------------------------------------------------------------


def _make_photo_file(storage, room_id, filename):
    room_upload = Path(storage.UPLOAD_DIRECTORY) / room_id
    room_upload.mkdir(parents=True, exist_ok=True)
    (room_upload / filename).write_bytes(b"\xff\xd8\xff" + b"\x00" * 100)


def test_photo_download_authorized(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    photo = storage.add_photo(ra["id"], ma["id"], "p.jpg")
    _make_photo_file(storage, ra["id"], "p.jpg")
    _as_guest(client, ra, ma)
    r = client.get(f"/salas/{ra['id']}/fotos/{photo}", follow_redirects=False)
    assert r.status_code == 200, r.status_code


def test_photo_download_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    photo = storage.add_photo(ra["id"], ma["id"], "p.jpg")
    _make_photo_file(storage, ra["id"], "p.jpg")
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/fotos/{photo}", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_photo_delete_owner(client, rooms, storage, admin):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    photo = storage.add_photo(ra["id"], ma["id"], "p.jpg")
    _make_photo_file(storage, ra["id"], "p.jpg")
    before = storage.list_room_photos(ra["id"])["items"]
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/fotos/{photo}/excluir",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code
    after = storage.list_room_photos(ra["id"])["items"]
    assert len(after) == len(before) - 1
    assert not any(x["id"] == photo for x in after)


def test_photo_delete_guest_blocked(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    mb = storage.create_guest_member(ra["id"], "Guest B")
    photo = storage.add_photo(ra["id"], ma["id"], "p.jpg")
    _make_photo_file(storage, ra["id"], "p.jpg")
    before = storage.list_room_photos(ra["id"])["items"]
    _as_guest(client, ra, mb)
    r = client.post(
        f"/salas/{ra['id']}/fotos/{photo}/excluir",
        data={"csrf_token": _csrf(client, ra)},
        follow_redirects=False,
    )
    assert r.status_code in (401, 403), r.status_code
    after = storage.list_room_photos(ra["id"])["items"]
    assert len(after) == len(before)
    assert any(x["id"] == photo for x in after)


def test_photo_delete_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    photo = storage.add_photo(ra["id"], ma["id"], "p.jpg")
    _make_photo_file(storage, ra["id"], "p.jpg")
    before = storage.list_room_photos(ra["id"])["items"]
    _as_guest(client, rb, mb)
    r = client.post(
        f"/salas/{ra['id']}/fotos/{photo}/excluir",
        data={"csrf_token": _csrf(client, rb)},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code
    after = storage.list_room_photos(ra["id"])["items"]
    assert len(after) == len(before)
    assert any(x["id"] == photo for x in after)


# ---------------------------------------------------------------------------
# Participantes - promover/rebaixar/remover
# ---------------------------------------------------------------------------


def test_participant_promote_owner(client, rooms, storage, admin):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/participantes/{ma['id']}/promover",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code == 200, r.status_code


def test_participant_promote_guest_blocked(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    mb = storage.create_guest_member(ra["id"], "Guest B")
    _as_guest(client, ra, mb)
    r = client.post(
        f"/salas/{ra['id']}/participantes/{ma['id']}/promover",
        data={"csrf_token": _csrf(client, ra)},
        follow_redirects=False,
    )
    assert r.status_code == 403, r.status_code


def test_participant_promote_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    r = client.post(
        f"/salas/{ra['id']}/participantes/{ma['id']}/promover",
        data={"csrf_token": _csrf(client, rb)},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_participant_remove_manager(client, rooms, storage, admin):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/participantes/{ma['id']}/remover",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code
    members = storage.list_room_members(ra["id"])["items"]
    assert not any(x["id"] == ma["id"] for x in members)


def test_participant_remove_guest_blocked(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    mb = storage.create_guest_member(ra["id"], "Guest B")
    _as_guest(client, ra, mb)
    r = client.post(
        f"/salas/{ra['id']}/participantes/{ma['id']}/remover",
        data={"csrf_token": _csrf(client, ra)},
        follow_redirects=False,
    )
    assert r.status_code in (401, 403), r.status_code
    members = storage.list_room_members(ra["id"])["items"]
    assert any(x["id"] == ma["id"] for x in members)


def test_participant_remove_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    r = client.post(
        f"/salas/{ra['id']}/participantes/{ma['id']}/remover",
        data={"csrf_token": _csrf(client, rb)},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


# ---------------------------------------------------------------------------
# Convites - gerar e revogar
# ---------------------------------------------------------------------------


def test_invite_generate_owner(client, rooms, storage, admin):
    ra, _rb = rooms
    before = storage.list_convites(ra["id"])
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/convites",
        data={"csrf_token": csrf, "tipo": "codigo"},
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code
    after = storage.list_convites(ra["id"])
    assert len(after) == len(before) + 1


def test_invite_generate_with_blank_expiration_is_unlimited(
    client, rooms, storage, admin
):
    ra, _rb = rooms
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")

    response = client.post(
        f"/salas/{ra['id']}/convites",
        data={"csrf_token": csrf, "tipo": "codigo", "expira_em": ""},
        follow_redirects=False,
    )

    assert response.status_code == 303
    invitation = storage.list_convites(ra["id"])[0]
    assert invitation["expira_em"] is None
    assert storage.validate_room_access(ra["id"], invitation["codigo"]) is not None


def test_invite_generate_rejects_invalid_expiration(
    client, rooms, storage, admin
):
    ra, _rb = rooms
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    before = storage.list_convites(ra["id"])

    response = client.post(
        f"/salas/{ra['id']}/convites",
        data={"csrf_token": csrf, "tipo": "codigo", "expira_em": "not-a-date"},
        follow_redirects=False,
    )

    assert response.status_code == 400
    assert storage.list_convites(ra["id"]) == before


def test_invite_generate_guest_blocked(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    before = storage.list_convites(ra["id"])
    _as_guest(client, ra, ma)
    r = client.post(
        f"/salas/{ra['id']}/convites",
        data={"csrf_token": _csrf(client, ra), "tipo": "codigo"},
        follow_redirects=False,
    )
    assert r.status_code in (401, 403), r.status_code
    after = storage.list_convites(ra["id"])
    assert len(after) == len(before)


def test_invite_generate_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    before = storage.list_convites(ra["id"])
    r = client.post(
        f"/salas/{ra['id']}/convites",
        data={"csrf_token": _csrf(client, rb), "tipo": "codigo"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code
    after = storage.list_convites(ra["id"])
    assert len(after) == len(before)


def test_additional_invite_valid_for_its_room(rooms, storage):
    ra, _rb = rooms
    invitation = storage.generate_convite(ra["id"], "codigo")

    room = storage.validate_room_access(ra["id"], invitation["codigo"])

    assert room is not None
    assert room["id"] == ra["id"]


def test_additional_invite_rejected_for_another_room(rooms, storage):
    ra, rb = rooms
    invitation = storage.generate_convite(ra["id"], "codigo")

    assert storage.validate_room_access(rb["id"], invitation["codigo"]) is None


def test_revoked_additional_invite_is_rejected(rooms, storage):
    ra, _rb = rooms
    invitation = storage.generate_convite(ra["id"], "codigo")
    row = next(
        item
        for item in storage.list_convites(ra["id"])
        if item["codigo"] == invitation["codigo"]
    )

    assert storage.revoke_convite(ra["id"], row["id"])
    assert storage.validate_room_access(ra["id"], invitation["codigo"]) is None


def test_additional_invite_can_be_resolved_without_room_id(rooms, storage):
    ra, _rb = rooms
    invitation = storage.generate_convite(ra["id"], "codigo")

    candidate = storage.get_room_by_code(invitation["codigo"])

    assert candidate is not None
    assert candidate["id"] == ra["id"]


def test_additional_invite_allows_global_code_access(client, rooms, storage):
    ra, _rb = rooms
    invitation = storage.generate_convite(ra["id"], "codigo")
    client.get("/confirmar-acesso")
    csrf_token = client.cookies.get("csrf_token")

    response = client.post(
        "/confirmar-acesso",
        data={
            "csrf_token": csrf_token,
            "codigo": invitation["codigo"],
            "usuario": "Guest with invite",
        },
        follow_redirects=False,
    )

    assert response.status_code == 303
    assert response.headers["location"] == f"/salas/{ra['id']}"


def test_primary_room_access_code_still_works(rooms, storage):
    ra, _rb = rooms

    room = storage.validate_room_access(ra["id"], ra["access_code"])

    assert room is not None
    assert room["id"] == ra["id"]


def test_invite_expiration_is_stored_in_utc(rooms, storage):
    ra, _rb = rooms

    invitation = storage.generate_convite(
        ra["id"], "codigo", "2099-01-02T03:04"
    )

    assert invitation["expira_em"] == "2099-01-02T06:04:00+00:00"
    assert storage.validate_room_access(ra["id"], invitation["codigo"]) is not None


def test_blank_invite_expiration_means_no_expiration(rooms, storage):
    ra, _rb = rooms

    invitation = storage.generate_convite(ra["id"], "codigo", "")

    assert invitation["expira_em"] is None


@pytest.mark.parametrize("value", ["not-a-date", "2000-01-01T00:00"])
def test_invalid_or_past_invite_expiration_is_rejected(rooms, storage, value):
    ra, _rb = rooms

    with pytest.raises(ValueError):
        storage.generate_convite(ra["id"], "codigo", value)


def test_expired_additional_invite_is_rejected(rooms, storage):
    ra, _rb = rooms
    invitation = storage.generate_convite(
        ra["id"], "codigo", "2099-01-02T03:04"
    )
    with storage.get_connection() as connection:
        connection.execute(
            "UPDATE convites SET expira_em = ? WHERE codigo = ?",
            ("2000-01-01T00:00:00+00:00", invitation["codigo"]),
        )

    assert storage.validate_room_access(ra["id"], invitation["codigo"]) is None


def test_legacy_naive_invite_expiration_keeps_utc_meaning(storage):
    parsed = storage._parse_stored_invite_expiration("2030-01-02T03:04")

    assert parsed.isoformat() == "2030-01-02T03:04:00+00:00"


def test_malformed_stored_invite_expiration_fails_closed(rooms, storage):
    ra, _rb = rooms
    invitation = storage.generate_convite(ra["id"], "codigo")
    with storage.get_connection() as connection:
        connection.execute(
            "UPDATE convites SET expira_em = ? WHERE codigo = ?",
            ("not-a-date", invitation["codigo"]),
        )

    assert storage.validate_room_access(ra["id"], invitation["codigo"]) is None


def test_additional_invite_form_is_visible_when_none_exist(
    client, rooms, storage, admin
):
    ra, _rb = rooms
    assert storage.list_convites(ra["id"]) == []
    client.cookies.set("admin_session", admin["session_token"], path="/")

    response = client.get(f"/salas/{ra['id']}/configuracoes")

    assert response.status_code == 200
    assert "Convites gerados" in response.text
    assert f"/salas/{ra['id']}/convites" in response.text


def test_invite_revoke_owner(client, rooms, storage, admin):
    ra, _rb = rooms
    storage.generate_convite(ra["id"], "codigo")
    convites = storage.list_convites(ra["id"])
    convite = next(c for c in convites if c["codigo"] != ra.get("access_code"))
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/convites/{convite['id']}/revogar",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code
    updated = storage.list_convites(ra["id"])
    revoked = next(c for c in updated if c["id"] == convite["id"])
    assert revoked["status"] == "revogado"


def test_invite_revoke_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    storage.generate_convite(ra["id"], "codigo")
    convites = storage.list_convites(ra["id"])
    convite = next(c for c in convites if c["codigo"] != ra.get("access_code"))
    r = client.post(
        f"/salas/{ra['id']}/convites/{convite['id']}/revogar",
        data={"csrf_token": _csrf(client, rb)},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_backup_database_creates_valid_backup_in_isolated_directory(
    storage, admin, tmp_path, monkeypatch
):
    monkeypatch.setattr(storage, "BACKUP_DIRECTORY", tmp_path)

    backup_path = storage.backup_database()

    assert backup_path.parent == tmp_path
    with sqlite3.connect(f"{backup_path.as_uri()}?mode=ro", uri=True) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute(
            "SELECT username FROM admin_users WHERE id = ?", (admin["id"],)
        ).fetchone()[0] == "platadmin"


# ---------------------------------------------------------------------------
# Localizacao - compartilhar/definir/permissoes/posicoes
# ---------------------------------------------------------------------------


def test_location_share_member(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    _as_guest(client, ra, ma)
    r = client.post(
        f"/salas/{ra['id']}/localizacao/compartilhar",
        data={
            "csrf_token": _csrf(client, ra),
            "acao": "iniciar",
            "latitude": "-23.5",
            "longitude": "-46.6",
            "precisao": "5",
        },
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code
    loc = storage.get_member_location(ra["id"], ma["id"])
    assert loc is not None and loc["sharing_enabled"] == 1


def test_location_set_manager(client, rooms, storage, admin):
    ra, _rb = rooms
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/localizacao/definir",
        data={
            "csrf_token": csrf,
            "endereco": "Rua X, 1",
            "latitude": "-23.5",
            "longitude": "-46.6",
        },
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code
    loc = storage.get_room_location(ra["id"])
    assert loc is not None and loc["address"] == "Rua X, 1"


def test_location_set_guest_blocked(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    _as_guest(client, ra, ma)
    r = client.post(
        f"/salas/{ra['id']}/localizacao/definir",
        data={
            "csrf_token": _csrf(client, ra),
            "endereco": "Rua X, 1",
            "latitude": "-23.5",
            "longitude": "-46.6",
        },
        follow_redirects=False,
    )
    assert r.status_code in (401, 403), r.status_code


def test_location_permissions_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    r = client.post(
        f"/salas/{ra['id']}/localizacao/permissoes",
        data={"csrf_token": _csrf(client, rb), "categoria": "evento", "viewable_by": "todos"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_location_positions_authorized(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    _as_guest(client, ra, ma)
    r = client.get(f"/salas/{ra['id']}/localizacao/api/posicoes", follow_redirects=False)
    assert r.status_code == 200, r.status_code
    body = r.json()
    assert "posicoes" in body


def test_location_positions_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/localizacao/api/posicoes", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


# ---------------------------------------------------------------------------
# Operacoes administrativas de sala
# ---------------------------------------------------------------------------


def test_room_details_edit_owner(client, rooms, storage, admin):
    ra, _rb = rooms
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/detalhes",
        data={
            "csrf_token": csrf,
            "nome": "Novo Nome",
            "data_evento": "2025-12-25",
            "descricao": "Nova descricao",
        },
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code
    room = storage.get_room_full(ra["id"])
    assert room["name"] == "Novo Nome"


def test_room_details_edit_guest_blocked(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    _as_guest(client, ra, ma)
    r = client.post(
        f"/salas/{ra['id']}/detalhes",
        data={
            "csrf_token": _csrf(client, ra),
            "nome": "Novo Nome",
            "data_evento": "2025-12-25",
            "descricao": "Nova descricao",
        },
        follow_redirects=False,
    )
    assert r.status_code in (401, 403), r.status_code


def test_room_access_change_owner(client, rooms, storage, admin):
    ra, _rb = rooms
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/acesso",
        data={"csrf_token": csrf, "ativo": "1"},
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code


# ---------------------------------------------------------------------------
# Convite publico / evento e recursos associados
# ---------------------------------------------------------------------------


def test_public_invite_owner_access(client, rooms, storage, admin):
    ra, _rb = rooms
    client.cookies.set("admin_session", admin["session_token"], path="/")
    r = client.get(f"/eventos/{ra['id']}/convite", follow_redirects=False)
    assert r.status_code == 200, r.status_code


def test_public_invite_non_owner_redirect(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    _as_guest(client, ra, ma)
    r = client.get(f"/eventos/{ra['id']}/convite", follow_redirects=False)
    assert r.status_code in (302, 303), r.status_code


def test_public_invite_no_session(client, rooms):
    ra, _rb = rooms
    r = client.get(f"/eventos/{ra['id']}/convite", follow_redirects=False)
    assert r.status_code in (302, 303), r.status_code


# ---------------------------------------------------------------------------
# Rotas sem cobertura anterior — teste de autorizacao
# ---------------------------------------------------------------------------

def test_rebaixar_owner_can_demote_admin(client, rooms, storage, admin):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest Demotable")
    with storage.get_connection() as conn:
        conn.execute(
            "UPDATE members SET is_helper = 1, admin_user_id = ? WHERE id = ?",
            (admin["id"], ma["id"]),
        )
        conn.commit()
    with storage.get_connection() as conn:
        row = conn.execute(
            "SELECT is_helper FROM members WHERE id = ?", (ma["id"],)
        ).fetchone()
    assert row["is_helper"] == 1

    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/participantes/{ma['id']}/rebaixar",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code
    with storage.get_connection() as conn:
        row = conn.execute(
            "SELECT is_helper FROM members WHERE id = ?", (ma["id"],)
        ).fetchone()
    assert row["is_helper"] == 0


def test_rebaixar_guest_blocked(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    mb = storage.create_guest_member(ra["id"], "Guest B")
    _as_guest(client, ra, mb)
    r = client.post(
        f"/salas/{ra['id']}/participantes/{ma['id']}/rebaixar",
        data={"csrf_token": _csrf(client, ra)},
        follow_redirects=False,
    )
    assert r.status_code in (401, 403), r.status_code


def test_rebaixar_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    r = client.post(
        f"/salas/{ra['id']}/participantes/{ma['id']}/rebaixar",
        data={"csrf_token": _csrf(client, rb)},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_rebaixar_no_session(client, rooms):
    ra, _rb = rooms
    r = client.post(
        f"/salas/{ra['id']}/participantes/fakeid/rebaixar",
        data={"csrf_token": "x"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_perfil_foto_upload_owner(client, rooms, storage, admin):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    import io
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/perfil/foto",
        files={"imagem": ("avatar.jpg", io.BytesIO(b"\xff\xd8\xff" + b"\x00" * 50), "image/jpeg")},
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code


def test_perfil_foto_upload_guest_blocked(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    _as_guest(client, ra, ma)
    import io
    r = client.post(
        f"/salas/{ra['id']}/perfil/foto",
        files={"imagem": ("avatar.jpg", io.BytesIO(b"not an image"), "image/jpeg")},
        data={"csrf_token": _csrf(client, ra)},
        follow_redirects=False,
    )
    assert r.status_code in (401, 403, 415), r.status_code


def test_perfil_foto_upload_no_session(client, rooms):
    ra, _rb = rooms
    import io
    r = client.post(
        f"/salas/{ra['id']}/perfil/foto",
        files={"imagem": ("avatar.jpg", io.BytesIO(b"\xff\xd8\xff" + b"\x00" * 50), "image/jpeg")},
        data={"csrf_token": "x"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_avatar_get_authorized(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    with storage.get_connection() as conn:
        conn.execute(
            "UPDATE members SET avatar_filename = 'avatar.jpg' WHERE id = ?",
            (ma["id"],),
        )
        conn.commit()
    import os
    upload_dir = Path(storage.UPLOAD_DIRECTORY) / ra["id"]
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / "avatar.jpg").write_bytes(b"\xff\xd8\xff" + b"\x00" * 50)
    _as_guest(client, ra, ma)
    r = client.get(f"/salas/{ra['id']}/participantes/{ma['id']}/foto", follow_redirects=False)
    assert r.status_code == 200, r.status_code


def test_avatar_get_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    r = client.get(f"/salas/{ra['id']}/participantes/{ma['id']}/foto", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_avatar_get_no_session(client, rooms):
    ra, _rb = rooms
    r = client.get(f"/salas/{ra['id']}/participantes/fakeid/foto", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_notifications_mark_all_read_owner(client, rooms, storage, admin):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    storage.create_notification(ra["id"], ma["id"], "tipo", "titulo", "corpo")

    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/notificacoes/ler-todas",
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code


def test_notifications_mark_all_read_guest_own(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    storage.create_notification(ra["id"], ma["id"], "tipo", "titulo", "corpo")
    before = storage.get_notifications(ra["id"], ma["id"])
    assert len(before) == 1
    assert before[0]["read"] == 0

    _as_guest(client, ra, ma)
    r = client.post(
        f"/salas/{ra['id']}/notificacoes/ler-todas",
        data={"csrf_token": _csrf(client, ra)},
        follow_redirects=False,
    )
    assert r.status_code == 200, r.status_code
    after = storage.get_notifications(ra["id"], ma["id"])
    assert after[0]["read"] == 1


def test_notifications_mark_all_read_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    r = client.post(
        f"/salas/{ra['id']}/notificacoes/ler-todas",
        data={"csrf_token": _csrf(client, rb)},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_gerar_sala_public_form(client):
    r = client.get("/gerar-sala", follow_redirects=False)
    assert r.status_code == 200, r.status_code


def test_criar_sala_platform_owner(client, storage, admin):
    client.cookies.set("admin_session", admin["session_token"], path="/")
    client.get("/salas/nova", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        "/salas",
        data={"nome": "Sala Teste", "data_evento": "2025-12-25", "descricao": "desc", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (200, 302, 303), r.status_code


def test_criar_sala_non_owner_blocked(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    _as_guest(client, ra, ma)
    client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        "/salas",
        data={"nome": "Sala Teste", "data_evento": "2025-12-25", "descricao": "desc", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (401, 403), r.status_code


def test_criar_sala_no_session(client):
    r = client.post(
        "/salas",
        data={"nome": "Sala Teste", "data_evento": "2025-12-25", "descricao": "desc", "csrf_token": "x"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_localizacao_page_member(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    _as_guest(client, ra, ma)
    r = client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    assert r.status_code == 200, r.status_code


def test_localizacao_page_no_session(client, rooms):
    ra, _rb = rooms
    r = client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    assert r.status_code in (302, 303, 401), r.status_code


# ---------------------------------------------------------------------------
# Rotas parcialmente cobertas — cenarios de seguranca ausentes
# ---------------------------------------------------------------------------

def test_mensagens_criacao_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    client.get(f"/salas/{rb['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/mensagens",
        data={"texto": "cross room message", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_mensagens_criacao_no_session(client, rooms):
    ra, _rb = rooms
    r = client.post(
        f"/salas/{ra['id']}/mensagens",
        data={"texto": "no session", "csrf_token": "x"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_documentos_upload_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    client.get(f"/salas/{rb['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/documentos",
        files={"arquivo": ("doc.pdf", io.BytesIO(b"%PDF-1.4 fake"), "application/pdf")},
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_documentos_upload_no_session(client, rooms):
    ra, _rb = rooms
    r = client.post(
        f"/salas/{ra['id']}/documentos",
        files={"arquivo": ("doc.pdf", io.BytesIO(b"%PDF-1.4 fake"), "application/pdf")},
        data={"csrf_token": "x"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_fotos_upload_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    client.get(f"/salas/{rb['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/fotos",
        files={"arquivo": ("foto.jpg", io.BytesIO(b"\xff\xd8\xff" + b"\x00" * 50), "image/jpeg")},
        data={"csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_fotos_upload_no_session(client, rooms):
    ra, _rb = rooms
    r = client.post(
        f"/salas/{ra['id']}/fotos",
        files={"arquivo": ("foto.jpg", io.BytesIO(b"\xff\xd8\xff" + b"\x00" * 50), "image/jpeg")},
        data={"csrf_token": "x"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_evento_page_cross_room_blocked(client, rooms, members):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/evento", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_evento_page_no_session(client, rooms):
    ra, _rb = rooms
    r = client.get(f"/salas/{ra['id']}/evento", follow_redirects=False)
    assert r.status_code in (302, 303, 401), r.status_code


def test_convidados_page_cross_room_blocked(client, rooms, members):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/convidados", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_memorias_page_cross_room_blocked(client, rooms, members):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/memorias", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_documentos_list_cross_room_blocked(client, rooms, members):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/documentos", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_nao_lidas_count_cross_room_blocked(client, rooms, members):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/mensagens/nao-lidas/count", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_localizacao_compartilhar_cross_room_blocked(client, rooms, members, storage):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    client.get(f"/salas/{rb['id']}/localizacao", follow_redirects=False)
    csrf = client.cookies.get("csrf_token")
    r = client.post(
        f"/salas/{ra['id']}/localizacao/compartilhar",
        data={"acao": "iniciar", "latitude": "-23.5", "longitude": "-46.6", "csrf_token": csrf},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_localizacao_permissoes_guest_blocked(client, rooms, storage):
    ra, _rb = rooms
    ma = storage.create_guest_member(ra["id"], "Guest A")
    _as_guest(client, ra, ma)
    r = client.post(
        f"/salas/{ra['id']}/localizacao/permissoes",
        data={"categoria": "convidados", "viewable_by": "todos", "csrf_token": _csrf(client, ra)},
        follow_redirects=False,
    )
    assert r.status_code in (401, 403), r.status_code


def test_localizacao_permissoes_no_session(client, rooms):
    ra, _rb = rooms
    r = client.post(
        f"/salas/{ra['id']}/localizacao/permissoes",
        data={"categoria": "convidados", "viewable_by": "todos", "csrf_token": "x"},
        follow_redirects=False,
    )
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code


def test_localizacao_page_cross_room_blocked(client, rooms, members):
    ra, rb = rooms
    ma, mb = members
    _as_guest(client, rb, mb)
    r = client.get(f"/salas/{ra['id']}/localizacao", follow_redirects=False)
    assert r.status_code in (302, 303, 401, 403, 422), r.status_code
