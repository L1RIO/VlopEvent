import asyncio
import hmac
import httpx
import io
import json
import logging
import math
import os
import re
import secrets
import sqlite3
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import quote, urlsplit

import qrcode
from dotenv import load_dotenv
from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.middleware.base import BaseHTTPMiddleware

import room_storage
from room_storage import (
    DEFAULT_LOCATION_PERMISSIONS,
    add_document,
    add_message,
    add_photo,
    authenticate_admin,
    cleanup_expired_locations,
    complete_admin_activation,
    count_unread_messages,
    create_admin_activation,
    create_admin_session,
    create_event_room,
    create_initial_admin,
    create_guest_member,
    create_notification,
    create_room_with_owner,
    delete_admin_session,
    delete_document,
    delete_message,
    delete_photo,
    generate_convite,
    get_admin_activation,
    get_admin_by_session,
    get_document,
    get_location_permissions,
    get_member,
    get_member_avatar,
    get_member_location,
    get_notifications,
    get_photo,
    get_room,
    get_room_by_code,
    get_room_full,
    get_room_location,
    get_room_member_for_admin,
    get_viewable_locations,
    has_admin_users,
    initialize_storage,
    list_convites,
    list_room_documents,
    list_room_members,
    list_room_messages,
    list_room_photos,
    list_rooms_for_admin,
    mark_all_messages_read,
    mark_all_notifications_read,
    mark_notification_read,
    remove_guest_member,
    revoke_convite,
    set_location_permission,
    set_member_helper,
    write_audit_log,
    get_audit_logs,
    set_member_location,
    set_room_location,
    stop_member_location,
    update_member_avatar,
    update_room_access,
    update_room_details,
    validate_room_access,
)

load_dotenv()

DEFAULT_TILE_URL = "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
LOCATION_CLEANUP_INTERVAL_SECONDS = 24 * 60 * 60
LOGGER = logging.getLogger(__name__)


def _configured_tile_url():
    return os.environ.get("VLOP_TILE_URL", DEFAULT_TILE_URL)


def _configured_tile_csp_source():
    tile_url = _configured_tile_url()
    template = urlsplit(tile_url)
    if template.username or template.password:
        raise ValueError("VLOP_TILE_URL não pode incluir credenciais.")

    has_subdomain = "{s}" in template.netloc
    if has_subdomain and (
        template.netloc.count("{s}") != 1
        or not template.netloc.startswith("{s}.")
    ):
        raise ValueError("O marcador {s} deve ser o primeiro rótulo do host.")

    expanded_url = (
        tile_url.replace("{s}", "subdomain")
        .replace("{z}", "0")
        .replace("{x}", "0")
        .replace("{y}", "0")
    )
    if "{" in expanded_url or "}" in expanded_url:
        raise ValueError("VLOP_TILE_URL contém marcadores não suportados.")

    parsed = urlsplit(expanded_url)
    if parsed.scheme != "https" or not parsed.hostname:
        raise ValueError("VLOP_TILE_URL deve usar HTTPS e um host válido.")

    host = parsed.hostname
    if "*" in host:
        raise ValueError("VLOP_TILE_URL não pode definir curingas no host.")
    if has_subdomain:
        if not host.startswith("subdomain."):
            raise ValueError("O marcador {s} deve representar um subdomínio.")
        host = f"*.{host[len('subdomain.'):]}"

    port = f":{parsed.port}" if parsed.port is not None else ""
    return f"https://{host}{port}"


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-XSS-Protection"] = "1; mode=block"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(self)"
        if request.url.scheme == "https":
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        tile_csp_source = _configured_tile_csp_source()
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline' https://unpkg.com; "
            "style-src 'self' 'unsafe-inline' https://unpkg.com; "
            f"img-src 'self' data: {tile_csp_source} https://unpkg.com; "
            "font-src 'self' https://unpkg.com; "
            "connect-src 'self' ws: wss:; "
            "frame-ancestors 'none'; "
            "base-uri 'self'; "
            "form-action 'self'"
        )
        return response


class RateLimitMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, requests_per_minute: int = 30):
        super().__init__(app)
        self.requests_per_minute = requests_per_minute
        self.requests = defaultdict(list)

    async def dispatch(self, request: Request, call_next):
        if request.url.path in ("/login", "/configurar-admin", "/confirmar-acesso", "/ativar-admin"):
            client_ip = request.client.host if request.client else "unknown"
            now = time.time()
            self.requests[client_ip] = [
                req_time for req_time in self.requests[client_ip] if now - req_time < 60
            ]
            if len(self.requests[client_ip]) >= self.requests_per_minute:
                return Response("Muitas tentativas. Tente novamente em alguns minutos.", status_code=429)
            self.requests[client_ip].append(now)
        return await call_next(request)


# --- Configuracao de rate limiting do WebSocket ---
# Limite de mensagens por janela de tempo por participante (sala + membro).
# Valores conservadores por default. Ajustavel via variaveis de ambiente.
WS_MAX_MESSAGES_PER_WINDOW = int(os.getenv("VLOP_WS_MAX_MESSAGES_PER_WINDOW", "60"))
WS_WINDOW_SECONDS = int(os.getenv("VLOP_WS_WINDOW_SECONDS", "60"))
WS_MAX_MESSAGE_SIZE = int(os.getenv("VLOP_WS_MAX_MESSAGE_SIZE", "2048"))
WS_MAX_TEXT_SIZE = int(os.getenv("VLOP_WS_MAX_TEXT_SIZE", "1000"))

