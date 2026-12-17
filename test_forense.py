"""Auditoria forense - VlopEvent.

Testes de integracao de ponta a ponta sobre fluxos reais de utilizacao:
entrada, processamento, validacao, armazenamento, resposta e resultado
apresentado ao usuario. Exercita HTTP, WebSockets, cookies de sessao, CSRF,
arquivos e banco de dados com clientes independentes (dono, ADM, convidado)
em salas distintas.
"""
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import room_storage
from main import MAX_IMAGE_SIZE, MAX_DOCUMENT_SIZE, RateLimitMiddleware


# ---------------------------------------------------------------------------
# Fixtures (mesmo padrão dos testes existentes: banco SQLite temporario)
# ---------------------------------------------------------------------------
@pytest.fixture(scope="function")
def test_db():
    import tempfile
    import shutil

    test_dir = tempfile.mkdtemp()
    test_db_path = Path(test_dir) / "test_salas.sqlite3"
    test_uploads = Path(test_dir) / "test_uploads"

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


def _limpar_limite_taxa(app):
    """Limpa o estado do RateLimitMiddleware compartilhado pela app."""
    if app.middleware_stack is None:
        TestClient(app).get("/")
    node = app.middleware_stack
    seen = set()
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        if isinstance(node, RateLimitMiddleware):
            node.requests.clear()
        node = getattr(node, "app", None)


@pytest.fixture(autouse=True)
def _reset_rate_limit(test_db):
    app, _ = test_db
    _limpar_limite_taxa(app)
    yield
    _limpar_limite_taxa(app)


@pytest.fixture
def platform_admin(storage):
    return storage.create_initial_admin("admin", "senha-forte-123-admin")


@pytest.fixture
def room(storage, platform_admin):
    return storage.create_room_with_owner(
        "Evento Auditoria", "2025-12-25", "Descricao do evento", platform_admin["id"]
    )


# ---------------------------------------------------------------------------
# Helpers de fluxo real
# ---------------------------------------------------------------------------
def _csrf(client, path="/"):
    client.get(path)
    return client.cookies.get("csrf_token", "")


def _jpg_bytes():
    return b"\xff\xd8\xff" + b"\x00" * 50


def _png_bytes():
    return b"\x89PNG\r\n\x1a\n" + b"\x00" * 50


def _pdf_bytes():
    return b"%PDF-1.4 fake pdf content"


def _sala_cookie(room_id, role):
    return f"room_{role}_{room_id}"


def _definir_cookie_sala(client, room_id, role, token):
    client.cookies.set(
        _sala_cookie(room_id, role), token,
        domain="testserver.local", path=f"/salas/{room_id}",
    )


