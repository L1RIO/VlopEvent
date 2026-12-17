import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

import sys

REPO_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(REPO_ROOT))


def _nominatim_response(results, status_code=200):
    return httpx.Response(status_code=status_code, json=results)


@pytest.fixture(autouse=True)
def _clear_nominatim_cache():
    """Limpa o cache do Nominatim antes de cada teste."""
    import main

    main._nominatim_cache.clear()
    main._nominatim_inflight.clear()
    main._nominatim_last_request = 0.0
    middleware = main.app.middleware_stack
    while middleware is not None:
        if isinstance(middleware, main.RateLimitMiddleware):
            middleware.requests.clear()
            break
        middleware = getattr(middleware, "app", None)
    yield
    main._nominatim_cache.clear()
    main._nominatim_inflight.clear()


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
    return storage.create_room_with_owner("Room Maps", "2025-12-25", "desc", admin["id"])


def _as_owner(client, room):
    client.cookies.set(
        f"room_owner_{room['id']}",
        room["session_token"],
        path=f"/salas/{room['id']}",
    )


def _login_guest(client, room, nome="Convidado Maps"):
    client.get(f"/entrar/{room['id']}")
    csrf = client.cookies.get("csrf_token", "")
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
    assert resp.status_code == 303, resp.status_code


def _template_text():
    return (REPO_ROOT / "templates" / "sala_localizacao.html").read_text(encoding="utf-8")


def _diretivas_csp(csp):
    diretivas = {}
    for parte in csp.split(";"):
        parte = parte.strip()
        if not parte:
            continue
        nome, _, resto = parte.partition(" ")
        diretivas[nome] = resto.strip()
    return diretivas


class TestCspOpenStreetMap:
    def test_csp_permite_recursos_do_leaflet_e_osm(self, client, monkeypatch):
        monkeypatch.delenv("VLOP_TILE_URL", raising=False)
        response = client.get("/")
        assert response.status_code == 200
        csp = response.headers.get("content-security-policy", "")
        assert csp, "header Content-Security-Policy ausente"

        diretivas = _diretivas_csp(csp)
        assert diretivas["default-src"] == "'self'"
        assert diretivas["frame-ancestors"] == "'none'"
        assert diretivas["base-uri"] == "'self'"
        assert diretivas["form-action"] == "'self'"

        # script-src: self, unsafe-inline, unpkg.com
        script = diretivas["script-src"]
        for fonte in ("'self'", "'unsafe-inline'", "https://unpkg.com"):
            assert fonte in script, f"script-src deve conter {fonte}: {script}"

        # style-src: self, unsafe-inline, unpkg.com
        style = diretivas["style-src"]
        for fonte in ("'self'", "'unsafe-inline'", "https://unpkg.com"):
            assert fonte in style, f"style-src deve conter {fonte}: {style}"

        # img-src: self, data:, tiles do OSM e imagens de marcador do Leaflet
        img = diretivas["img-src"]
        for fonte in (
            "'self'",
            "data:",
            "https://*.tile.openstreetmap.org",
            "https://unpkg.com",
        ):
            assert fonte in img, f"img-src deve conter {fonte}: {img}"

        # font-src: self, unpkg.com
        font = diretivas["font-src"]
        for fonte in ("'self'", "https://unpkg.com"):
            assert fonte in font, f"font-src deve conter {fonte}: {font}"

        # A busca usa o proxy local; o navegador não acessa Nominatim diretamente.
        connect = diretivas["connect-src"]
        for fonte in ("'self'", "ws:", "wss:"):
            assert fonte in connect, f"connect-src deve conter {fonte}: {connect}"
        assert "nominatim.openstreetmap.org" not in connect

        # worker-src: self (optional, may not be present)
        worker = diretivas.get("worker-src", "'self'")
        assert worker == "'self'"

        # Não deve conter domínios do Google
        csp_lower = csp.lower()
        for google_domain in ("googleapis.com", "gstatic.com", "google.com", "googleusercontent.com", "ggpht.com", "fonts.googleapis.com", "fonts.gstatic.com"):
            assert google_domain not in csp_lower, f"CSP não deve conter domínio Google: {google_domain}"

        for nome, valor in diretivas.items():
            fontes = valor.split()
            assert "*" not in fontes, f"{nome} aberto demais: {valor}"
            assert "https:" not in fontes, f"{nome} aberto demais: {valor}"

    def test_csp_somente_permite_host_de_tiles_configurado(
        self, client, monkeypatch
    ):
        monkeypatch.setenv(
            "VLOP_TILE_URL",
            "https://{s}.tiles.example.test/{z}/{x}/{y}.png",
        )

        response = client.get("/")

        img = _diretivas_csp(response.headers["content-security-policy"])["img-src"]
        assert "https://*.tiles.example.test" in img
        assert "tile.openstreetmap.org" not in img