def _parse_env_int(name: str, default: int, min_val: int = 0) -> int:
    """Parse environment variable as int with validation and fallback."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
        if value < min_val:
            import logging
            logging.warning(f"Configuração inválida para {name}: {value} < {min_val}, usando padrão {default}")
            return default
        return value
    except ValueError:
        import logging
        logging.warning(f"Configuração inválida para {name}: '{raw}', usando padrão {default}")
        return default


def _parse_env_float(name: str, default: float, min_val: float = 0.0) -> float:
    """Parse environment variable as float with validation and fallback."""
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw.strip())
        if not math.isfinite(value) or value < min_val:
            import logging
            logging.warning(f"Configuração inválida para {name}: {raw!r}, usando padrão {default}")
            return default
        return value
    except ValueError:
        import logging
        logging.warning(f"Configuração inválida para {name}: '{raw}', usando padrão {default}")
        return default


# --- Nominatim (OpenStreetMap) rate limiting ---
# Política oficial: máx. 1 requisição/segundo.
# Este limite é aplicado POR PROCESSO (in-memory). Em deployments multi-worker
# (ex.: uvicorn --workers N), cada worker mantém seu próprio contador.
# Recomenda-se rodar com um único worker (padrão) para respeitar a política global.
# Para limitar globalmente entre workers, seria necessário Redis ou armazenamento compartilhado.
NOMINATIM_MIN_INTERVAL = _parse_env_float("VLOP_NOMINATIM_MIN_INTERVAL", 1.0, 1.0)
_nominatim_last_request: float = 0.0
_nominatim_lock = asyncio.Lock()

# --- Nominatim cache ---
# Cache em memória para evitar chamadas duplicadas ao Nominatim.
# Normaliza a query (lowercase, strip) para agrupar consultas equivalentes.
# TTL configurável via VLOP_NOMINATIM_CACHE_TTL (padrão 3600s = 1h).
# Limite máximo de entradas via VLOP_NOMINATIM_CACHE_MAX (padrão 500).
# TTL zero desabilita expiração (entradas nunca expiram por tempo).
# Cache máximo zero desabilita o limite de entradas; valores negativos usam o padrão.
NOMINATIM_CACHE_TTL = _parse_env_int("VLOP_NOMINATIM_CACHE_TTL", 3600, 0)
NOMINATIM_CACHE_MAX = _parse_env_int("VLOP_NOMINATIM_CACHE_MAX", 500, 0)
_nominatim_cache: dict[str, tuple[float, list]] = {}
_nominatim_cache_lock = asyncio.Lock()

# Single-flight: mapeia chave de cache -> Task com resultado da consulta em andamento
_nominatim_inflight: dict[str, asyncio.Task] = {}
_nominatim_inflight_lock = asyncio.Lock()


def _nominatim_cache_key(q: str) -> str:
    """Normaliza a query para chave de cache: lowercase, strip, colapsa espaços múltiplos."""
    return " ".join(q.strip().lower().split())


async def _nominatim_cache_get(key: str) -> list | None:
    """Retorna resultado do cache se válido, senão None."""
    async with _nominatim_cache_lock:
        entry = _nominatim_cache.get(key)
        if entry is None:
            return None
        timestamp, results = entry
        if (
            NOMINATIM_CACHE_TTL > 0
            and time.monotonic() - timestamp > NOMINATIM_CACHE_TTL
        ):
            _nominatim_cache.pop(key, None)
            return None
        return results


async def _nominatim_cache_set(key: str, results: list) -> None:
    """Armazena resultado no cache, evictando entradas antigas se necessário."""
    async with _nominatim_cache_lock:
        now = time.monotonic()
        if NOMINATIM_CACHE_TTL > 0:
            expired_keys = [
                cache_key
                for cache_key, (timestamp, _) in _nominatim_cache.items()
                if now - timestamp > NOMINATIM_CACHE_TTL
            ]
            for expired_key in expired_keys:
                _nominatim_cache.pop(expired_key, None)
        if (
            NOMINATIM_CACHE_MAX > 0
            and key not in _nominatim_cache
            and len(_nominatim_cache) >= NOMINATIM_CACHE_MAX
        ):
            # Remove a entrada mais antiga (FIFO simples)
            oldest_key = next(iter(_nominatim_cache))
            _nominatim_cache.pop(oldest_key, None)
        _nominatim_cache[key] = (now, results)


class WebSocketRateLimiter:
    """Limita o numero de mensagens recebidas por participante em uma janela deslizante."""

    def __init__(self, max_messages: int, window_seconds: int):
        self.max_messages = max_messages
        self.window_seconds = window_seconds
        self._timestamps: list[float] = []

    def allow(self) -> bool:
        now = time.time()
        cutoff = now - self.window_seconds
        self._timestamps = [t for t in self._timestamps if t > cutoff]
        if len(self._timestamps) >= self.max_messages:
            return False
        self._timestamps.append(now)
        return True


# rate_limiters[(room_id, member_id)] -> WebSocketRateLimiter
ws_rate_limiters: dict[tuple[str, str], WebSocketRateLimiter] = {}

# member_connections[member_id] -> set of (room_id, WebSocket) tuples
member_connections: dict[str, set] = {}


def _ws_limiter_key(room_id: str, member_id: str) -> tuple[str, str]:
    return (room_id, member_id)


def _get_ws_limiter(room_id: str, member_id: str) -> WebSocketRateLimiter:
    key = _ws_limiter_key(room_id, member_id)
    limiter = ws_rate_limiters.get(key)
    if limiter is None:
        limiter = WebSocketRateLimiter(WS_MAX_MESSAGES_PER_WINDOW, WS_WINDOW_SECONDS)
        ws_rate_limiters[key] = limiter
    return limiter


def _track_ws_connection(member_id: str, room_id: str, websocket: WebSocket) -> None:
    member_connections.setdefault(member_id, set()).add((room_id, websocket))


def _untrack_ws_connection(member_id: str, room_id: str, websocket: WebSocket) -> None:
    conns = member_connections.get(member_id)
    if conns is not None:
        conns.discard((room_id, websocket))
        if not conns:
            member_connections.pop(member_id, None)
    room_conns = room_websockets.get(room_id)
    if room_conns is not None:
        room_conns.discard(websocket)
        if not room_conns:
            room_websockets.pop(room_id, None)


async def revoke_ws_connections_for_member(member_id: str, room_id: str | None = None) -> int:
    """Encerra todas as conexoes WebSocket de um membro (opcionalmente limitado a uma sala)."""
    conns = list(member_connections.get(member_id, set()))
    if room_id is not None:
        conns = [c for c in conns if c[0] == room_id]
    count = 0
    for r_id, ws in conns:
        try:
            await ws.close(code=4403)
        except Exception:
            pass
        count += 1
        _untrack_ws_connection(member_id, r_id, ws)
    return count


ROOT_DIRECTORY = Path(__file__).resolve().parent
STATIC_DIRECTORY = ROOT_DIRECTORY / "static"
TEMPLATES_DIRECTORY = ROOT_DIRECTORY / "templates"
COOKIE_MAX_AGE = 60 * 60 * 24 * 30
MAX_IMAGE_SIZE = 8 * 1024 * 1024
MAX_DOCUMENT_SIZE = 8 * 1024 * 1024
CSRF_TOKEN_BYTES = 32
CSRF_COOKIE_NAME = "csrf_token"
IMAGE_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}


def _request_is_secure(request: Request) -> bool:
    if os.getenv('VLOP_FORCE_SECURE_COOKIES', '').lower() in ('1', 'true', 'yes'):
        return True
    if os.getenv('VLOP_TRUSTED_PROXY', '').lower() in ('1', 'true', 'yes'):
        forwarded = request.headers.get('x-forwarded-proto', '')
        if forwarded.lower().split(',')[0].strip() == 'https':
            return True
    return request.url.scheme == 'https'


def _generate_csrf_token() -> str:
    return secrets.token_urlsafe(CSRF_TOKEN_BYTES)


def _get_csrf_token(request: Request) -> str:
    token = request.cookies.get(CSRF_COOKIE_NAME)
    if not token:
        token = _generate_csrf_token()
    return token


def _set_csrf_cookie(response: Response, request: Request, token: str):
    response.set_cookie(
        key=CSRF_COOKIE_NAME,
        value=token,
        max_age=COOKIE_MAX_AGE,
        path="/",
        httponly=True,
        secure=_request_is_secure(request),
        samesite="lax",
    )


def _validate_csrf_token(request: Request, form_token: str) -> bool:
    cookie_token = request.cookies.get(CSRF_COOKIE_NAME)
    if not cookie_token or not form_token:
        return False
    return hmac.compare_digest(cookie_token, form_token)


@asynccontextmanager
async def lifespan(_app):
    STATIC_DIRECTORY.mkdir(parents=True, exist_ok=True)
    TEMPLATES_DIRECTORY.mkdir(parents=True, exist_ok=True)
    Path(room_storage.UPLOAD_DIRECTORY).mkdir(parents=True, exist_ok=True)
    initialize_storage()
    cleanup_expired_locations()
    cleanup_task = asyncio.create_task(_periodic_location_cleanup())
    try:
        yield
    finally:
        cleanup_task.cancel()
        try:
            await cleanup_task
        except asyncio.CancelledError:
            pass


async def _periodic_location_cleanup():
    while True:
        await asyncio.sleep(LOCATION_CLEANUP_INTERVAL_SECONDS)
        try:
            await asyncio.to_thread(cleanup_expired_locations)
        except sqlite3.Error:
            LOGGER.exception("Periodic cleanup of expired locations failed.")


app = FastAPI(title="Gestão de Eventos", lifespan=lifespan)
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RateLimitMiddleware, requests_per_minute=30)
STATIC_DIRECTORY.mkdir(parents=True, exist_ok=True)
TEMPLATES_DIRECTORY.mkdir(parents=True, exist_ok=True)
app.mount("/static", StaticFiles(directory=STATIC_DIRECTORY), name="static")
templates = Jinja2Templates(directory=TEMPLATES_DIRECTORY)
room_websockets = {}


def _session_cookie_name(room_id, role):
    return f"room_{role}_{room_id}"


def _set_session_cookie(response, request, room_id, role, session_token):
    response.set_cookie(
        key=_session_cookie_name(room_id, role),
        value=session_token,
        max_age=COOKIE_MAX_AGE,
        path=f"/salas/{room_id}",
        httponly=True,
        secure=_request_is_secure(request),
        samesite="lax",
    )


def _set_admin_cookie(response, request, session_token):
    response.set_cookie(
        key="admin_session",
        value=session_token,
        max_age=COOKIE_MAX_AGE,
        path="/",
        httponly=True,
        secure=_request_is_secure(request),
        samesite="lax",
    )


def _admin_from_cookies(cookies):
    session_token = cookies.get("admin_session")
    return get_admin_by_session(session_token) if session_token else None


def _current_admin(request):
    return _admin_from_cookies(request.cookies)


def _get_room_member_from_cookies(cookies, room_id):
    admin = _admin_from_cookies(cookies)
    if admin is not None:
        member = get_room_member_for_admin(room_id, admin["id"])
        if member is not None:
            return member

    for role in ("owner", "guest"):
        session_token = cookies.get(_session_cookie_name(room_id, role))
        if session_token:
            member = get_member(room_id, session_token)
            if member is not None:
                return member
    return None


def _get_room_member(request, room_id):
    return _get_room_member_from_cookies(request.cookies, room_id)


def _remove_room_websocket(room_id, websocket):
    connections = room_websockets.get(room_id)
    if connections is None:
        return
    connections.discard(websocket)
    if not connections:
        room_websockets.pop(room_id, None)


async def _broadcast_room_event(room_id, event):
    connections = tuple(room_websockets.get(room_id, ()))
    for websocket in connections:
        try:
            if _get_room_member_from_cookies(websocket.cookies, room_id) is None:
                await websocket.close(code=4403)
                _remove_room_websocket(room_id, websocket)
                continue
            await websocket.send_json(event)
        except (RuntimeError, WebSocketDisconnect):
            _remove_room_websocket(room_id, websocket)


async def _broadcast_location_event(room_id, event, allowed_member_ids):
    connections = tuple(room_websockets.get(room_id, ()))
    for websocket in connections:
        try:
            member = _get_room_member_from_cookies(websocket.cookies, room_id)
            if member is None or member["id"] not in allowed_member_ids:
                continue
            await websocket.send_json(event)
        except (RuntimeError, WebSocketDisconnect):
            _remove_room_websocket(room_id, websocket)


def _require_room_member(request, room_id):
    member = _get_room_member(request, room_id)
    if member is None:
        raise HTTPException(status_code=401, detail="Confirme o acesso à sala.")
    return member


def _require_room_manager(request, room_id):
    member = _require_room_member(request, room_id)
    if member["role"] not in ("owner", "admin"):
        raise HTTPException(
            status_code=403,
            detail="Esta ação é permitida apenas ao dono ou a um ADM.",
        )
    return member


def _require_room_owner(request, room_id):
    member = _require_room_member(request, room_id)
    if member["role"] != "owner":
        raise HTTPException(
            status_code=403,
            detail="Esta ação é permitida apenas ao dono da sala.",
        )
    return member


def _require_admin(request):
    admin = _current_admin(request)
    if admin is None:
        raise HTTPException(status_code=401, detail="Faça login na plataforma.")
    return admin


def _require_platform_owner(request):
    admin = _require_admin(request)
    if not admin.get("is_platform_owner"):
        raise HTTPException(
            status_code=403,
            detail="Acesso restrito ao dono da plataforma.",
        )
    return admin


def _valid_coords(latitude, longitude):
    try:
        lat = float(latitude)
        lng = float(longitude)
    except (TypeError, ValueError):
        return False
    return -90 <= lat <= 90 and -180 <= lng <= 180


def _is_valid_date(value: str) -> bool:
    try:
        date.fromisoformat(value.strip())
        return True
    except (ValueError, AttributeError):
        return False


def _member_can_view_category(role, category, viewable_by):
    if viewable_by == "todos":
        return True
    if viewable_by == "equipe":
        return role in ("owner", "admin")
    if viewable_by == "dono":
        return role == "owner"
    return False


def _remove_stored_file(room_id, filename):
    if filename:
        path = Path(room_storage.UPLOAD_DIRECTORY) / room_id / filename
        if path.exists():
            path.unlink()


def _notify_new_message(room_id, sender_id, sender_name):
    members = list_room_members(room_id)["items"]
    for m in members:
        if m["id"] == sender_id:
            continue
        create_notification(
            room_id,
            m["id"],
            "mensagem",
            "Nova mensagem",
            f"{sender_name} enviou uma nova mensagem.",
        )


def _configurar_admin_page(request, error=None, status_code=200):
    csrf_token = _get_csrf_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="configurar_admin.html",
        context={
            "request": request,
            "error": error,
            "csrf_token": csrf_token,
        },
        status_code=status_code,
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


def _criar_evento_page(request, error=None, status_code=200, **values):
    csrf_token = _get_csrf_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="gerar_sala.html",
        context={
            "request": request,
            "error": error,
            "csrf_token": csrf_token,
            "values": values,
        },
        status_code=status_code,
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


def _login_page(request, room_id=None, room=None, error=None, status_code=200):
    csrf_token = _get_csrf_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="confirmar_acesso.html",
        context={
            "request": request,
            "room_id": room_id,
            "room": room,
            "room_name": room["name"] if room else None,
            "error": error,
            "csrf_token": csrf_token,
        },
        status_code=status_code,
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


def _render_convite(request, room, error=None, status_code=200):
    csrf_token = _get_csrf_token(request)
    base = (
        os.environ.get("PUBLIC_BASE_URL")
        or os.environ.get("BASE_URL")
        or str(request.base_url).rstrip("/")
    )
    public_base_url_set = bool(os.environ.get("PUBLIC_BASE_URL"))
    invite_url = f"{base}/entrar/{room['id']}"
    qr_url = f"/salas/{room['id']}/qrcode"
    whatsapp_text = f"{room['name']} - {invite_url}"
    whatsapp_url = "https://wa.me/?text=" + quote(whatsapp_text, safe="")
    response = templates.TemplateResponse(
        request=request,
        name="convite_criado.html",
        context={
            "request": request,
            "room": room,
            "invite_url": invite_url,
            "qr_url": qr_url,
            "whatsapp_url": whatsapp_url,
            "csrf_token": csrf_token,
            "error": error,
            "public_base_url_set": public_base_url_set,
        },
        status_code=status_code,
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


def _valid_username(value):
    return bool(re.fullmatch(r"[a-zA-Z0-9._-]{3,32}", value))


def _activation_page(request, activation, error=None, status_code=200):
    csrf_token = _get_csrf_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="ativar_admin.html",
        context={
            "request": request,
            "activation": activation,
            "error": error,
            "csrf_token": csrf_token,
        },
        status_code=status_code,
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


def _validated_image_extension(content):
    if content.startswith(b"\xff\xd8\xff"):
        return IMAGE_TYPES["image/jpeg"]
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return IMAGE_TYPES["image/png"]
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return IMAGE_TYPES["image/webp"]
    return None


async def _save_image(room_id, upload):
    content = await upload.read(MAX_IMAGE_SIZE + 1)
    if len(content) > MAX_IMAGE_SIZE:
        raise HTTPException(status_code=413, detail="A imagem deve ter no máximo 8 MB.")
    extension = _validated_image_extension(content)
    if extension is None:
        raise HTTPException(
            status_code=415,
            detail="Envie uma imagem JPG, PNG ou WEBP válida.",
        )

    room_directory = Path(room_storage.UPLOAD_DIRECTORY) / room_id
    room_directory.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}{extension}"
    (room_directory / filename).write_bytes(content)
    return filename


async def _save_pdf(room_id, upload):
    content = await upload.read(MAX_DOCUMENT_SIZE + 1)
    if len(content) > MAX_DOCUMENT_SIZE:
        raise HTTPException(status_code=413, detail="O documento deve ter no máximo 8 MB.")
    if not content.startswith(b"%PDF-"):
        raise HTTPException(status_code=415, detail="Envie um arquivo PDF válido.")

    room_directory = Path(room_storage.UPLOAD_DIRECTORY) / room_id
    room_directory.mkdir(parents=True, exist_ok=True)
    filename = f"{uuid.uuid4().hex}.pdf"
    (room_directory / filename).write_bytes(content)
    original_name = (upload.filename or "documento.pdf").replace("\\", "/").rsplit("/", 1)[-1]
    display_name = original_name[:120] or "documento.pdf"
    return filename, display_name


def _image_response(room_id, filename):
    extension = Path(filename).suffix.lower()
    media_type = {
        ".jpg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
    }.get(extension)
    if media_type is None:
        raise HTTPException(status_code=404, detail="Imagem não encontrada.")
    path = Path(room_storage.UPLOAD_DIRECTORY) / room_id / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Imagem não encontrada.")
    return FileResponse(path, media_type=media_type)


def _render_room_page(request, room_id, page, page_num=1, search=None):
    room = get_room_full(room_id)
    if room is None:
        raise HTTPException(status_code=404, detail="Sala não encontrada.")
    member = _get_room_member(request, room_id)
    if member is None:
        return RedirectResponse(url=f"/entrar/{room_id}", status_code=303)

    is_owner = member["role"] == "owner"
    is_admin = member["role"] == "admin"
    can_manage = is_owner or is_admin
    csrf_token = _get_csrf_token(request)
    base = (
        os.environ.get("PUBLIC_BASE_URL")
        or os.environ.get("BASE_URL")
        or str(request.base_url).rstrip("/")
    )
    context = {
        "request": request,
        "room": room,
        "member": member,
        "is_owner": is_owner,
        "is_admin": is_admin,
        "can_manage": can_manage,
        "can_manage_documents": is_owner,
        "active_page": page,
        "invite_url": f"{base}/entrar/{room['id']}" if is_owner else None,
        "csrf_token": csrf_token,
        "current_page": page_num,
        "search_query": search or "",
    }

    if page == "convidados":
        members_data = list_room_members(room["id"], page=page_num, search=search)
        for room_member in members_data["items"]:
            room_member["avatar_url"] = (
                f"/salas/{room['id']}/participantes/{room_member['id']}/foto"
                if room_member.get("avatar_filename")
                else None
            )
        context["members"] = members_data["items"]
        context["pagination"] = members_data
    elif page == "memorias":
        photos_data = list_room_photos(room["id"], page=page_num, search=search)
        for photo in photos_data["items"]:
            photo["url"] = f"/salas/{room['id']}/fotos/{photo['id']}"
        context["photos"] = photos_data["items"]
        context["pagination"] = photos_data
    elif page == "mensagens":
        messages_data = list_room_messages(room["id"], page=page_num, search=search)
        context["messages"] = messages_data["items"]
        context["pagination"] = messages_data
    elif page == "documentos":
        docs_data = list_room_documents(room["id"], page=page_num, search=search)
        for doc in docs_data["items"]:
            doc["url"] = f"/salas/{room['id']}/documentos/{doc['id']}"
        context["documents"] = docs_data["items"]
        context["pagination"] = docs_data
    elif page == "configuracoes":
        context["convites"] = list_convites(room["id"])

    response = templates.TemplateResponse(
        request=request,
        name=f"sala_{page}.html",
        context=context,
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


def _render_localizacao_page(request, room_id):
    room = get_room_full(room_id)
    if room is None:
        raise HTTPException(status_code=404, detail="Sala não encontrada.")
    member = _get_room_member(request, room_id)
    if member is None:
        return RedirectResponse(url=f"/entrar/{room_id}", status_code=303)
    csrf_token = _get_csrf_token(request)
    # URL do provedor de tiles configurável (padrão: OpenStreetMap oficial)
    tile_url = _configured_tile_url()
    tile_attribution = os.environ.get(
        "VLOP_TILE_ATTRIBUTION",
        '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    )
    response = templates.TemplateResponse(
        request=request,
        name="sala_localizacao.html",
        context={
            "request": request,
            "room": room,
            "member": member,
            "is_owner": member["role"] == "owner",
            "is_admin": member["role"] == "admin",
            "can_manage": member["role"] in ("owner", "admin"),
            "active_page": "localizacao",
            "permissions": get_location_permissions(room_id),
            "location": get_room_location(room_id),
            "tile_url": tile_url,
            "tile_attribution": tile_attribution,
            "csrf_token": csrf_token,
        },
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


@app.get("/confirmar-acesso")
def pagina_confirmar_acesso(request: Request):
    return _login_page(request)


@app.post("/confirmar-acesso")
def confirmar_acesso(
    request: Request,
    room_id: Optional[str] = Form(None),
    codigo: Optional[str] = Form(None),
    senha: Optional[str] = Form(None),
    usuario: str = Form(...),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    clean_name = usuario.strip()
    if not clean_name or len(clean_name) > 60:
        room = get_room_full(room_id) if room_id else None
        return _login_page(
            request,
            room_id=room_id,
            room=room,
            error="Informe um nome de identificação de até 60 caracteres.",
            status_code=400,
        )

    room = None
    if room_id:
        room = validate_room_access(room_id, codigo or "", senha)
    else:
        candidate = get_room_by_code(codigo or "")
        if candidate is not None:
            room = validate_room_access(candidate["id"], codigo or "", senha)
            if room is not None:
                room_id = candidate["id"]

    if room is None:
        room = get_room_full(room_id) if room_id else None
        return _login_page(
            request,
            room_id=room_id,
            room=room,
            error="Não foi possível confirmar o acesso. Verifique o código (ou senha) e tente novamente.",
            status_code=400,
        )

    member = create_guest_member(room["id"], clean_name)
    response = RedirectResponse(url=f"/salas/{room['id']}", status_code=303)
    _set_session_cookie(response, request, room["id"], "guest", member["session_token"])
    return response


@app.get("/")
def pagina_landing(request: Request):
    admin = _current_admin(request)
    csrf_token = _get_csrf_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="landing.html",
        context={"request": request, "admin": admin, "csrf_token": csrf_token},
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


@app.get("/login")
def pagina_login(request: Request):
    admin = _current_admin(request)
    if admin is not None:
        return RedirectResponse(url="/inicio", status_code=303)
    csrf_token = _get_csrf_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"request": request, "csrf_token": csrf_token},
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


@app.post("/login")
def fazer_login(
    request: Request,
    usuario: str = Form(...),
    senha: str = Form(...),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    admin = authenticate_admin((usuario or "").strip(), senha or "")
    if admin is None:
        csrf_token = _get_csrf_token(request)
        response = templates.TemplateResponse(
            request=request,
            name="login.html",
            context={
                "request": request,
                "error": "Usuário ou senha inválidos.",
                "csrf_token": csrf_token,
            },
            status_code=400,
        )
        _set_csrf_cookie(response, request, csrf_token)
        return response
    session_token = create_admin_session(admin["id"])
    response = RedirectResponse(url="/inicio", status_code=303)
    _set_admin_cookie(response, request, session_token)
    return response


@app.get("/configurar-admin")
def pagina_configurar_admin(request: Request):
    if has_admin_users():
        return RedirectResponse(url="/login", status_code=303)
    return _configurar_admin_page(request)


@app.post("/configurar-admin")
def configurar_admin(
    request: Request,
    usuario: str = Form(...),
    senha: str = Form(...),
    confirmar_senha: str = Form(...),
    csrf_token: str = Form(...),
):
    if has_admin_users():
        return RedirectResponse(url="/login", status_code=303)
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    username = (usuario or "").strip().lower()
    if not _valid_username(username):
        return _configurar_admin_page(
            request,
            error="Use um usuário de 3 a 32 caracteres: letras, números, ponto, hífen ou sublinhado.",
            status_code=400,
        )
    password = senha or ""
    if len(password) < 10 or len(password) > 128:
        return _configurar_admin_page(
            request,
            error="A senha deve ter entre 10 e 128 caracteres.",
            status_code=400,
        )
    if password != (confirmar_senha or ""):
        return _configurar_admin_page(
            request,
            error="As senhas não conferem.",
            status_code=400,
        )
    try:
        create_initial_admin(username, password)
    except ValueError as error:
        return _configurar_admin_page(request, error=str(error), status_code=400)
    admin = authenticate_admin(username, password)
    session_token = create_admin_session(admin["id"])
    response = RedirectResponse(url="/inicio", status_code=303)
    _set_admin_cookie(response, request, session_token)
    return response


@app.get("/entrar/{room_id}")
def pagina_entrar(request: Request, room_id: str):
    room = get_room_full(room_id)
    if room is None:
        raise HTTPException(status_code=404, detail="Sala não encontrada.")
    if not room["ativo"]:
        return _login_page(
            request,
            room_id=room_id,
            room=room,
            error="Esta sala está desativada no momento.",
            status_code=400,
        )
    return _login_page(request, room_id=room_id, room=room)


@app.get("/gerar-sala")
def pagina_gerar_sala(request: Request):
    return _criar_evento_page(request)


@app.post("/eventos")
async def criar_evento(
    request: Request,
    nome: str = Form(...),
    tipo_evento: str = Form("Outros"),
    data_evento: Optional[str] = Form(None),
    descricao: Optional[str] = Form(None),
    responsavel: str = Form(...),
    privacidade: str = Form("privada"),
    senha: Optional[str] = Form(None),
    admin_usuario: str = Form(...),
    admin_senha: str = Form(...),
    admin_confirmar_senha: str = Form(...),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    nome_clean = (nome or "").strip()
    responsavel_clean = (responsavel or "").strip()
    if not nome_clean or len(nome_clean) > 80:
        return _criar_evento_page(
            request,
            error="Informe um nome de evento válido (até 80 caracteres).",
            status_code=400,
            nome=nome,
            tipo_evento=tipo_evento,
            data_evento=data_evento,
            descricao=descricao,
            responsavel=responsavel,
            privacidade=privacidade,
            senha=senha,
            admin_usuario=admin_usuario,
        )
    if not responsavel_clean or len(responsavel_clean) > 60:
        return _criar_evento_page(
            request,
            error="Informe o nome do responsável (até 60 caracteres).",
            status_code=400,
            nome=nome_clean,
            tipo_evento=tipo_evento,
            data_evento=data_evento,
            descricao=descricao,
            responsavel=responsavel,
            privacidade=privacidade,
            senha=senha,
            admin_usuario=admin_usuario,
        )
    username = (admin_usuario or "").strip()
    if not _valid_username(username):
        return _criar_evento_page(
            request,
            error="Use um usuário de 3 a 32 caracteres: letras, números, ponto, hífen ou sublinhado.",
            status_code=400,
            nome=nome_clean,
            tipo_evento=tipo_evento,
            data_evento=data_evento,
            descricao=descricao,
            responsavel=responsavel_clean,
            privacidade=privacidade,
            senha=senha,
            admin_usuario=admin_usuario,
        )
    password = admin_senha or ""
    if len(password) < 10 or len(password) > 128:
        return _criar_evento_page(
            request,
            error="A senha administrativa deve ter entre 10 e 128 caracteres.",
            status_code=400,
            nome=nome_clean,
            tipo_evento=tipo_evento,
            data_evento=data_evento,
            descricao=descricao,
            responsavel=responsavel_clean,
            privacidade=privacidade,
            senha=senha,
            admin_usuario=username,
        )
    if password != (admin_confirmar_senha or ""):
        return _criar_evento_page(
            request,
            error="As senhas administrativas não conferem.",
            status_code=400,
            nome=nome_clean,
            tipo_evento=tipo_evento,
            data_evento=data_evento,
            descricao=descricao,
            responsavel=responsavel_clean,
            privacidade=privacidade,
            senha=senha,
            admin_usuario=username,
        )
    if privacidade not in ("privada", "link"):
        privacidade = "privada"
    data_evento_clean = (data_evento or "").strip() or None
    if data_evento_clean is not None and not _is_valid_date(data_evento_clean):
        return _criar_evento_page(
            request,
            error="Data do evento inválida.",
            status_code=400,
            nome=nome_clean,
            tipo_evento=tipo_evento,
            data_evento=data_evento,
            descricao=descricao,
            responsavel=responsavel_clean,
            privacidade=privacidade,
            senha=senha,
            admin_usuario=username,
        )
    descricao_clean = (descricao or "").strip() or None
    if descricao_clean is not None and len(descricao_clean) > 1000:
        return _criar_evento_page(
            request,
            error="A descrição deve ter no máximo 1000 caracteres.",
            status_code=400,
            nome=nome_clean,
            tipo_evento=tipo_evento,
            data_evento=data_evento_clean,
            descricao=descricao,
            responsavel=responsavel_clean,
            privacidade=privacidade,
            senha=senha,
            admin_usuario=username,
        )
    senha_clean = (senha or "").strip() or None
    try:
        result = create_event_room(
            nome_clean,
            tipo_evento,
            data_evento_clean,
            descricao_clean,
            responsavel_clean,
            privacidade,
            senha_clean,
            admin_username=username,
            admin_password=password,
        )
    except ValueError as error:
        return _criar_evento_page(
            request,
            error=str(error),
            status_code=400,
            nome=nome_clean,
            tipo_evento=tipo_evento,
            data_evento=data_evento_clean,
            descricao=descricao_clean,
            responsavel=responsavel_clean,
            privacidade=privacidade,
            senha=senha_clean,
            admin_usuario=username,
        )
    admin_session_token = create_admin_session(result["admin"]["id"])
    response = RedirectResponse(
        url=f"/eventos/{result['id']}/convite", status_code=303
    )
    _set_admin_cookie(response, request, admin_session_token)
    _set_session_cookie(response, request, result["id"], "owner", result["session_token"])
    return response


@app.get("/salas/{room_id}/configuracoes")
def pagina_configuracoes(request: Request, room_id: str):
    return _render_room_page(request, room_id, "configuracoes")


@app.get("/salas/{room_id}/perfil")
def pagina_perfil(request: Request, room_id: str):
    return _render_room_page(request, room_id, "perfil")


@app.get("/salas/nova")
def pagina_nova_sala(request: Request):
    _require_platform_owner(request)
    csrf_token = _get_csrf_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="criar_sala.html",
        context={"request": request, "csrf_token": csrf_token},
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


@app.post("/salas")
async def criar_sala_plataforma(
    request: Request,
    nome: str = Form(""),
    data_evento: Optional[str] = Form(None),
    descricao: Optional[str] = Form(None),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    admin = _require_platform_owner(request)
    nome_clean = (nome or "").strip()
    if not nome_clean or len(nome_clean) > 80:
        csrf_token = _get_csrf_token(request)
        response = templates.TemplateResponse(
            request=request,
            name="criar_sala.html",
            context={
                "request": request,
                "error": "Informe um nome de evento válido (até 80 caracteres).",
                "csrf_token": csrf_token,
            },
            status_code=400,
        )
        _set_csrf_cookie(response, request, csrf_token)
        return response
    data_evento_clean = (data_evento or "").strip() or None
    if data_evento_clean is not None and not _is_valid_date(data_evento_clean):
        csrf_token = _get_csrf_token(request)
        response = templates.TemplateResponse(
            request=request,
            name="criar_sala.html",
            context={
                "request": request,
                "error": "Data do evento inválida.",
                "csrf_token": csrf_token,
            },
            status_code=400,
        )
        _set_csrf_cookie(response, request, csrf_token)
        return response
    descricao_clean = (descricao or "").strip() or None
    if descricao_clean is not None and len(descricao_clean) > 1000:
        csrf_token = _get_csrf_token(request)
        response = templates.TemplateResponse(
            request=request,
            name="criar_sala.html",
            context={
                "request": request,
                "error": "A descrição deve ter no máximo 1000 caracteres.",
                "csrf_token": csrf_token,
            },
            status_code=400,
        )
        _set_csrf_cookie(response, request, csrf_token)
        return response
    room = create_room_with_owner(nome_clean, data_evento_clean, descricao_clean, admin["id"])
    response = RedirectResponse(url=f"/salas/{room['id']}/evento", status_code=303)
    _set_session_cookie(response, request, room["id"], "owner", room["session_token"])
    return response


@app.get("/eventos/{room_id}/convite")
def pagina_convite(request: Request, room_id: str):
    room = get_room_full(room_id)
    if room is None:
        raise HTTPException(status_code=404, detail="Evento não encontrado.")
    member = _get_room_member(request, room_id)
    if member is None or member["role"] != "owner":
        return RedirectResponse(url=f"/entrar/{room_id}", status_code=303)
    return _render_convite(request, room)


@app.get("/ativar-admin/{activation_id}", name="ativar_admin")
def ativar_admin_page(request: Request, activation_id: str):
    activation = get_admin_activation(activation_id)
    if activation is None:
        raise HTTPException(status_code=404, detail="Ativação não encontrada.")
    if activation["consumed_at"] is not None:
        raise HTTPException(status_code=410, detail="Esta ativação já foi utilizada.")
    if activation["expires_at"] <= datetime.now(timezone.utc).isoformat():
        raise HTTPException(status_code=410, detail="Esta ativação expirou.")
    return _activation_page(request, activation)


@app.post("/ativar-admin/{activation_id}")
def concluir_ativacao_admin(
    request: Request,
    activation_id: str,
    codigo: str = Form(...),
    usuario: str = Form(...),
    senha: str = Form(...),
    confirmar_senha: str = Form(...),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    activation = get_admin_activation(activation_id)
    if activation is None:
        raise HTTPException(status_code=404, detail="Ativação não encontrada.")
    if activation["consumed_at"] is not None:
        raise HTTPException(status_code=410, detail="Esta ativação já foi utilizada.")
    if activation["expires_at"] <= datetime.now(timezone.utc).isoformat():
        raise HTTPException(status_code=410, detail="Esta ativação expirou.")
    username = usuario.strip().lower()
    if not _valid_username(username):
        return _activation_page(
            request,
            activation,
            error="Use um usuário de 3 a 32 caracteres: letras, números, ponto, hífen ou sublinhado.",
            status_code=400,
        )
    if len(senha) < 10 or len(senha) > 128:
        return _activation_page(
            request,
            activation,
            error="A senha deve ter entre 10 e 128 caracteres.",
            status_code=400,
        )
    if senha != confirmar_senha:
        return _activation_page(
            request,
            activation,
            error="As senhas não conferem.",
            status_code=400,
        )
    try:
        result = complete_admin_activation(
            activation_id,
            "".join(codigo.upper().split()),
            username,
            senha,
        )
    except ValueError as error:
        return _activation_page(
            request,
            activation,
            error=str(error),
            status_code=400,
        )
    response = RedirectResponse(url=f"/salas/{result['room_id']}", status_code=303)
    _set_admin_cookie(response, request, result["session_token"])
    return response


@app.get("/salas/{room_id}", name="visao_geral_sala")
def visao_geral_sala(room_id: str):
    return RedirectResponse(url=f"/salas/{room_id}/evento", status_code=303)


@app.get("/salas/{room_id}/evento")
def pagina_evento(request: Request, room_id: str):
    return _render_room_page(request, room_id, "evento")


@app.get("/salas/{room_id}/convidados")
def pagina_convidados(request: Request, room_id: str, page: int = 1, search: Optional[str] = None):
    return _render_room_page(request, room_id, "convidados", page_num=page, search=search)


@app.get("/salas/{room_id}/memorias")
def pagina_memorias(request: Request, room_id: str, page: int = 1, search: Optional[str] = None):
    return _render_room_page(request, room_id, "memorias", page_num=page, search=search)


@app.get("/salas/{room_id}/mensagens")
def pagina_mensagens(request: Request, room_id: str, page: int = 1, search: Optional[str] = None):
    member = _get_room_member(request, room_id)
    if member is None:
        return RedirectResponse(url=f"/entrar/{room_id}", status_code=303)
    mark_all_messages_read(room_id, member["id"])
    return _render_room_page(request, room_id, "mensagens", page_num=page, search=search)


@app.get("/salas/{room_id}/documentos")
def pagina_documentos(request: Request, room_id: str, page: int = 1, search: Optional[str] = None):
    return _render_room_page(request, room_id, "documentos", page_num=page, search=search)


@app.post("/salas/{room_id}/detalhes")
def atualizar_detalhes_evento(
    request: Request,
    room_id: str,
    nome: str = Form(...),
    data_evento: Optional[str] = Form(None),
    descricao: Optional[str] = Form(None),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    manager = _require_room_manager(request, room_id)
    room_name = nome.strip()
    event_date = (data_evento or "").strip() or None
    description = (descricao or "").strip() or None
    if (
        not room_name
        or len(room_name) > 120
        or (description is not None and len(description) > 1000)
        or (event_date is not None and not _is_valid_date(event_date))
    ):
        raise HTTPException(
            status_code=400,
            detail="Confira o nome, a data e a descrição do evento.",
        )
    update_room_details(room_id, room_name, event_date, description)
    write_audit_log(
        room_id=room_id,
        action="room_details_updated",
        resource_type="room",
        resource_id=room_id,
        admin_user_id=manager.get("admin_user_id"),
        member_id=manager["id"],
    )
    return RedirectResponse(url=f"/salas/{room_id}/configuracoes", status_code=303)


@app.post("/salas/{room_id}/acesso")
def atualizar_acesso_sala(
    request: Request,
    room_id: str,
    access_code: Optional[str] = Form(None),
    senha: Optional[str] = Form(None),
    privacidade: Optional[str] = Form(None),
    ativo: Optional[str] = Form(None),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    _require_room_owner(request, room_id)
    ativo_bool = None
    if ativo is not None:
        ativo_bool = ativo == "1"
    try:
        update_room_access(
            room_id,
            access_code=access_code,
            senha=senha,
            privacidade=privacidade,
            ativo=ativo_bool,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    owner = _require_room_owner(request, room_id)
    write_audit_log(
        room_id=room_id,
        action="room_access_updated",
        resource_type="room",
        resource_id=room_id,
        admin_user_id=owner.get("admin_user_id"),
        member_id=owner["id"],
    )
    return RedirectResponse(url=f"/salas/{room_id}/configuracoes", status_code=303)


@app.post("/salas/{room_id}/convites")
def gerar_convite(
    request: Request,
    room_id: str,
    tipo: str = Form("codigo"),
    expira_em: Optional[str] = Form(None),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    manager = _require_room_owner(request, room_id)
    try:
        generate_convite(room_id, tipo, expira_em)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))
    write_audit_log(
        room_id=room_id,
        action="invite_generated",
        resource_type="invite",
        resource_id=None,
        admin_user_id=manager.get("admin_user_id"),
        member_id=manager["id"],
    )
    return RedirectResponse(url=f"/salas/{room_id}/configuracoes", status_code=303)


@app.post("/salas/{room_id}/convites/{convite_id}/revogar")
def revogar_convite_route(
    request: Request,
    room_id: str,
    convite_id: str,
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    manager = _require_room_owner(request, room_id)
    revoke_convite(room_id, convite_id)
    write_audit_log(
        room_id=room_id,
        action="invite_revoked",
        resource_type="invite",
        resource_id=convite_id,
        admin_user_id=manager.get("admin_user_id"),
        member_id=manager["id"],
    )
    return RedirectResponse(url=f"/salas/{room_id}/configuracoes", status_code=303)


@app.get("/salas/{room_id}/localizacao")
def pagina_localizacao(request: Request, room_id: str):
    return _render_localizacao_page(request, room_id)


@app.post("/salas/{room_id}/localizacao/definir")
def definir_localizacao_evento(
    request: Request,
    room_id: str,
    endereco: str = Form(...),
    latitude: str = Form(...),
    longitude: str = Form(...),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    _require_room_manager(request, room_id)
    address = endereco.strip()
    if not address or len(address) > 200:
        raise HTTPException(
            status_code=400,
            detail="Informe um endereço válido (até 200 caracteres).",
        )
    if not _valid_coords(latitude, longitude):
        raise HTTPException(status_code=400, detail="Coordenadas inválidas.")
    manager = _require_room_manager(request, room_id)
    set_room_location(room_id, address, float(latitude), float(longitude))
    write_audit_log(
        room_id=room_id,
        action="location_set",
        resource_type="room_location",
        resource_id=room_id,
        admin_user_id=manager.get("admin_user_id"),
        member_id=manager["id"],
    )
    return RedirectResponse(url=f"/salas/{room_id}/localizacao", status_code=303)


@app.post("/salas/{room_id}/localizacao/permissoes")
def definir_permissoes_localizacao(
    request: Request,
    room_id: str,
    categoria: str = Form(...),
    viewable_by: str = Form(...),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    manager = _require_room_manager(request, room_id)
    set_location_permission(room_id, categoria, viewable_by)
    write_audit_log(
        room_id=room_id,
        action="location_permissions_set",
        resource_type="location_permission",
        resource_id=f"{room_id}:{categoria}",
        admin_user_id=manager.get("admin_user_id"),
        member_id=manager["id"],
    )
    return RedirectResponse(url=f"/salas/{room_id}/localizacao", status_code=303)


@app.post("/salas/{room_id}/localizacao/compartilhar")
def compartilhar_localizacao(
    request: Request,
    room_id: str,
    acao: str = Form(...),
    latitude: Optional[str] = Form(None),
    longitude: Optional[str] = Form(None),
    precisao: Optional[str] = Form(None),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _require_room_member(request, room_id)
    if acao == "encerrar":
        stop_member_location(room_id, member["id"])
    elif acao == "pausar":
        set_member_location(room_id, member["id"], True, True)
    elif acao == "iniciar":
        if not _valid_coords(latitude, longitude):
            raise HTTPException(status_code=400, detail="Coordenadas inválidas.")
        accuracy = None
        if precisao is not None:
            try:
                accuracy = float(precisao)
            except ValueError:
                accuracy = None
        set_member_location(
            room_id, member["id"], True, False, float(latitude), float(longitude), accuracy
        )
    else:
        raise HTTPException(status_code=400, detail="Ação inválida.")
    write_audit_log(
        room_id=room_id,
        action=f"location_{acao}",
        resource_type="member_location",
        resource_id=member["id"],
        admin_user_id=member.get("admin_user_id"),
        member_id=member["id"],
    )
    return RedirectResponse(url=f"/salas/{room_id}/localizacao", status_code=303)


@app.get("/salas/{room_id}/localizacao/api/posicoes")
def api_posicoes_localizacao(request: Request, room_id: str):
    member = _require_room_member(request, room_id)
    permissions = get_location_permissions(room_id)
    location = get_room_location(room_id)
    evento = None
    if location is not None and _member_can_view_category(
        member["role"], "evento", permissions.get("evento")
    ):
        evento = {
            "address": location["address"],
            "latitude": location["latitude"],
            "longitude": location["longitude"],
            "updated_at": location["updated_at"],
        }
    posicoes = []
    for row in get_viewable_locations(room_id, member["id"]):
        posicoes.append(
            {
                "member_id": row["member_id"],
                "display_name": row["display_name"],
                "role": row["role"],
                "latitude": row["latitude"],
                "longitude": row["longitude"],
                "accuracy": row["accuracy"],
                "updated_at": row["updated_at"],
            }
        )
    meu = get_member_location(room_id, member["id"])
    return {
        "evento": evento,
        "posicoes": posicoes,
        "meu_compartilhamento": {
            "enabled": bool(meu["sharing_enabled"]) if meu else False,
            "paused": bool(meu["sharing_paused"]) if meu else False,
            "latitude": meu["latitude"] if meu else None,
            "longitude": meu["longitude"] if meu else None,
            "accuracy": meu["accuracy"] if meu else None,
            "updated_at": meu["updated_at"] if meu else None,
        },
    }


# --- Nominatim proxy com rate limiting (1 req/segundo por processo) ---
@app.get("/api/nominatim/search")
async def nominatim_search(request: Request, q: str, limit: int = 5):
    """Proxy para Nominatim com rate limiting de 1 requisição por segundo por processo.

    Nota: O limite é aplicado por processo (in-memory). Em deployments multi-worker
    cada worker mantém seu próprio contador. Recomenda-se rodar com um único worker.
    Cache em memória com TTL evita chamadas duplicadas para a mesma consulta.
    Single-flight: consultas idênticas simultâneas compartilham a mesma chamada HTTP.
    """
    global _nominatim_last_request
    if not q or not q.strip():
        raise HTTPException(status_code=400, detail="Parâmetro 'q' (query) é obrigatório.")
    q = q.strip()
    if len(q) > 200:
        raise HTTPException(status_code=400, detail="Query muito longa (máx. 200 caracteres).")
    limit = max(1, min(limit, 10))

    # Normaliza a query para cache (lowercase, strip, colapsa espaços)
    cache_key = f"{_nominatim_cache_key(q)}|{limit}"

    # Tenta obter do cache
    cached = await _nominatim_cache_get(cache_key)
    if cached is not None:
        return {"results": cached[:limit]}

    # Single-flight: verifica se já há uma consulta em andamento para esta chave
    async with _nominatim_inflight_lock:
        task = _nominatim_inflight.get(cache_key)
        if task is not None:
            # Aguarda a consulta em andamento
            pass
        else:
            # Cria nova task para esta consulta
            async def _do_search():
                global _nominatim_last_request
                # Cache miss: aplica rate limiting e consulta Nominatim
                async with _nominatim_lock:
                    now = time.monotonic()
                    wait = NOMINATIM_MIN_INTERVAL - (now - _nominatim_last_request)
                    if wait > 0:
                        await asyncio.sleep(wait)
                    _nominatim_last_request = time.monotonic()

                # Evita enviar dados pessoais desnecessários; apenas a query de endereço.
                params = {
                    "q": q,
                    "format": "json",
                    "limit": str(limit),
                    "addressdetails": "1",
                    "accept-language": "pt-BR,pt;q=0.9,en;q=0.8",
                    "countrycodes": "br",
                }
                url = "https://nominatim.openstreetmap.org/search"
                headers = {
                    "User-Agent": "VlopEvent/1.0 (+https://github.com/L1RIO/gestao_eventos)",
                    "Accept": "application/json",
                }

                async with httpx.AsyncClient(timeout=10.0) as client:
                    try:
                        resp = await client.get(url, params=params, headers=headers)
                    except httpx.TimeoutException:
                        raise HTTPException(status_code=504, detail="Timeout ao consultar Nominatim.")
                    except httpx.RequestError:
                        raise HTTPException(status_code=502, detail="Erro de rede ao consultar Nominatim.")

                if resp.status_code == 429:
                    raise HTTPException(status_code=429, detail="Limite de requisições do Nominatim excedido. Tente novamente em alguns segundos.")
                if resp.status_code >= 500:
                    raise HTTPException(status_code=502, detail="Serviço Nominatim indisponível no momento.")

                try:
                    data = resp.json()
                    if not isinstance(data, list):
                        raise ValueError("A resposta não é uma lista.")

                    full_results = []
                    for item in data:
                        if not isinstance(item, dict):
                            raise ValueError("Resultado inválido.")
                        display_name = item.get("display_name")
                        latitude = float(item["lat"])
                        longitude = float(item["lon"])
                        if not isinstance(display_name, str) or not _valid_coords(
                            latitude, longitude
                        ):
                            raise ValueError("Coordenadas ou endereço inválidos.")
                        address = item.get("address", {})
                        if not isinstance(address, dict):
                            raise ValueError("Endereço inválido.")
                        full_results.append(
                            {
                                "display_name": display_name,
                                "lat": latitude,
                                "lon": longitude,
                                "address": address,
                            }
                        )
                except (KeyError, TypeError, ValueError):
                    raise HTTPException(
                        status_code=502, detail="Resposta inválida do Nominatim."
                    ) from None

                await _nominatim_cache_set(cache_key, full_results)
                return full_results

            task = asyncio.create_task(_do_search())

            # Callback para limpar inflight quando a task termina (sucesso, erro ou cancelamento)
            def _cleanup_inflight(_task):
                async def _do_cleanup():
                    async with _nominatim_inflight_lock:
                        _nominatim_inflight.pop(cache_key, None)
                asyncio.create_task(_do_cleanup())

            task.add_done_callback(_cleanup_inflight)

            _nominatim_inflight[cache_key] = task

    full_results = await asyncio.shield(task)
    return {"results": full_results[:limit]}


@app.post("/salas/{room_id}/mensagens")
async def enviar_mensagem(
    request: Request,
    room_id: str,
    texto: str = Form(...),
    csrf_token: str = Form(None),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _require_room_member(request, room_id)
    message_body = texto.strip()
    if not message_body or len(message_body) > 1000:
        raise HTTPException(
            status_code=400,
            detail="A mensagem deve ter entre 1 e 1000 caracteres.",
        )
    saved_message = add_message(room_id, member["id"], message_body)
    _notify_new_message(room_id, member["id"], member["display_name"])
    await _broadcast_room_event(
        room_id,
        {
            "type": "message",
            "message": {
                **saved_message,
                "member_id": member["id"],
                "display_name": member["display_name"],
            },
        },
    )
    return RedirectResponse(url=f"/salas/{room_id}/mensagens", status_code=303)


@app.post("/salas/{room_id}/mensagens/{message_id}/excluir")
async def excluir_mensagem(request: Request, room_id: str, message_id: str, csrf_token: str = Form(...)):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _require_room_manager(request, room_id)
    if not delete_message(room_id, message_id):
        raise HTTPException(status_code=404, detail="Mensagem não encontrada.")
    write_audit_log(
        room_id=room_id,
        action="message_deleted",
        resource_type="message",
        resource_id=message_id,
        admin_user_id=member.get("admin_user_id"),
        member_id=member["id"],
    )
    await _broadcast_room_event(
        room_id,
        {"type": "message_deleted", "id": message_id},
    )
    return RedirectResponse(url=f"/salas/{room_id}/mensagens", status_code=303)


@app.get("/salas/{room_id}/mensagens/nao-lidas/count")
def mensagens_nao_lidas_count(request: Request, room_id: str):
    member = _get_room_member(request, room_id)
    if member is None:
        raise HTTPException(status_code=401, detail="Confirme o acesso à sala.")
    return {"unread": count_unread_messages(room_id, member["id"])}


@app.websocket("/salas/{room_id}/ws")
async def chat_websocket(websocket: WebSocket, room_id: str):
    if get_room(room_id) is None:
        await websocket.accept()
        await websocket.close(code=4404)
        return

    origin = urlsplit(websocket.headers.get("origin", ""))
    expected_scheme = "https" if websocket.url.scheme == "wss" else "http"
    host = websocket.headers.get("host", "")
    if origin.scheme != expected_scheme or origin.netloc.casefold() != host.casefold():
        await websocket.accept()
        await websocket.close(code=4403)
        return

    member = _get_room_member_from_cookies(websocket.cookies, room_id)
    if member is None:
        await websocket.accept()
        await websocket.close(code=4401)
        return

    await websocket.accept()
    room_websockets.setdefault(room_id, set()).add(websocket)
    _track_ws_connection(member["id"], room_id, websocket)
    limiter = _get_ws_limiter(room_id, member["id"])
    try:
        messages = list_room_messages(room_id)
        await websocket.send_json(
            {"type": "history", "messages": list(reversed(messages["items"]))}
        )
        while True:
            raw_message = await websocket.receive_text()
            if len(raw_message) > WS_MAX_MESSAGE_SIZE:
                await websocket.send_json(
                    {"type": "error", "message": "A mensagem excede o limite permitido."}
                )
                continue
            if not limiter.allow():
                await websocket.send_json(
                    {
                        "type": "error",
                        "message": "Limite de mensagens excedido. Tente novamente mais tarde.",
                    }
                )
                continue
            try:
                payload = json.loads(raw_message)
            except json.JSONDecodeError:
                await websocket.send_json(
                    {"type": "error", "message": "Formato de mensagem inválido."}
                )
                continue
            if not isinstance(payload, dict):
                await websocket.send_json(
                    {"type": "error", "message": "Formato de mensagem inválido."}
                )
                continue

            current_member = _get_room_member_from_cookies(
                websocket.cookies,
                room_id,
            )
            if current_member is None or current_member["id"] != member["id"]:
                await websocket.close(code=4403)
                return

            if payload.get("type") == "message" and isinstance(payload.get("text"), str):
                body = payload["text"].strip()
                if not body or len(body) > WS_MAX_TEXT_SIZE:
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "A mensagem deve ter entre 1 e 1000 caracteres.",
                        }
                    )
                    continue

                saved_message = add_message(room_id, member["id"], body)
                _notify_new_message(room_id, member["id"], member["display_name"])
                await _broadcast_room_event(
                    room_id,
                    {
                        "type": "message",
                        "message": {
                            **saved_message,
                            "member_id": member["id"],
                            "display_name": member["display_name"],
                        },
                    },
                )
            elif payload.get("type") == "ping":
                await websocket.send_json({"type": "pong"})
            elif payload.get("type") == "location_update":
                latitude = payload.get("latitude")
                longitude = payload.get("longitude")
                accuracy = payload.get("accuracy")
                if not _valid_coords(latitude, longitude):
                    await websocket.send_json(
                        {
                            "type": "error",
                            "message": "Coordenadas de localização inválidas.",
                        }
                    )
                    continue
                try:
                    accuracy_value = float(accuracy) if accuracy is not None else None
                except (TypeError, ValueError):
                    accuracy_value = None
                set_member_location(
                    room_id,
                    member["id"],
                    True,
                    False,
                    float(latitude),
                    float(longitude),
                    accuracy_value,
                )
                category = "equipe" if member["role"] in ("owner", "admin") else "convidados"
                permissions = get_location_permissions(room_id)
                viewable_by = permissions.get(
                    category, DEFAULT_LOCATION_PERMISSIONS[category]
                )
                allowed = set()
                for room_member in list_room_members(room_id)["items"]:
                    if room_member["id"] == member["id"]:
                        continue
                    if _member_can_view_category(
                        room_member["role"], category, viewable_by
                    ):
                        allowed.add(room_member["id"])
                allowed.add(member["id"])
                await _broadcast_location_event(
                    room_id,
                    {
                        "type": "location_updated",
                        "member_id": member["id"],
                        "display_name": member["display_name"],
                        "role": member["role"],
                        "latitude": float(latitude),
                        "longitude": float(longitude),
                        "accuracy": accuracy_value,
                    },
                    allowed,
                )
    except WebSocketDisconnect:
        pass
    except RuntimeError:
        pass
    finally:
        _remove_room_websocket(room_id, websocket)
        _untrack_ws_connection(member["id"], room_id, websocket)


@app.post("/salas/{room_id}/documentos")
async def enviar_documento(
    request: Request,
    room_id: str,
    arquivo: UploadFile = File(...),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _require_room_owner(request, room_id)
    if Path(arquivo.filename or "").suffix.lower() != ".pdf":
        raise HTTPException(status_code=415, detail="Envie um arquivo PDF.")
    filename, display_name = await _save_pdf(room_id, arquivo)
    try:
        document_id = add_document(room_id, member["id"], filename, display_name)
    except sqlite3.Error:
        _remove_stored_file(room_id, filename)
        raise
    document = get_document(room_id, document_id)
    if document:
        document["url"] = f"/salas/{room_id}/documentos/{document['id']}"
        await _broadcast_room_event(
            room_id,
            {
                "type": "document_added",
                "document": {
                    **document,
                    "member_id": member["id"],
                    "uploaded_by": member["display_name"],
                },
            },
        )
    return RedirectResponse(url=f"/salas/{room_id}/documentos", status_code=303)


@app.get("/salas/{room_id}/documentos/{document_id}")
def baixar_documento(request: Request, room_id: str, document_id: str):
    _require_room_member(request, room_id)
    document = get_document(room_id, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Documento não encontrado.")
    path = Path(room_storage.UPLOAD_DIRECTORY) / room_id / document["filename"]
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Documento não encontrado.")
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=document["display_name"],
    )


@app.post("/salas/{room_id}/documentos/{document_id}/excluir")
async def excluir_documento(request: Request, room_id: str, document_id: str, csrf_token: str = Form(...)):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _require_room_owner(request, room_id)
    filename = delete_document(room_id, document_id)
    if filename is None:
        raise HTTPException(status_code=404, detail="Documento não encontrado.")
    _remove_stored_file(room_id, filename)
    write_audit_log(
        room_id=room_id,
        action="document_deleted",
        resource_type="document",
        resource_id=document_id,
        admin_user_id=member.get("admin_user_id"),
        member_id=member["id"],
    )
    await _broadcast_room_event(
        room_id,
        {"type": "document_deleted", "id": document_id},
    )
    return RedirectResponse(url=f"/salas/{room_id}/documentos", status_code=303)


@app.post("/salas/{room_id}/participantes/{member_id}/promover")
def promover_adm(request: Request, room_id: str, member_id: str, csrf_token: str = Form(...)):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _require_room_member(request, room_id)
    if member["role"] != "owner":
        raise HTTPException(
            status_code=403,
            detail="Somente o dono da sala pode gerar uma ativação ADM.",
        )
    try:
        activation = create_admin_activation(room_id, member_id)
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    write_audit_log(
        room_id=room_id,
        action="participant_promoted",
        resource_type="participant",
        resource_id=member_id,
        admin_user_id=member.get("admin_user_id"),
        member_id=member["id"],
    )
    activation_url = str(
        request.url_for("ativar_admin", activation_id=activation["id"])
    )
    return templates.TemplateResponse(
        request=request,
        name="ativacao_criada.html",
        context={
            "request": request,
            "room_id": room_id,
            "activation_url": activation_url,
            "activation_code": activation["code"],
        },
    )


@app.post("/salas/{room_id}/participantes/{member_id}/rebaixar")
async def rebaixar_adm(request: Request, room_id: str, member_id: str, csrf_token: str = Form(...)):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _require_room_member(request, room_id)
    if member["role"] != "owner":
        raise HTTPException(
            status_code=403,
            detail="Somente o dono da sala pode remover acesso ADM.",
        )
    if not set_member_helper(room_id, member_id, False):
        raise HTTPException(status_code=404, detail="ADM não encontrado.")
    write_audit_log(
        room_id=room_id,
        action="participant_demoted",
        resource_type="participant",
        resource_id=member_id,
        admin_user_id=member.get("admin_user_id"),
        member_id=member["id"],
    )
    updated_member = get_member(room_id, member_id)
    if updated_member:
        await _broadcast_room_event(
            room_id,
            {
                "type": "member_updated",
                "member": updated_member,
            },
        )
    return RedirectResponse(url=f"/salas/{room_id}/convidados", status_code=303)


@app.post("/salas/{room_id}/participantes/{member_id}/remover")
async def remover_convidado(request: Request, room_id: str, member_id: str, csrf_token: str = Form(...)):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    _require_room_manager(request, room_id)
    removed = remove_guest_member(room_id, member_id)
    if removed is None:
        raise HTTPException(
            status_code=404,
            detail="Convidado não encontrado ou não pode ser removido por esta ação.",
        )
    manager = _get_room_member(request, room_id)
    write_audit_log(
        room_id=room_id,
        action="participant_removed",
        resource_type="participant",
        resource_id=member_id,
        admin_user_id=manager.get("admin_user_id") if manager else None,
        member_id=manager["id"] if manager else None,
    )
    await revoke_ws_connections_for_member(member_id, room_id)
    for filename in [removed["avatar"], *removed["photos"], *removed["documents"]]:
        _remove_stored_file(room_id, filename)
    await _broadcast_room_event(
        room_id,
        {"type": "member_removed", "id": member_id},
    )
    return RedirectResponse(url=f"/salas/{room_id}/convidados", status_code=303)


@app.post("/salas/{room_id}/fotos")
async def enviar_foto(
    request: Request,
    room_id: str,
    arquivo: UploadFile = File(...),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _get_room_member(request, room_id)
    if member is None:
        raise HTTPException(status_code=401, detail="Confirme o acesso à sala.")
    filename = await _save_image(room_id, arquivo)
    try:
        photo_id = add_photo(room_id, member["id"], filename)
    except sqlite3.Error:
        _remove_stored_file(room_id, filename)
        raise
    photo = get_photo(room_id, photo_id)
    if photo:
        photo["url"] = f"/salas/{room_id}/fotos/{photo['id']}"
        await _broadcast_room_event(
            room_id,
            {
                "type": "photo_added",
                "photo": {
                    **photo,
                    "member_id": member["id"],
                    "display_name": member["display_name"],
                },
            },
        )
    return RedirectResponse(url=f"/salas/{room_id}/memorias", status_code=303)


@app.get("/salas/{room_id}/fotos/{photo_id}")
def ver_foto(request: Request, room_id: str, photo_id: str):
    if _get_room_member(request, room_id) is None:
        raise HTTPException(status_code=401, detail="Confirme o acesso à sala.")
    photo = get_photo(room_id, photo_id)
    if photo is None:
        raise HTTPException(status_code=404, detail="Foto não encontrada.")
    return _image_response(room_id, photo["filename"])


@app.post("/salas/{room_id}/fotos/{photo_id}/excluir")
async def excluir_foto(request: Request, room_id: str, photo_id: str, csrf_token: str = Form(...)):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _get_room_member(request, room_id)
    if member is None:
        raise HTTPException(status_code=401, detail="Confirme o acesso à sala.")
    if member["role"] not in ("owner", "admin"):
        raise HTTPException(
            status_code=403,
            detail="Somente o dono ou um ADM pode apagar fotos.",
        )
    filename = delete_photo(room_id, photo_id)
    if filename is None:
        raise HTTPException(status_code=404, detail="Foto não encontrada.")
    _remove_stored_file(room_id, filename)
    write_audit_log(
        room_id=room_id,
        action="photo_deleted",
        resource_type="photo",
        resource_id=photo_id,
        admin_user_id=member.get("admin_user_id"),
        member_id=member["id"],
    )
    await _broadcast_room_event(
        room_id,
        {"type": "photo_deleted", "id": photo_id},
    )
    return RedirectResponse(url=f"/salas/{room_id}/memorias", status_code=303)


@app.post("/salas/{room_id}/perfil/foto")
async def atualizar_foto_perfil(
    request: Request,
    room_id: str,
    imagem: UploadFile = File(...),
    csrf_token: str = Form(...),
):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _get_room_member(request, room_id)
    if member is None:
        raise HTTPException(status_code=401, detail="Confirme o acesso à sala.")
    filename = await _save_image(room_id, imagem)
    try:
        previous_filename = update_member_avatar(room_id, member["id"], filename)
    except sqlite3.Error:
        _remove_stored_file(room_id, filename)
        raise
    if previous_filename:
        _remove_stored_file(room_id, previous_filename)
    return RedirectResponse(url=f"/salas/{room_id}/perfil", status_code=303)


@app.get("/salas/{room_id}/participantes/{member_id}/foto")
def ver_foto_perfil(request: Request, room_id: str, member_id: str):
    if _get_room_member(request, room_id) is None:
        raise HTTPException(status_code=401, detail="Confirme o acesso à sala.")
    filename = get_member_avatar(room_id, member_id)
    if filename is None:
        raise HTTPException(status_code=404, detail="Foto de perfil não encontrada.")
    return _image_response(room_id, filename)


@app.get("/salas/{room_id}/sair")
def sair_da_sala(room_id: str):
    response = RedirectResponse(url="/confirmar-acesso", status_code=303)
    for role in ("guest", "owner"):
        response.delete_cookie(
            key=_session_cookie_name(room_id, role),
            path=f"/salas/{room_id}",
        )
    return response


@app.get("/inicio")
def inicio(request: Request):
    admin = _current_admin(request)
    if admin is None:
        return RedirectResponse(url="/login", status_code=303)
    csrf_token = _get_csrf_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="inicio.html",
        context={
            "request": request,
            "admin": admin,
            "rooms": list_rooms_for_admin(admin["id"]),
            "csrf_token": csrf_token,
        },
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


@app.get("/meus_eventos")
def meus_eventos(request: Request):
    admin = _current_admin(request)
    if admin is None:
        return RedirectResponse(url="/login", status_code=303)
    csrf_token = _get_csrf_token(request)
    response = templates.TemplateResponse(
        request=request,
        name="meus_eventos.html",
        context={
            "request": request,
            "admin": admin,
            "rooms": list_rooms_for_admin(admin["id"]),
            "csrf_token": csrf_token,
        },
    )
    _set_csrf_cookie(response, request, csrf_token)
    return response


@app.post("/logout")
def sair_da_plataforma(request: Request, csrf_token: str = Form(...)):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    session_token = request.cookies.get("admin_session")
    if session_token:
        delete_admin_session(session_token)
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(key="admin_session", path="/")
    return response


@app.get("/salas/{room_id}/notificacoes")
def listar_notificacoes(request: Request, room_id: str, unread_only: bool = False):
    member = _get_room_member(request, room_id)
    if member is None:
        raise HTTPException(status_code=401, detail="Confirme o acesso à sala.")
    notifications = get_notifications(room_id, member["id"], unread_only=unread_only)
    return {"notifications": notifications}


@app.post("/salas/{room_id}/notificacoes/{notification_id}/ler")
async def marcar_notificacao_lida(request: Request, room_id: str, notification_id: str, csrf_token: str = Form(...)):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _get_room_member(request, room_id)
    if member is None:
        raise HTTPException(status_code=401, detail="Confirme o acesso à sala.")
    if not mark_notification_read(room_id, member["id"], notification_id):
        raise HTTPException(status_code=404, detail="Notificação não encontrada.")
    return {"success": True}


@app.post("/salas/{room_id}/notificacoes/ler-todas")
async def marcar_todas_lidas(request: Request, room_id: str, csrf_token: str = Form(...)):
    if not _validate_csrf_token(request, csrf_token):
        raise HTTPException(status_code=403, detail="Token CSRF inválido.")
    member = _get_room_member(request, room_id)
    if member is None:
        raise HTTPException(status_code=401, detail="Confirme o acesso à sala.")
    mark_all_notifications_read(room_id, member["id"])
    return {"success": True}


@app.get("/salas/{room_id}/qrcode")
def qrcode_sala(request: Request, room_id: str):
    room = get_room(room_id)
    if room is None:
        raise HTTPException(status_code=404, detail="Sala nao encontrada.")
    base = os.environ.get("PUBLIC_BASE_URL") or os.environ.get("BASE_URL")
    if not base:
        base = str(request.base_url).rstrip("/")
    target = f"{base}/entrar/{room_id}"
    img = qrcode.make(target)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return Response(content=buf.getvalue(), media_type="image/png")


@app.get("/eventos", include_in_schema=False)
@app.get("/convidados", include_in_schema=False)
@app.get("/memorias", include_in_schema=False)
@app.get("/documentos", include_in_schema=False)
@app.get("/mensagens", include_in_schema=False)
@app.get("/configuracoes", include_in_schema=False)
@app.get("/perfil", include_in_schema=False)
def paginas_fora_do_mvp():
    return RedirectResponse(url="/meus_eventos", status_code=303)