def _login_platform_owner(client, storage, username="dono", password="senha-forte-123-dono"):
    storage.create_initial_admin(username, password)
    csrf = _csrf(client, "/login")
    resp = client.post(
        "/login",
        data={"usuario": username, "senha": password, "csrf_token": csrf},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    assert client.cookies.get("admin_session")
    return client


def _entrar_convidado(client, storage, room, nome="Convidado Teste"):
    csrf = _csrf(client, f"/entrar/{room['id']}")
    resp = client.post(
        "/confirmar-acesso",
        data={
            "usuario": nome,
            "codigo": room["access_code"],
            "room_id": room["id"],
            "csrf_token": csrf,
        },
        follow_redirects=False,
    )
    assert resp.status_code == 303, resp.text
    session_token = client.cookies.get(f"room_guest_{room['id']}")
    member = storage.get_member(room["id"], session_token)
    assert member is not None
    assert member["display_name"] == nome
    return member, session_token


def _como_dono(client, room):
    """Define o cookie de owner a partir do token de sessao da sala."""
    _definir_cookie_sala(client, room["id"], "owner", room["session_token"])
    client.get(f"/salas/{room['id']}/evento")


def _criar_evento_publico(storage, nome, senha=None, admin_usuario="organizador",
                         admin_password="senha-forte-123-org"):
    return storage.create_event_room(
        nome, "Casamento", "2025-12-25", "descricao", "Resp", "privada", senha,
        admin_username=admin_usuario, admin_password=admin_password,
    )


# ---------------------------------------------------------------------------
# 1. Fluxo completo: sala, entrada de convidado, rotas da sala
# ---------------------------------------------------------------------------
class TestFluxoCompletoSala:
    def test_criar_sala_e_entrar_como_convidado(self, client, storage, room):
        member, token = _entrar_convidado(client, storage, room)
        for page in ("evento", "convidados", "memorias", "mensagens",
                     "documentos", "configuracoes", "perfil", "localizacao"):
            resp = client.get(f"/salas/{room['id']}/{page}", follow_redirects=False)
            assert resp.status_code == 200, f"pagina {page}: {resp.status_code}"

        # Sem sessao, redireciona para entrada
        anon = TestClient(client.app)
        resp = anon.get(f"/salas/{room['id']}/evento", follow_redirects=False)
        assert resp.status_code in (303, 401)

    def test_codigo_errado_nao_entra(self, client, storage, room):
        csrf = _csrf(client, f"/entrar/{room['id']}")
        resp = client.post(
            "/confirmar-acesso",
            data={
                "usuario": "Intruso",
                "codigo": "CODIGOERRADO",
                "room_id": room["id"],
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert resp.status_code == 400
        assert client.cookies.get(f"room_guest_{room['id']}") is None

    def test_senha_da_sala_libera_acesso(self, client, storage):
        room = _criar_evento_publico(storage, "Com Senha", senha="senha-de-convidados")
        csrf = _csrf(client, f"/entrar/{room['id']}")
        resp = client.post(
            "/confirmar-acesso",
            data={"usuario": "Convidado", "codigo": "ERRADO", "senha": "senha-de-convidados",
                  "room_id": room["id"], "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert client.cookies.get(f"room_guest_{room['id']}") is not None

    def test_sala_desativada_bloqueia_entrada(self, client, storage, room):
        with storage.get_connection() as conn:
            conn.execute("UPDATE rooms SET ativo = 0 WHERE id = ?", (room["id"],))
        resp = client.get(f"/entrar/{room['id']}", follow_redirects=False)
        assert resp.status_code == 400
        assert "desativada" in resp.text

    def test_pagina_entrar_inexistente(self, client):
        resp = client.get("/entrar/naoexisteid", follow_redirects=False)
        assert resp.status_code == 404

    def test_xss_nome_visitante_eh_escapado(self, client, storage, room):
        nome = "<script>alert('xss')</script>"
        _entrar_convidado(client, storage, room, nome=nome)
        resp = client.get(f"/salas/{room['id']}/mensagens")
        assert "&lt;script&gt;" in resp.text

    def test_entrada_duplicada_cria_membros_duplicados(self, client, storage, room):
        _entrar_convidado(client, storage, room, nome="Duplicado")
        client2 = TestClient(client.app)
        csrf = _csrf(client2, f"/entrar/{room['id']}")
        resp = client2.post(
            "/confirmar-acesso",
            data={
                "usuario": "Duplicado",
                "codigo": room["access_code"],
                "room_id": room["id"],
                "csrf_token": csrf,
            },
            follow_redirects=False,
        )
        assert resp.status_code == 303
        nomes = [m["display_name"] for m in storage.list_room_members(room["id"])["items"]
                 if m["display_name"] == "Duplicado"]
        assert len(nomes) == 2


# ---------------------------------------------------------------------------
# 2. Cadastro, login, logout e recuperacao de acesso da plataforma
# ---------------------------------------------------------------------------
class TestAutenticacaoPlataforma:
    def test_configurar_admin_primeiro_acesso(self, client, storage):
        assert storage.has_admin_users() is False
        resp = client.get("/configurar-admin", follow_redirects=False)
        assert resp.status_code == 200
        csrf = _csrf(client, "/configurar-admin")
        resp = client.post(
            "/configurar-admin",
            data={"usuario": "dono", "senha": "curta", "confirmar_senha": "curta",
                  "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 400
        assert storage.has_admin_users() is False
        csrf = _csrf(client, "/configurar-admin")
        resp = client.post(
            "/configurar-admin",
            data={"usuario": "dono", "senha": "senha-forte-123-dono",
                  "confirmar_senha": "senha-forte-123-dono", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert client.cookies.get("admin_session")
        assert storage.has_admin_users() is True
        resp = client.get("/configurar-admin", follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/login"

    def test_login_logout_admin(self, client, storage):
        _login_platform_owner(client, storage, username="maria", password="senha-forte-123")
        csrf = _csrf(client, "/inicio")
        resp = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
        assert resp.status_code == 303
        assert resp.headers["location"] == "/login"
        assert client.cookies.get("admin_session") is None
        with storage.get_connection() as conn:
            rows = conn.execute("SELECT count(*) FROM admin_sessions").fetchone()[0]
        assert rows == 0

    def test_login_senha_errada(self, client, storage):
        storage.create_initial_admin("maria", "senha-forte-123")
        csrf = _csrf(client, "/login")
        resp = client.post(
            "/login",
            data={"usuario": "maria", "senha": "errada", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 400
        assert client.cookies.get("admin_session") is None

    def test_rotas_admin_exigem_sessao(self, client, room):
        anon = TestClient(client.app)
        for path in ("/inicio", "/meus_eventos", "/salas/nova"):
            resp = anon.get(path, follow_redirects=False)
            assert resp.status_code in (303, 401, 403), path

    def test_recuperacao_de_senha_nao_implementada(self, client):
        resp = client.get("/reset-senha", follow_redirects=False)
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 3. Protecao CSRF e limite de taxa
# ---------------------------------------------------------------------------
class TestSegurancaHTTP:
    def test_csrf_obrigatorio_em_mudancas(self, client, storage, room):
        _entrar_convidado(client, storage, room)
        resp = client.post(
            f"/salas/{room['id']}/mensagens",
            data={"texto": "sem csrf"},
            follow_redirects=False,
        )
        assert resp.status_code == 403
        resp = client.post(
            f"/salas/{room['id']}/mensagens",
            data={"texto": "csrf invalido", "csrf_token": "invalido"},
            follow_redirects=False,
        )
        assert resp.status_code == 403

    def test_limite_de_taxa_login(self, client, storage):
        storage.create_initial_admin("dono", "senha-forte-123-dono")
        csrf = _csrf(client, "/login")
        ultimo = None
        for _ in range(31):
            ultimo = client.post(
                "/login",
                data={"usuario": "dono", "senha": "qualquer", "csrf_token": csrf},
                follow_redirects=False,
            )
        assert ultimo.status_code == 429
        assert "Muitas tentativas" in ultimo.text

    def test_cabecalhos_de_seguranca(self, client):
        resp = client.get("/", follow_redirects=False)
        assert resp.status_code == 200
        headers = resp.headers
        assert headers["X-Content-Type-Options"] == "nosniff"
        assert headers["X-Frame-Options"] == "DENY"
        assert "Content-Security-Policy" in headers

    def test_nome_evento_vazio_rejeitado(self, client, storage):
        _login_platform_owner(client, storage)
        csrf = _csrf(client, "/salas/nova")
        resp = client.post(
            "/salas",
            data={"nome": "", "data_evento": "2025-12-25", "descricao": "d",
                  "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# 4. Permissoes: dono, ADM e convidado
# ---------------------------------------------------------------------------
class TestPermissoes:
    def test_convidado_nao_pode_editar_detalhes_nem_acesso(self, client, storage, room):
        _entrar_convidado(client, storage, room)
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/detalhes",
            data={"nome": "Hackeado", "data_evento": "", "descricao": "",
                  "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 403
        resp = client.post(
            f"/salas/{room['id']}/acesso",
            data={"access_code": "HACKED", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 403

    def test_convidado_nao_pode_fazer_upload_de_documento(self, client, storage, room):
        _entrar_convidado(client, storage, room)
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/documentos",
            files={"arquivo": ("doc.pdf", _pdf_bytes(), "application/pdf")},
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 403

    def test_convidado_nao_pode_excluir_foto(self, client, storage, room):
        member, _ = _entrar_convidado(client, storage, room)
        foto_id = storage.add_photo(room["id"], member["id"], "foto.jpg")
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/fotos/{foto_id}/excluir",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 403
        assert storage.get_photo(room["id"], foto_id) is not None

    def test_convidado_nao_pode_promover_rebaixar_remover(self, client, storage, room):
        member, _ = _entrar_convidado(client, storage, room)
        csrf = client.cookies.get("csrf_token", "")
        for path in (
            f"/salas/{room['id']}/participantes/{member['id']}/promover",
            f"/salas/{room['id']}/participantes/{member['id']}/rebaixar",
            f"/salas/{room['id']}/participantes/{member['id']}/remover",
        ):
            resp = client.post(path, data={"csrf_token": csrf}, follow_redirects=False)
            assert resp.status_code == 403, path

    def test_fluxo_adm_completo_promover_ativar_demitir(self, client, storage, room):
        owner_client = TestClient(client.app)
        _definir_cookie_sala(owner_client, room["id"], "owner", room["session_token"])
        owner_client.get(f"/salas/{room['id']}/evento")
        guest, _ = _entrar_convidado(TestClient(client.app), storage, room,
                                     nome="Fulano ADM")
        guest_id = guest["id"]

        csrf = owner_client.cookies.get("csrf_token", "")
        resp = owner_client.post(
            f"/salas/{room['id']}/participantes/{guest_id}/promover",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 200
        m = re.search(r"<code>([A-Z0-9]+)</code>", resp.text)
        assert m, "codigo de ativacao nao exibido na pagina"
        codigo = m.group(1)

        with storage.get_connection() as conn:
            act = conn.execute(
                "SELECT id FROM admin_activations WHERE member_id = ? AND consumed_at IS NULL",
                (guest_id,),
            ).fetchone()
        assert act is not None
        activation_id = act["id"]

        resp = client.post(
            f"/ativar-admin/{activation_id}",
            data={
                "codigo": "CODIGOERRADO",
                "usuario": "fulano",
                "senha": "senha-forte-123-fulano",
                "confirmar_senha": "senha-forte-123-fulano",
                "csrf_token": _csrf(client, f"/ativar-admin/{activation_id}"),
            },
            follow_redirects=False,
        )
        assert resp.status_code == 400
        assert "incorreto" in resp.text

        resp = client.post(
            f"/ativar-admin/{activation_id}",
            data={
                "codigo": codigo,
                "usuario": "fulano",
                "senha": "senha-forte-123-fulano",
                "confirmar_senha": "senha-forte-123-fulano",
                "csrf_token": client.cookies.get("csrf_token", ""),
            },
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert client.cookies.get("admin_session") is not None

        resp = client.post(
            f"/ativar-admin/{activation_id}",
            data={
                "codigo": codigo,
                "usuario": "fulano2",
                "senha": "senha-forte-123-fulano2",
                "confirmar_senha": "senha-forte-123-fulano2",
                "csrf_token": _csrf(client, f"/ativar-admin/{activation_id}"),
            },
            follow_redirects=False,
        )
        assert resp.status_code == 410

        resp = client.get(f"/salas/{room['id']}/evento", follow_redirects=False)
        assert resp.status_code == 200

        foto_id = storage.add_photo(room["id"], guest["id"], "foto_adm.jpg")
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/fotos/{foto_id}/excluir",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert storage.get_photo(room["id"], foto_id) is None

        resp = client.post(
            f"/salas/{room['id']}/documentos",
            files={"arquivo": ("x.pdf", _pdf_bytes(), "application/pdf")},
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 403

        outro = storage.create_guest_member(room["id"], "Outro Convidado")
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/participantes/{outro['id']}/remover",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        ids = [m["id"] for m in storage.list_room_members(room["id"])["items"]]
        assert outro["id"] not in ids

        csrf = owner_client.cookies.get("csrf_token", "")
        resp = owner_client.post(
            f"/salas/{room['id']}/participantes/{guest_id}/rebaixar",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        with storage.get_connection() as conn:
            row = conn.execute(
                "SELECT admin_user_id, is_helper FROM members WHERE id = ?", (guest_id,)
            ).fetchone()
        assert row["is_helper"] == 0
        assert row["admin_user_id"] is None


# ---------------------------------------------------------------------------
# 5. Chat em tempo real (HTTP + WebSocket)
# ---------------------------------------------------------------------------
class TestChatTempoReal:
    def _ws_connect(self, client, room_id, session_token):
        return client.websocket_connect(
            f"/salas/{room_id}/ws",
            cookies={f"room_guest_{room_id}": session_token,
                     "csrf_token": client.cookies.get("csrf_token", "")},
            headers={"origin": "http://testserver"},
        )

    def test_websocket_recusa_sem_sessao(self, client, room):
        try:
            with client.websocket_connect(
                f"/salas/{room['id']}/ws",
                cookies={f"room_guest_{room['id']}": "invalido"},
                headers={"origin": "http://testserver"},
            ) as ws:
                ws.receive_json()
            assert False, "deveria ter fechado sem sessao valida"
        except Exception:
            pass

    def test_websocket_historia_e_broadcast(self, client, storage, room):
        member, token = _entrar_convidado(client, storage, room)
        csrf = client.cookies.get("csrf_token", "")
        client.post(
            f"/salas/{room['id']}/mensagens",
            data={"texto": "ola via http", "csrf_token": csrf},
            follow_redirects=False,
        )
        with self._ws_connect(client, room["id"], token) as ws:
            primeiro = ws.receive_json()
            assert primeiro["type"] == "history"
            corpos = [m["body"] for m in primeiro["messages"]]
            assert "ola via http" in corpos
            ws.send_json({"type": "message", "text": "ola via websocket"})
            evento = ws.receive_json()
            assert evento["type"] == "message"
            assert evento["message"]["body"] == "ola via websocket"
            ws.send_json({"type": "ping"})
            pong = ws.receive_json()
            assert pong["type"] == "pong"

    def test_websocket_mensagem_muito_longa(self, client, storage, room):
        member, token = _entrar_convidado(client, storage, room)
        with self._ws_connect(client, room["id"], token) as ws:
            ws.receive_json()
            ws.send_json({"type": "message", "text": "x" * 2001})
            erro = ws.receive_json()
            assert erro["type"] == "error"

    def test_mensagem_via_http_aparece_na_pagina(self, client, storage, room):
        member, token = _entrar_convidado(client, storage, room)
        csrf = client.cookies.get("csrf_token", "")
        client.post(
            f"/salas/{room['id']}/mensagens",
            data={"texto": "visivel na pagina", "csrf_token": csrf},
            follow_redirects=False,
        )
        resp = client.get(f"/salas/{room['id']}/mensagens")
        assert resp.status_code == 200
        assert "visivel na pagina" in resp.text

    def test_contador_nao_lidas(self, client, storage, room):
        _entrar_convidado(client, storage, room, nome="Leitor")
        autor = storage.create_guest_member(room["id"], "Autor")
        storage.add_message(room["id"], autor["id"], "nova")
        resp = client.get(f"/salas/{room['id']}/mensagens/nao-lidas/count")
        assert resp.status_code == 200
        assert resp.json()["unread"] == 1


# ---------------------------------------------------------------------------
# 6. Fotos e galeria de memorias
# ---------------------------------------------------------------------------
class TestFotos:
    def test_upload_foto_valida_e_invalida(self, client, storage, room):
        member, _ = _entrar_convidado(client, storage, room)
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/fotos",
            files={"arquivo": ("foto.jpg", _jpg_bytes(), "image/jpeg")},
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        fotos = storage.list_room_photos(room["id"])["items"]
        assert len(fotos) == 1
        photo = fotos[0]
        resp = client.get(f"/salas/{room['id']}/fotos/{photo['id']}")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/jpeg"

        resp = client.post(
            f"/salas/{room['id']}/fotos",
            files={"arquivo": ("texto.txt", b"nao eh imagem", "text/plain")},
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 415

    def test_upload_foto_tamanho_excedido(self, client, storage, room):
        member, _ = _entrar_convidado(client, storage, room)
        csrf = client.cookies.get("csrf_token", "")
        grande = b"\xff\xd8\xff" + b"\x00" * (MAX_IMAGE_SIZE + 1)
        resp = client.post(
            f"/salas/{room['id']}/fotos",
            files={"arquivo": ("grande.jpg", grande, "image/jpeg")},
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 413

    def test_foto_inexistente(self, client, storage, room):
        _entrar_convidado(client, storage, room)
        resp = client.get(f"/salas/{room['id']}/fotos/naoexiste")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 7. Documentos: upload, download, exclusao
# ---------------------------------------------------------------------------
class TestDocumentos:
    def _como_dono(self, client, room):
        _definir_cookie_sala(client, room["id"], "owner", room["session_token"])
        client.get(f"/salas/{room['id']}/evento")

    def test_upload_download_documento_fluxo_completo(self, client, storage):
        room = _criar_evento_publico(storage, "Evento Doc")
        _como_dono(client, room)
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/documentos",
            files={"arquivo": ("termo.pdf", _pdf_bytes(), "application/pdf")},
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        docs = storage.list_room_documents(room["id"])["items"]
        assert len(docs) == 1
        doc = docs[0]
        resp = client.get(f"/salas/{room['id']}/documentos/{doc['id']}")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "application/pdf"
        assert resp.content == _pdf_bytes()
        assert "termo.pdf" in (resp.headers.get("content-disposition") or "")
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/documentos/{doc['id']}/excluir",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert storage.get_document(room["id"], doc["id"]) is None
        assert not (Path(room_storage.UPLOAD_DIRECTORY) / room["id"] / doc["filename"]).exists()

    def test_evento_websocket_preserva_nome_e_autor_do_documento(
        self, client, room
    ):
        _definir_cookie_sala(client, room["id"], "owner", room["session_token"])
        client.get(f"/salas/{room['id']}/documentos")
        csrf = client.cookies.get("csrf_token", "")

        with client.websocket_connect(
            f"/salas/{room['id']}/ws",
            headers={"origin": "http://testserver"},
        ) as websocket:
            assert websocket.receive_json()["type"] == "history"
            response = client.post(
                f"/salas/{room['id']}/documentos",
                files={"arquivo": ("termo.pdf", _pdf_bytes(), "application/pdf")},
                data={"csrf_token": csrf},
                follow_redirects=False,
            )
            assert response.status_code == 303

            evento = websocket.receive_json()

        assert evento["type"] == "document_added"
        assert evento["document"]["display_name"] == "termo.pdf"
        assert evento["document"]["uploaded_by"] == "Organizador"

    def test_documento_so_pdf(self, client, storage):
        room = _criar_evento_publico(storage, "Evento Doc 2")
        _como_dono(client, room)
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/documentos",
            files={"arquivo": ("nota.exe", b"MZ executable", "application/octet-stream")},
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 415

    def test_download_documento_inexistente(self, client, storage, room):
        _entrar_convidado(client, storage, room)
        resp = client.get(f"/salas/{room['id']}/documentos/naoexiste")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 8. QR Code
# ---------------------------------------------------------------------------
class TestQrCode:
    def test_qr_code_contem_link_de_entrada(self, client, storage, room):
        import qrcode
        import io

        resp = client.get(f"/salas/{room['id']}/qrcode")
        assert resp.status_code == 200
        assert resp.headers["content-type"] == "image/png"
        esperado = io.BytesIO()
        qrcode.make(f"http://testserver/entrar/{room['id']}").save(esperado, format="PNG")
        assert resp.content == esperado.getvalue()

    def test_qr_code_sala_inexistente(self, client):
        resp = client.get("/salas/naoexiste/qrcode")
        assert resp.status_code == 404


# ---------------------------------------------------------------------------
# 9. Convites de acesso, revocacao e isolamento entre salas
# ---------------------------------------------------------------------------
class TestConvitesEIsolamento:
    def _como_dono(self, client, room):
        """Define o cookie de owner a partir do token de sessao da sala."""
        _definir_cookie_sala(client, room["id"], "owner", room["session_token"])
        client.get(f"/salas/{room['id']}/evento")

    def test_gerar_e_revogar_convite(self, client, storage, room):
        self._como_dono(client, room)
        csrf = _csrf(client, f"/salas/{room['id']}")
        resp = client.post(
            f"/salas/{room['id']}/convites",
            data={"tipo": "codigo", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        convites = storage.list_convites(room["id"])
        novo = [c for c in convites if c["codigo"] != room["access_code"]][0]
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/convites/{novo['id']}/revogar",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        atualizados = {c["codigo"]: c["status"] for c in storage.list_convites(room["id"])}
        assert atualizados[novo["codigo"]] == "revogado"

    def test_convite_revogado_nao_libera_acesso(self, client, storage, room):
        self._como_dono(client, room)
        csrf = _csrf(client, f"/salas/{room['id']}")
        client.post(
            f"/salas/{room['id']}/convites",
            data={"tipo": "codigo", "csrf_token": csrf},
            follow_redirects=False,
        )
        convites = storage.list_convites(room["id"])
        novo = [c for c in convites if c["codigo"] != room["access_code"]][0]
        codigo = novo["codigo"]
        csrf = client.cookies.get("csrf_token", "")
        client.post(
            f"/salas/{room['id']}/convites/{novo['id']}/revogar",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        outro = TestClient(client.app)
        csrf = _csrf(outro, f"/entrar/{room['id']}")
        resp = outro.post(
            "/confirmar-acesso",
            data={"usuario": "Intruso", "codigo": codigo, "room_id": room["id"],
                  "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 400

    def test_convidado_da_sala_a_nao_acheca_recursos_da_sala_b(self, client, storage):
        admin_id = storage.create_initial_admin("iso", "senha-forte-123-iso")["id"]
        sala_a = storage.create_room_with_owner("Sala A", "2025-12-01", "a", admin_id)
        sala_b = storage.create_room_with_owner("Sala B", "2025-12-01", "b", admin_id)
        member, token = _entrar_convidado(client, storage, sala_a, nome="Isolado")
        doc_id_b = storage.add_document(sala_b["id"], member["id"], "segredo.pdf", "Segredo")
        foto_id_b = storage.add_photo(sala_b["id"], member["id"], "segredo.jpg")
        storage.add_message(sala_b["id"], member["id"], "segredo da sala B")

        resp = client.get(f"/salas/{sala_b['id']}/evento", follow_redirects=False)
        assert resp.status_code == 303
        resp = client.get(f"/salas/{sala_b['id']}/documentos/{doc_id_b}")
        assert resp.status_code == 401
        resp = client.get(f"/salas/{sala_b['id']}/fotos/{foto_id_b}")
        assert resp.status_code == 401
        resp = client.get(f"/salas/{sala_b['id']}/mensagens/nao-lidas/count")
        assert resp.status_code == 401
        resp = client.get(f"/salas/{sala_b['id']}/localizacao/api/posicoes")
        assert resp.status_code == 401

    def test_posicoes_nao_vazam_entre_salas(self, client, storage):
        admin_id = storage.create_initial_admin("iso2", "senha-forte-123-iso2")["id"]
        sala_a = storage.create_room_with_owner("Sala A Iso", "2025-12-01", "a", admin_id)
        sala_b = storage.create_room_with_owner("Sala B Iso", "2025-12-01", "b", admin_id)
        ma = storage.create_guest_member(sala_a["id"], "Membro A")
        mb = storage.create_guest_member(sala_b["id"], "Membro B")
        storage.set_member_location(sala_a["id"], ma["id"], True, False, -23.5505, -46.6333)
        storage.set_member_location(sala_b["id"], mb["id"], True, False, -22.9, -43.2)
        visiveis_a = storage.get_viewable_locations(sala_a["id"], ma["id"])
        ids_a = [v["member_id"] for v in visiveis_a]
        assert ma["id"] in ids_a
        assert mb["id"] not in ids_a


# ---------------------------------------------------------------------------
# 11. Localizacao: permissoes, compartilhamento, expiracao
# ---------------------------------------------------------------------------
class TestLocalizacao:
    def _como_dono(self, client, room):
        """Define o cookie de owner a partir do token de sessao da sala."""
        _definir_cookie_sala(client, room["id"], "owner", room["session_token"])
        client.get(f"/salas/{room['id']}/evento")

    def test_definir_visualizar_localizacao_evento(self, client, storage, room):
        self._como_dono(client, room)
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/localizacao/definir",
            data={"endereco": "Rua Auditoria, 1", "latitude": "-23.5505",
                  "longitude": "-46.6333", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        loc = storage.get_room_location(room["id"])
        assert loc["address"] == "Rua Auditoria, 1"
        resp = client.get(f"/salas/{room['id']}/localizacao/api/posicoes")
        assert resp.status_code == 200
        assert resp.json()["evento"]["address"] == "Rua Auditoria, 1"

    def test_convidado_compartilha_pausa_encerra_localizacao(self, client, storage, room):
        member, token = _entrar_convidado(client, storage, room)
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/localizacao/compartilhar",
            data={"acao": "iniciar", "latitude": "-23.5505", "longitude": "-46.6333",
                  "precisao": "10", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        loc = storage.get_member_location(room["id"], member["id"])
        assert loc["sharing_enabled"] == 1
        assert loc["latitude"] == -23.5505

        resp = client.post(
            f"/salas/{room['id']}/localizacao/compartilhar",
            data={"acao": "pausar", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        assert storage.get_member_location(room["id"], member["id"])["sharing_paused"] == 1

        resp = client.post(
            f"/salas/{room['id']}/localizacao/compartilhar",
            data={"acao": "encerrar", "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        loc = storage.get_member_location(room["id"], member["id"])
        assert loc["sharing_enabled"] == 0
        assert loc["latitude"] is None

    def test_permissoes_localizacao_filtram_posicoes(self, client, storage, room):
        self._como_dono(client, room)
        csrf = client.cookies.get("csrf_token", "")
        client.post(
            f"/salas/{room['id']}/localizacao/permissoes",
            data={"categoria": "convidados", "viewable_by": "nenhum", "csrf_token": csrf},
            follow_redirects=False,
        )
        client2 = TestClient(client.app)
        _entrar_convidado(client2, storage, room, nome="Outro Visitante")
        csrf2 = client2.cookies.get("csrf_token", "")
        client2.post(
            f"/salas/{room['id']}/localizacao/compartilhar",
            data={"acao": "iniciar", "latitude": "-22.9", "longitude": "-43.2",
                  "csrf_token": csrf2},
            follow_redirects=False,
        )
        resp = client2.get(f"/salas/{room['id']}/localizacao/api/posicoes")
        assert resp.status_code == 200
        visitor_member = storage.get_member(room["id"],
                                            client2.cookies.get(f"room_guest_{room['id']}"))
        ids = [p["member_id"] for p in resp.json()["posicoes"]]
        assert ids == [visitor_member["id"]]

    def test_posicoes_expiradas_nao_sao_exibidas(self, client, storage, room):
        guest, gtoken = _entrar_convidado(client, storage, room)
        storage.set_member_location(room["id"], guest["id"], True, False, -23.5505, -46.6333)
        with storage.get_connection() as conn:
            conn.execute(
                "UPDATE member_locations SET expires_at = ? WHERE member_id = ?",
                (datetime.now(timezone.utc) - timedelta(days=1), guest["id"]),
            )
        resp = client.get(f"/salas/{room['id']}/localizacao/api/posicoes")
        assert resp.status_code == 200
        assert resp.json()["posicoes"] == []

    def test_coordenadas_invalidas_rejeitadas(self, client, storage, room):
        member, token = _entrar_convidado(client, storage, room)
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/localizacao/compartilhar",
            data={"acao": "iniciar", "latitude": "200", "longitude": "-46",
                  "csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 400


# ---------------------------------------------------------------------------
# 12. WebSocket de localizacao
# ---------------------------------------------------------------------------
class TestWebSocketLocalizacao:
    def _ws_connect(self, client, room_id, session_token):
        return client.websocket_connect(
            f"/salas/{room_id}/ws",
            cookies={f"room_guest_{room_id}": session_token,
                     "csrf_token": client.cookies.get("csrf_token", "")},
            headers={"origin": "http://testserver"},
        )

    def test_localizacao_por_websocket(self, client, storage, room):
        owner_client = TestClient(client.app)
        _definir_cookie_sala(owner_client, room["id"], "owner", room["session_token"])
        owner_client.get(f"/salas/{room['id']}/evento")
        guest, gtoken = _entrar_convidado(TestClient(client.app), storage, room,
                                          nome="Convidado WS")
        with self._ws_connect(client, room["id"], gtoken) as ws:
            ws.receive_json()
            ws.send_json(
                {"type": "location_update", "latitude": -23.5505,
                 "longitude": -46.6333, "accuracy": 10}
            )
            evento = ws.receive_json()
            assert evento["type"] == "location_updated"
            assert evento["latitude"] == -23.5505
        # Dono visualiza a posicao via API
        resp = owner_client.get(f"/salas/{room['id']}/localizacao/api/posicoes")
        assert resp.status_code == 200
        ids = [p["member_id"] for p in resp.json()["posicoes"]]
        assert guest["id"] in ids

    def test_sala_inexistente_fecha_websocket(self, client):
        try:
            with client.websocket_connect(
                "/salas/naoexiste/ws", headers={"origin": "http://testserver"}
            ) as ws:
                ws.receive_json()
            assert False
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 13. Sair da sala e logout (cookies)
# ---------------------------------------------------------------------------
class TestSessao:
    def test_sair_da_sala_remove_cookie_convidado_e_dono(self, client, storage, room):
        member, token = _entrar_convidado(client, storage, room)
        assert client.cookies.get(_sala_cookie(room["id"], "guest")) is not None
        resp = client.get(f"/salas/{room['id']}/sair", follow_redirects=False)
        assert resp.status_code == 303
        assert client.cookies.get(_sala_cookie(room["id"], "guest")) is None

        _definir_cookie_sala(client, room["id"], "owner", room["session_token"])
        assert client.cookies.get(_sala_cookie(room["id"], "owner")) is not None
        resp = client.get(f"/salas/{room['id']}/sair", follow_redirects=False)
        assert resp.status_code == 303
        assert client.cookies.get(_sala_cookie(room["id"], "owner")) is None
        resp = client.get(f"/salas/{room['id']}/evento", follow_redirects=False)
        assert resp.status_code in (303, 401)

    def test_logout_remove_sessao_admin(self, client, storage):
        _login_platform_owner(client, storage)
        assert client.cookies.get("admin_session") is not None
        csrf = _csrf(client, "/inicio")
        resp = client.post("/logout", data={"csrf_token": csrf}, follow_redirects=False)
        assert resp.status_code == 303
        assert client.cookies.get("admin_session") is None
        resp = client.get("/inicio", follow_redirects=False)
        assert resp.status_code == 303


# ---------------------------------------------------------------------------
# 14. Arquivos enviados: seguranca de servico
# ---------------------------------------------------------------------------
class TestArquivosSeguranca:
    def test_servir_foto_apenas_da_sala_correta(self, client, storage, room, platform_admin):
        admin_id = platform_admin["id"]
        sala_b = storage.create_room_with_owner("Sala B", "2025-12-01", "b", admin_id)
        member_a, _ = _entrar_convidado(client, storage, room)
        foto_a = storage.add_photo(room["id"], member_a["id"], "privada.jpg")
        member_b = storage.create_guest_member(sala_b["id"], "Membro B")
        client.cookies.set(_sala_cookie(sala_b["id"], "guest"), member_b["session_token"])
        resp = client.get(f"/salas/{room['id']}/fotos/{foto_a}")
        assert resp.status_code == 404

    def test_nome_arquivo_servidor_nao_permite_travessia(self, client, storage, room):
        member, _ = _entrar_convidado(client, storage, room)
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/fotos",
            files={"arquivo": ("../../etc/passwd", _jpg_bytes(), "image/jpeg")},
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        fotos = storage.list_room_photos(room["id"])["items"]
        nome = fotos[0]["filename"]
        assert ".." not in nome and "/" not in nome


# ---------------------------------------------------------------------------
# 15. Persistencia e integridade do banco
# ---------------------------------------------------------------------------
class TestPersistencia:
    def test_remocao_de_convidado_apaga_arquivos_e_dados(self, client, storage, room):
        _definir_cookie_sala(client, room["id"], "owner", room["session_token"])
        client.get(f"/salas/{room['id']}/evento")
        guest, _ = _entrar_convidado(TestClient(client.app), storage, room, nome="Removido")
        foto_id = storage.add_photo(room["id"], guest["id"], "foto.jpg")
        foto = storage.get_photo(room["id"], foto_id)
        caminho = Path(room_storage.UPLOAD_DIRECTORY) / room["id"] / foto["filename"]
        caminho.parent.mkdir(parents=True, exist_ok=True)
        caminho.write_bytes(b"conteudo")
        csrf = client.cookies.get("csrf_token", "")
        resp = client.post(
            f"/salas/{room['id']}/participantes/{guest['id']}/remover",
            data={"csrf_token": csrf},
            follow_redirects=False,
        )
        assert resp.status_code == 303
        membros = storage.list_room_members(room["id"])["items"]
        assert not any(m["id"] == guest["id"] for m in membros)
        assert storage.get_photo(room["id"], foto_id) is None
        assert not caminho.exists()


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