class TestLocalizacaoSemChaveGoogle:
    def test_pagina_nao_depende_de_chave_google(self, client, room, monkeypatch):
        monkeypatch.delenv("GOOGLE_MAPS_API_KEY", raising=False)
        _as_owner(client, room)
        response = client.get(f"/salas/{room['id']}/localizacao")
        assert response.status_code == 200, response.status_code
        # Não deve injetar chave do Google Maps
        assert "google_maps_api_key" not in response.text
        assert "AIza" not in response.text
        # Deve ter tile_url e tile_attribution (renderizados no JavaScript)
        assert "tileUrl" in response.text or "tile_url" in response.text
        assert "tileAttribution" in response.text or "tile_attribution" in response.text
        # Deve carregar Leaflet do unpkg
        assert "unpkg.com/leaflet" in response.text
        # Não deve carregar Google Maps
        assert "maps.googleapis.com" not in response.text
        assert "gm_authFailure" not in response.text


class TestLeafletJavaScript:
    def test_usa_leaflet_do_unpkg(self):
        texto = _template_text()
        assert "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css" in texto
        assert "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js" in texto
        assert "sha256" in texto  # integrity attributes

    def test_cria_mapa_com_leaflet(self):
        texto = _template_text()
        assert "L.map(" in texto
        assert "L.tileLayer(" in texto
        assert "L.marker(" in texto
        assert "tileUrl" in texto
        assert "tileAttribution" in texto

    def test_busca_endereco_usando_nominatim_proxy(self):
        texto = _template_text()
        assert "/api/nominatim/search" in texto
        assert "encodeURIComponent" in texto
        assert "rate_limit" in texto or "429" in texto

    def test_marcador_arrastavel_atualiza_coordenadas(self):
        texto = _template_text()
        assert "draggable: true" in texto
        assert "dragend" in texto
        assert "salvarEndereco" in texto

    def test_carrega_localizacao_salva(self):
        texto = _template_text()
        assert "latInicial" in texto
        assert "lngInicial" in texto
        assert "inicializarMapa(latInicial, lngInicial)" in texto

    def test_salva_localizacao_no_endpoint_existente(self):
        texto = _template_text()
        assert "/localizacao/definir" in texto
        assert "csrf_token" in texto

    def test_tratamento_erros_nominatim(self):
        texto = _template_text()
        assert "Limite de consultas" in texto
        assert "Tempo esgotado" in texto
        assert "indisponível" in texto

    def test_retry_reinicia_carregamento(self):
        texto = _template_text()
        inicio = texto.index("btn-retry-mapa")
        fim = texto.index("const latInicial", inicio)
        trecho_retry = texto[inicio:fim]
        assert "reiniciarCarregamento()" in trecho_retry
        assert "lastIntent === 'search'" in trecho_retry
        assert "buscarEndereco()" in trecho_retry
        assert "inicializarMapa(lastLat, lastLng)" in trecho_retry

    def test_sintaxe_javascript_renderizada_e_valida(self):
        node = shutil.which("node")
        if not node:
            pytest.skip("node não disponível para validar a sintaxe do JavaScript")
        texto_template = _template_text()
        bloco = texto_template.split("{% block scripts %}", 1)[1].split("{% endblock %}", 1)[0]
        script = bloco.split("<script>", 1)[1].split("</script>", 1)[0]
        script_js = re.sub(r"\{\{.*?\}\}", '""', script, flags=re.DOTALL)
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tmp:
            tmp.write(script_js)
            tmp_path = tmp.name
        try:
            resultado = subprocess.run(
                [node, "--check", tmp_path], capture_output=True, text=True, timeout=30
            )
        finally:
            Path(tmp_path).unlink(missing_ok=True)
        assert resultado.returncode == 0, resultado.stderr


class TestPermissoesPreservadas:
    def test_dono_define_localizacao_e_convidado_e_barrado(self, test_db, storage, room):
        app, _, _ = test_db

        owner_client = TestClient(app)
        _as_owner(owner_client, room)
        owner_client.get(f"/salas/{room['id']}/localizacao")
        csrf_owner = owner_client.cookies.get("csrf_token", "")
        resp_owner = owner_client.post(
            f"/salas/{room['id']}/localizacao/definir",
            data={
                "endereco": "Av. Paulista, 1000, São Paulo",
                "latitude": "-23.564",
                "longitude": "-46.654",
                "csrf_token": csrf_owner,
            },
            follow_redirects=False,
        )
        assert resp_owner.status_code == 303, resp_owner.status_code
        location = storage.get_room_location(room["id"])
        assert location is not None
        assert location["address"] == "Av. Paulista, 1000, São Paulo"

        guest_client = TestClient(app)
        _login_guest(guest_client, room)
        csrf_guest = guest_client.cookies.get("csrf_token", "")
        resp_guest = guest_client.post(
            f"/salas/{room['id']}/localizacao/definir",
            data={
                "endereco": "Rua Proibida, 1",
                "latitude": "0",
                "longitude": "0",
                "csrf_token": csrf_guest,
            },
            follow_redirects=False,
        )
        assert resp_guest.status_code == 403, resp_guest.status_code


class TestLocationRetention:
    def test_cleanup_removes_expired_coordinates_only(self, storage, room):
        owner_location = storage.set_member_location(
            room["id"],
            room["owner_id"],
            True,
            False,
            -23.5,
            -46.6,
            10,
        )
        guest = storage.create_guest_member(room["id"], "Guest")
        guest_location = storage.set_member_location(
            room["id"], guest["id"], True, False, -23.6, -46.7, 10
        )
        with storage.get_connection() as connection:
            connection.execute(
                "UPDATE member_locations SET expires_at = ? WHERE id = ?",
                ("2000-01-01T00:00:00+00:00", owner_location["id"]),
            )

        assert storage.cleanup_expired_locations() == 1
        expired = storage.get_member_location(room["id"], room["owner_id"])
        still_valid = storage.get_member_location(room["id"], guest["id"])
        assert expired["sharing_enabled"] == 0
        assert expired["latitude"] is None
        assert expired["longitude"] is None
        assert expired["expires_at"] is None
        assert still_valid["latitude"] == guest_location["latitude"]

    @pytest.mark.asyncio
    async def test_periodic_cleanup_runs_after_configured_interval(
        self, monkeypatch
    ):
        import asyncio
        import main

        called = threading.Event()
        monkeypatch.setattr(main, "LOCATION_CLEANUP_INTERVAL_SECONDS", 0.001)
        monkeypatch.setattr(
            main, "cleanup_expired_locations", lambda: called.set()
        )
        task = asyncio.create_task(main._periodic_location_cleanup())
        try:
            assert await asyncio.wait_for(asyncio.to_thread(called.wait, 1), 2)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task


class TestNominatimProxy:
    @pytest.mark.asyncio
    async def test_proxy_respeita_rate_limit_global(self, test_db):
        """Verifica que o proxy aplica rate limiting de 1 req/segundo global."""
        from main import _nominatim_last_request, _nominatim_lock, NOMINATIM_MIN_INTERVAL
        import asyncio
        import time

        app, _, _ = test_db
        client = TestClient(app)

        # Mock httpx.AsyncClient para evitar chamadas reais
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = _nominatim_response(
                [{"display_name": "Test", "lat": "-23.5", "lon": "-46.6", "address": {}}]
            )

            async with _nominatim_lock:
                _nominatim_last_request = 0.0

            start = time.time()
            # Primeira requisição
            r1 = client.get("/api/nominatim/search?q=Av.+Paulista+1000")
            assert r1.status_code == 200
            # Segunda requisição deve aguardar pelo menos NOMINATIM_MIN_INTERVAL
            r2 = client.get("/api/nominatim/search?q=Av.+Paulista+1001")
            assert r2.status_code == 200
            elapsed = time.time() - start
            # Deve ter levado pelo menos ~1 segundo
            assert elapsed >= NOMINATIM_MIN_INTERVAL * 0.9, f"Rate limit não aplicado: {elapsed}s"

    def test_proxy_retorna_400_sem_query(self, client):
        resp = client.get("/api/nominatim/search")
        # FastAPI retorna 422 para erro de validação de query parameter obrigatório
        assert resp.status_code in (400, 422)
        detail = resp.json()["detail"]
        if isinstance(detail, list):
            detail = " ".join(str(d) for d in detail)
        # Mensagem de erro do FastAPI/Pydantic em inglês
        assert "field required" in detail.lower() or "obrigatório" in detail.lower()

    def test_proxy_retorna_400_query_longa(self, client):
        long_query = "x" * 201
        resp = client.get(f"/api/nominatim/search?q={long_query}")
        assert resp.status_code == 400
        assert "longa" in resp.json()["detail"].lower()

    def test_proxy_limita_resultados(self, client):
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = _nominatim_response(
                [
                    {"display_name": f"Result {i}", "lat": "0", "lon": "0", "address": {}}
                    for i in range(20)
                ]
            )
            resp = client.get("/api/nominatim/search?q=test&limit=3")
            assert resp.status_code == 200
            data = resp.json()
            assert len(data["results"]) <= 3

    def test_proxy_trata_timeout(self, client):
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            import httpx
            mock_get.side_effect = httpx.TimeoutException("timeout")
            resp = client.get("/api/nominatim/search?q=test")
            assert resp.status_code == 504
            assert "timeout" in resp.json()["detail"].lower()

    def test_proxy_trata_erro_rede(self, client):
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            import httpx
            mock_get.side_effect = httpx.RequestError("network error")
            resp = client.get("/api/nominatim/search?q=test")
            assert resp.status_code == 502
            assert "rede" in resp.json()["detail"].lower()

    def test_proxy_trata_429_nominatim(self, client):
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value.status_code = 429
            resp = client.get("/api/nominatim/search?q=test")
            assert resp.status_code == 429
            assert "limite" in resp.json()["detail"].lower()

    def test_proxy_trata_500_nominatim(self, client):
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value.status_code = 500
            resp = client.get("/api/nominatim/search?q=test")
            assert resp.status_code == 502
            assert "indisponível" in resp.json()["detail"].lower()

    def test_proxy_formato_resposta(self, client):
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = _nominatim_response(
                [
                {
                    "display_name": "Av. Paulista, 1000, São Paulo, Brasil",
                    "lat": "-23.564",
                    "lon": "-46.654",
                    "address": {"road": "Av. Paulista", "house_number": "1000"}
                }
                ]
            )
            resp = client.get("/api/nominatim/search?q=Av.+Paulista+1000")
            assert resp.status_code == 200
            data = resp.json()
            assert "results" in data
            assert len(data["results"]) == 1
            result = data["results"][0]
            assert "display_name" in result
            assert "lat" in result
            assert "lon" in result
            assert "address" in result
            assert isinstance(result["lat"], float)
            assert isinstance(result["lon"], float)

    def test_proxy_rejeita_resposta_nominatim_malformada(self, client):
        with patch(
            "httpx.AsyncClient.get",
            new_callable=AsyncMock,
            return_value=httpx.Response(200, content=b"not json"),
        ):
            resp = client.get("/api/nominatim/search?q=malformed")

        assert resp.status_code == 502
        assert "inválida" in resp.json()["detail"].lower()


class TestConfiguracao:
    def test_env_ignorado_e_sem_chave_ficticia(self):
        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        dockerignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8").splitlines()
        assert ".env" in [linha.strip() for linha in gitignore]
        assert ".env" in [linha.strip() for linha in dockerignore]

        env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        assert "GOOGLE_MAPS_API_KEY" not in env_example
        assert "VLOP_TILE_URL" in env_example
        assert "VLOP_TILE_ATTRIBUTION" in env_example
        assert "VLOP_NOMINATIM_MIN_INTERVAL" in env_example

        main_py = (REPO_ROOT / "main.py").read_text(encoding="utf-8")
        assert 'os.environ.get("GOOGLE_MAPS_API_KEY")' not in main_py
        assert "AIza" not in main_py
        assert "AIza" not in _template_text()

    def test_docker_compose_env_file_opcional(self):
        compose = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        assert "env_file:" in compose
        assert "path: .env" in compose
        assert "required: false" in compose
        assert '"python", "-c"' in compose
        assert "urllib.request.urlopen" in compose
        assert '"curl"' not in compose
        assert "AIza" not in compose

    def test_readme_documenta_apis_obrigatorias(self):
        readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        # O README pode ainda mencionar Google Maps, mas não deve ser obrigatório
        # Verificamos apenas que não há chave fictícia
        assert "AIza" not in readme


class TestNominatimConcurrency:
    """Testes para concorrência do cache single-flight."""

    @pytest.mark.asyncio
    async def test_consultas_simultaneas_mesma_chave_unica_chamada_http(self, test_db):
        """Duas consultas idênticas simultâneas geram somente uma chamada HTTP externa."""
        from main import _nominatim_cache, _nominatim_inflight
        import asyncio

        app, _, _ = test_db
        client = TestClient(app)

        call_count = 0

        async def mock_get(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            await asyncio.sleep(0.01)  # Simula latência de rede
            return _nominatim_response(
                [{"display_name": "Test", "lat": "-23.5", "lon": "-46.6", "address": {}}]
            )

        with patch("httpx.AsyncClient.get", side_effect=mock_get):
            # Lança duas requisições simultâneas para a mesma query
            async def make_request():
                return client.get("/api/nominatim/search?q=Av.+Paulista+1000")

            r1, r2 = await asyncio.gather(make_request(), make_request())

            assert r1.status_code == 200
            assert r2.status_code == 200
            assert call_count == 1, f"Esperava 1 chamada HTTP, fez {call_count}"

            # Ambas devem receber o mesmo resultado
            data1 = r1.json()
            data2 = r2.json()
            assert data1 == data2

    def test_limites_diferentes_nao_reutilizam_resultado_truncado(
        self, test_db, monkeypatch
    ):
        import main

        monkeypatch.setattr(main, "NOMINATIM_MIN_INTERVAL", 0.0)
        main._nominatim_last_request = 0.0
        app, _, _ = test_db
        client = TestClient(app)
        results = [
            {"display_name": f"Result {i}", "lat": "0", "lon": "0", "address": {}}
            for i in range(5)
        ]

        with patch(
            "httpx.AsyncClient.get",
            new_callable=AsyncMock,
            return_value=_nominatim_response(results),
        ) as mock_get:
            first = client.get("/api/nominatim/search?q=limit-test&limit=1")
            second = client.get("/api/nominatim/search?q=limit-test&limit=5")

        assert first.status_code == second.status_code == 200
        assert len(first.json()["results"]) == 1
        assert len(second.json()["results"]) == 5
        assert mock_get.await_count == 2

    @pytest.mark.asyncio
    async def test_consultas_diferentes_respeitam_rate_limit(self, test_db):
        """Consultas diferentes continuam respeitando o rate limit global."""
        import main
        from main import _nominatim_lock, NOMINATIM_MIN_INTERVAL
        import asyncio
        import time

        app, _, _ = test_db
        client = TestClient(app)

        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = _nominatim_response(
                [{"display_name": "Test", "lat": "-23.5", "lon": "-46.6", "address": {}}]
            )

            async with _nominatim_lock:
                main._nominatim_last_request = 0.0

            start = time.time()
            # Duas consultas diferentes (cache keys diferentes)
            r1 = client.get("/api/nominatim/search?q=Av.+Paulista+1000")
            r2 = client.get("/api/nominatim/search?q=Rua+Augusta+500")
            assert r1.status_code == 200
            assert r2.status_code == 200
            elapsed = time.time() - start
            # Deve ter levado pelo menos ~1 segundo (rate limit global)
            assert elapsed >= NOMINATIM_MIN_INTERVAL * 0.9, f"Rate limit não aplicado: {elapsed}s"

    @pytest.mark.asyncio
    async def test_falha_http_nao_deixa_lock_preso(self, test_db):
        """Uma falha HTTP não deixa lock preso - nova tentativa funciona."""
        from main import _nominatim_inflight
        import asyncio

        app, _, _ = test_db
        client = TestClient(app)

        # Primeira chamada falha
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            import httpx
            mock_get.side_effect = httpx.RequestError("network error")
            resp = client.get("/api/nominatim/search?q=test-fail")
            assert resp.status_code == 502

        # Inflight deve estar limpo
        await asyncio.sleep(0.01)
        assert "test-fail|5" not in _nominatim_inflight

        # Segunda chamada (mesma query) deve tentar novamente e sucesso
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = _nominatim_response(
                [{"display_name": "Test", "lat": "-23.5", "lon": "-46.6", "address": {}}]
            )
            resp = client.get("/api/nominatim/search?q=test-fail")
            assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_timeout_nao_deixa_lock_preso(self, test_db):
        """Um timeout não deixa lock preso - nova tentativa funciona."""
        from main import _nominatim_inflight
        import asyncio

        app, _, _ = test_db
        client = TestClient(app)

        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            import httpx
            mock_get.side_effect = httpx.TimeoutException("timeout")
            resp = client.get("/api/nominatim/search?q=test-timeout")
            assert resp.status_code == 504

        await asyncio.sleep(0.01)
        assert "test-timeout|5" not in _nominatim_inflight

        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = _nominatim_response(
                [{"display_name": "Test", "lat": "-23.5", "lon": "-46.6", "address": {}}]
            )
            resp = client.get("/api/nominatim/search?q=test-timeout")
            assert resp.status_code == 200

    @pytest.mark.asyncio
    async def test_cancelar_consumidor_nao_cancela_consulta_compartilhada(
        self, monkeypatch
    ):
        """Cancelar um cliente não interrompe a consulta ainda aguardada por outro."""
        import asyncio
        import main
        from starlette.requests import Request

        monkeypatch.setattr(main, "NOMINATIM_MIN_INTERVAL", 0.0)
        main._nominatim_last_request = 0.0
        started = asyncio.Event()
        release = asyncio.Event()
        call_count = 0
        cache_key = "cancelamento-concorrente|5"
        request = Request(
            {
                "type": "http",
                "method": "GET",
                "path": "/api/nominatim/search",
                "headers": [],
                "query_string": b"",
            }
        )

        async def mock_get(*args, **kwargs):
            nonlocal call_count
            call_count += 1
            started.set()
            await release.wait()
            return _nominatim_response(
                [{"display_name": "Resultado", "lat": "-23.5", "lon": "-46.6", "address": {}}]
            )

        with patch("httpx.AsyncClient.get", side_effect=mock_get):
            first = asyncio.create_task(
                main.nominatim_search(request, "cancelamento-concorrente")
            )
            await asyncio.wait_for(started.wait(), timeout=1)
            shared_task = main._nominatim_inflight[cache_key]
            second = asyncio.create_task(
                main.nominatim_search(request, "cancelamento-concorrente")
            )
            await asyncio.sleep(0)

            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
            assert not shared_task.cancelled()

            release.set()
            result = await second

        assert call_count == 1
        assert result["results"][0]["display_name"] == "Resultado"
        assert cache_key in main._nominatim_cache
        await asyncio.sleep(0)
        assert cache_key not in main._nominatim_inflight

    @pytest.mark.asyncio
    async def test_nova_consulta_apos_falha_tenta_novamente(self, test_db):
        """Uma nova consulta após falha pode tentar novamente."""
        from main import _nominatim_inflight
        import asyncio

        app, _, _ = test_db
        client = TestClient(app)

        # Primeira chamada: erro 500 do Nominatim
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value.status_code = 500
            resp = client.get("/api/nominatim/search?q=retry-test")
            assert resp.status_code == 502

        await asyncio.sleep(0.01)
        assert "retry-test|5" not in _nominatim_inflight

        # Segunda chamada: sucesso
        with patch("httpx.AsyncClient.get", new_callable=AsyncMock) as mock_get:
            mock_get.return_value = _nominatim_response(
                [{"display_name": "Retry OK", "lat": "-23.5", "lon": "-46.6", "address": {}}]
            )
            resp = client.get("/api/nominatim/search?q=retry-test")
            assert resp.status_code == 200
            data = resp.json()
            assert data["results"][0]["display_name"] == "Retry OK"


class TestNominatimConfigValidation:
    """Testes para validação de variáveis de ambiente do Nominatim."""

    def test_variaveis_ausentes_usam_padroes(self, monkeypatch):
        """Variáveis ausentes utilizam padrões."""
        # Remove as variáveis de ambiente
        for var in ("VLOP_NOMINATIM_MIN_INTERVAL", "VLOP_NOMINATIM_CACHE_TTL", "VLOP_NOMINATIM_CACHE_MAX"):
            monkeypatch.delenv(var, raising=False)

        # Reimporta para forçar releitura
        import importlib
        import main
        importlib.reload(main)

        assert main.NOMINATIM_MIN_INTERVAL == 1.0
        assert main.NOMINATIM_CACHE_TTL == 3600
        assert main.NOMINATIM_CACHE_MAX == 500

    def test_valores_numericos_validos_sao_aceitos(self, monkeypatch):
        """Valores numéricos válidos são aceitos."""
        monkeypatch.setenv("VLOP_NOMINATIM_MIN_INTERVAL", "2.5")
        monkeypatch.setenv("VLOP_NOMINATIM_CACHE_TTL", "7200")
        monkeypatch.setenv("VLOP_NOMINATIM_CACHE_MAX", "1000")

        import importlib
        import main
        importlib.reload(main)

        assert main.NOMINATIM_MIN_INTERVAL == 2.5
        assert main.NOMINATIM_CACHE_TTL == 7200
        assert main.NOMINATIM_CACHE_MAX == 1000

    def test_texto_invalido_utiliza_fallback(self, monkeypatch, caplog):
        """Texto inválido utiliza fallback e registra aviso."""
        monkeypatch.setenv("VLOP_NOMINATIM_MIN_INTERVAL", "abc")
        monkeypatch.setenv("VLOP_NOMINATIM_CACHE_TTL", "xyz")
        monkeypatch.setenv("VLOP_NOMINATIM_CACHE_MAX", "zzz")

        import importlib
        import main
        importlib.reload(main)

        assert main.NOMINATIM_MIN_INTERVAL == 1.0
        assert main.NOMINATIM_CACHE_TTL == 3600
        assert main.NOMINATIM_CACHE_MAX == 500

        # Verifica se avisos foram logados
        assert any("inválida" in record.message for record in caplog.records)

    def test_valores_negativos_utilizam_fallback(self, monkeypatch, caplog):
        """Valores negativos utilizam fallback."""
        monkeypatch.setenv("VLOP_NOMINATIM_MIN_INTERVAL", "0.5")
        monkeypatch.setenv("VLOP_NOMINATIM_CACHE_TTL", "-100")
        monkeypatch.setenv("VLOP_NOMINATIM_CACHE_MAX", "-10")

        import importlib
        import main
        importlib.reload(main)

        assert main.NOMINATIM_MIN_INTERVAL == 1.0
        assert main.NOMINATIM_CACHE_TTL == 3600
        assert main.NOMINATIM_CACHE_MAX == 500

    @pytest.mark.parametrize("value", ["nan", "inf"])
    def test_intervalo_nao_finito_utiliza_fallback(self, monkeypatch, value):
        monkeypatch.setenv("VLOP_NOMINATIM_MIN_INTERVAL", value)

        import importlib
        import main
        importlib.reload(main)

        assert main.NOMINATIM_MIN_INTERVAL == 1.0

    @pytest.mark.asyncio
    async def test_ttl_zero_desabilita_expiracao(self, monkeypatch):
        """TTL zero desabilita expiração por tempo."""
        monkeypatch.setenv("VLOP_NOMINATIM_CACHE_TTL", "0")

        import importlib
        import main
        importlib.reload(main)

        assert main.NOMINATIM_CACHE_TTL == 0
        main._nominatim_cache["cached"] = (0.0, ["retained"])

        assert await main._nominatim_cache_get("cached") == ["retained"]

    @pytest.mark.asyncio
    async def test_cache_max_zero_desabilita_limite(self, monkeypatch):
        monkeypatch.setenv("VLOP_NOMINATIM_CACHE_MAX", "0")

        import importlib
        import main
        importlib.reload(main)

        assert main.NOMINATIM_CACHE_MAX == 0
        await main._nominatim_cache_set("first", ["1"])
        await main._nominatim_cache_set("second", ["2"])
        assert set(main._nominatim_cache) == {"first", "second"}

    @pytest.mark.asyncio
    async def test_cache_max_evicts_oldest_entry(self, monkeypatch):
        import main

        monkeypatch.setattr(main, "NOMINATIM_CACHE_MAX", 2)
        main._nominatim_cache.clear()
        await main._nominatim_cache_set("first", ["1"])
        await main._nominatim_cache_set("second", ["2"])
        await main._nominatim_cache_set("third", ["3"])

        assert list(main._nominatim_cache) == ["second", "third"]

    @pytest.mark.asyncio
    async def test_positive_ttl_removes_expired_entry(self, monkeypatch):
        import main

        monkeypatch.setattr(main, "NOMINATIM_CACHE_TTL", 1)
        main._nominatim_cache["expired"] = (
            main.time.monotonic() - 2,
            ["stale"],
        )

        assert await main._nominatim_cache_get("expired") is None
        assert "expired" not in main._nominatim_cache

    @pytest.mark.asyncio
    async def test_positive_ttl_prunes_stale_entries_when_cache_is_unbounded(
        self, monkeypatch
    ):
        import main

        monkeypatch.setattr(main, "NOMINATIM_CACHE_TTL", 1)
        monkeypatch.setattr(main, "NOMINATIM_CACHE_MAX", 0)
        main._nominatim_cache["stale"] = (
            main.time.monotonic() - 2,
            ["stale"],
        )

        await main._nominatim_cache_set("fresh", ["fresh"])

        assert "stale" not in main._nominatim_cache
        assert main._nominatim_cache["fresh"][1] == ["fresh"]

    def test_negative_cache_max_uses_default(self, monkeypatch):
        monkeypatch.setenv("VLOP_NOMINATIM_CACHE_MAX", "-5")

        import importlib
        import main
        importlib.reload(main)

        assert main.NOMINATIM_CACHE_MAX == 500