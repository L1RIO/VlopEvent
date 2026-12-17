import hashlib
import hmac
import logging
import secrets
import shutil
import sqlite3
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional


ROOT_DIRECTORY = Path(__file__).resolve().parent
DATA_DIRECTORY = ROOT_DIRECTORY / "database"
DATABASE_PATH = DATA_DIRECTORY / "salas.sqlite3"
BACKUP_DIRECTORY = DATA_DIRECTORY / "backups"
UPLOAD_DIRECTORY = DATA_DIRECTORY / "uploads"
ACCESS_CODE_CHARACTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
PASSWORD_HASH_ITERATIONS = 310_000
ADMIN_SESSION_DAYS = 30
ADMIN_ACTIVATION_HOURS = 24
LOCATION_RETENTION_DAYS = 30
LOCATION_CATEGORIES = ("evento", "equipe", "convidados")
LOCATION_VIEWABLE_BY = ("dono", "equipe", "todos", "nenhum")
DEFAULT_LOCATION_PERMISSIONS = {
    "evento": "todos",
    "equipe": "equipe",
    "convidados": "equipe",
}
BRASILIA_TIMEZONE = timezone(timedelta(hours=-3))
LOGGER = logging.getLogger(__name__)


@contextmanager
def get_connection():
    connection = sqlite3.connect(DATABASE_PATH, timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def initialize_storage():
    DATA_DIRECTORY.mkdir(parents=True, exist_ok=True)
    UPLOAD_DIRECTORY.mkdir(parents=True, exist_ok=True)
    with get_connection() as connection:
        connection.executescript(
            """
            CREATE TABLE IF NOT EXISTS admin_users (
                id TEXT PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                password_salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                is_platform_owner INTEGER NOT NULL DEFAULT 0
                    CHECK (is_platform_owner IN (0, 1)),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS rooms (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                access_code TEXT NOT NULL UNIQUE,
                event_date TEXT,
                description TEXT NOT NULL DEFAULT '',
                owner_admin_id TEXT REFERENCES admin_users(id),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS members (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                display_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK (role IN ('owner', 'guest')),
                session_hash TEXT NOT NULL UNIQUE,
                avatar_filename TEXT,
                is_helper INTEGER NOT NULL DEFAULT 0 CHECK (is_helper IN (0, 1)),
                admin_user_id TEXT REFERENCES admin_users(id),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS admin_sessions (
                id TEXT PRIMARY KEY,
                admin_user_id TEXT NOT NULL REFERENCES admin_users(id) ON DELETE CASCADE,
                token_hash TEXT NOT NULL UNIQUE,
                expires_at TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS admin_activations (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
                code_hash TEXT NOT NULL,
                expires_at TEXT NOT NULL,
                consumed_at TEXT,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS photos (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS messages (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
                body TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS message_reads (
                id TEXT PRIMARY KEY,
                message_id TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
                created_at TEXT NOT NULL,
                UNIQUE(message_id, member_id)
            );

            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                display_name TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS notifications (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
                type TEXT NOT NULL,
                title TEXT NOT NULL,
                body TEXT NOT NULL,
                read INTEGER NOT NULL DEFAULT 0 CHECK (read IN (0, 1)),
                created_at TEXT NOT NULL
            );
            """
        )

        room_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(rooms)")
        }
        admin_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(admin_users)")
        }
        if "is_platform_owner" not in admin_columns:
            connection.execute(
                "ALTER TABLE admin_users ADD COLUMN is_platform_owner INTEGER "
                "NOT NULL DEFAULT 0 CHECK (is_platform_owner IN (0, 1))"
            )
            first_admin = connection.execute(
                "SELECT id FROM admin_users ORDER BY created_at, id LIMIT 1"
            ).fetchone()
            if first_admin is not None:
                connection.execute(
                    "UPDATE admin_users SET is_platform_owner = 1 WHERE id = ?",
                    (first_admin["id"],),
                )

        if "event_date" not in room_columns:
            connection.execute("ALTER TABLE rooms ADD COLUMN event_date TEXT")
        if "description" not in room_columns:
            connection.execute(
                "ALTER TABLE rooms ADD COLUMN description TEXT NOT NULL DEFAULT ''"
            )
        if "owner_admin_id" not in room_columns:
            connection.execute(
                "ALTER TABLE rooms ADD COLUMN owner_admin_id TEXT "
                "REFERENCES admin_users(id)"
            )

        member_columns = {
            row["name"] for row in connection.execute("PRAGMA table_info(members)")
        }
        if "is_helper" not in member_columns:
            connection.execute(
                "ALTER TABLE members ADD COLUMN is_helper INTEGER NOT NULL DEFAULT 0 "
                "CHECK (is_helper IN (0, 1))"
            )
        if "admin_user_id" not in member_columns:
            connection.execute(
                "ALTER TABLE members ADD COLUMN admin_user_id TEXT "
                "REFERENCES admin_users(id)"
            )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_members_admin_user "
            "ON members(admin_user_id, room_id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_admin_activations_member "
            "ON admin_activations(member_id, consumed_at)"
        )

        # --- Novas migrações para consolidação (aditivas) ---
        # rooms: tipo_evento, agenda, minutes
        if "tipo_evento" not in room_columns:
            connection.execute(
                "ALTER TABLE rooms ADD COLUMN tipo_evento TEXT NOT NULL DEFAULT 'geral'"
            )
        if "agenda" not in room_columns:
            connection.execute(
                "ALTER TABLE rooms ADD COLUMN agenda TEXT NOT NULL DEFAULT ''"
            )
        if "minutes" not in room_columns:
            connection.execute(
                "ALTER TABLE rooms ADD COLUMN minutes TEXT NOT NULL DEFAULT ''"
            )

        # rooms: privacidade, ativo, senha_hash (controle de acesso da sala)
        if "privacidade" not in room_columns:
            connection.execute(
                "ALTER TABLE rooms ADD COLUMN privacidade TEXT NOT NULL DEFAULT 'privada' "
                "CHECK (privacidade IN ('privada', 'link'))"
            )
        if "ativo" not in room_columns:
            connection.execute(
                "ALTER TABLE rooms ADD COLUMN ativo INTEGER NOT NULL DEFAULT 1 "
                "CHECK (ativo IN (0, 1))"
            )
        if "senha_hash" not in room_columns:
            connection.execute(
                "ALTER TABLE rooms ADD COLUMN senha_hash TEXT"
            )

        # Nova tabela: convites (códigos de acesso gerenciáveis pelo responsável)
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS convites (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                codigo TEXT NOT NULL UNIQUE,
                tipo TEXT NOT NULL DEFAULT 'codigo' CHECK (tipo IN ('codigo', 'link')),
                status TEXT NOT NULL DEFAULT 'ativo' CHECK (status IN ('ativo', 'revogado', 'expirado')),
                criado_por TEXT,
                criado_em TEXT NOT NULL,
                expira_em TEXT,
                usado_em TEXT
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_convites_room ON convites(room_id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_convites_codigo ON convites(codigo)"
        )

        # members: papel, presente, rsvp_status, acompanhantes
        if "papel" not in member_columns:
            connection.execute(
                "ALTER TABLE members ADD COLUMN papel TEXT NOT NULL DEFAULT ''"
            )
        if "presente" not in member_columns:
            connection.execute(
                "ALTER TABLE members ADD COLUMN presente INTEGER NOT NULL DEFAULT 1"
            )
        if "rsvp_status" not in member_columns:
            connection.execute(
                "ALTER TABLE members ADD COLUMN rsvp_status TEXT"
            )
        if "acompanhantes" not in member_columns:
            connection.execute(
                "ALTER TABLE members ADD COLUMN acompanhantes INTEGER NOT NULL DEFAULT 0"
            )

        # Nova tabela: gifts
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS gifts (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                item TEXT,
                detail TEXT NOT NULL DEFAULT '',
                reserved INTEGER NOT NULL DEFAULT 0 CHECK (reserved IN (0, 1)),
                reserved_by TEXT NOT NULL DEFAULT '',
                created_by TEXT REFERENCES members(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_gifts_room ON gifts(room_id)"
        )

        # Nova tabela: action_items
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS action_items (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                description TEXT,
                responsible TEXT NOT NULL DEFAULT '',
                done INTEGER NOT NULL DEFAULT 0 CHECK (done IN (0, 1)),
                created_by TEXT REFERENCES members(id) ON DELETE SET NULL,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_action_items_room ON action_items(room_id)"
        )

        # --- Localização em tempo real ---
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS room_locations (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL UNIQUE REFERENCES rooms(id) ON DELETE CASCADE,
                address TEXT NOT NULL DEFAULT '',
                latitude REAL NOT NULL,
                longitude REAL NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_room_locations_room ON room_locations(room_id)"
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS location_permissions (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                category TEXT NOT NULL CHECK (category IN ('evento', 'equipe', 'convidados')),
                viewable_by TEXT NOT NULL CHECK (viewable_by IN ('dono', 'equipe', 'todos', 'nenhum')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(room_id, category)
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_location_permissions_room ON location_permissions(room_id)"
        )

        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS member_locations (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                member_id TEXT NOT NULL REFERENCES members(id) ON DELETE CASCADE,
                sharing_enabled INTEGER NOT NULL DEFAULT 0 CHECK (sharing_enabled IN (0, 1)),
                sharing_paused INTEGER NOT NULL DEFAULT 0 CHECK (sharing_paused IN (0, 1)),
                latitude REAL,
                longitude REAL,
                accuracy REAL,
                updated_at TEXT,
                started_at TEXT,
                expires_at TEXT,
                UNIQUE(room_id, member_id)
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_member_locations_room ON member_locations(room_id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_member_locations_member ON member_locations(member_id)"
        )

        # Tabela de auditoria de ações administrativas
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS audit_log (
                id TEXT PRIMARY KEY,
                room_id TEXT NOT NULL REFERENCES rooms(id) ON DELETE CASCADE,
                admin_user_id TEXT,
                member_id TEXT,
                action TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                resource_id TEXT,
                created_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_audit_log_room ON audit_log(room_id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_audit_log_admin ON audit_log(admin_user_id)"
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_audit_log_action ON audit_log(action)"
        )

        # Garante permissões padrão para salas existentes
        ensure_default_location_permissions(connection)


def ensure_default_location_permissions(connection=None):
    """Insere permissões padrão de localização para salas que ainda não possuem."""
    owns_connection = connection is None
    if owns_connection:
        connection = get_connection()
    try:
        rooms = connection.execute("SELECT id FROM rooms").fetchall()
        for room in rooms:
            room_id = room["id"]
            for category in LOCATION_CATEGORIES:
                exists = connection.execute(
                    """
                    SELECT 1 FROM location_permissions
                    WHERE room_id = ? AND category = ?
                    """,
                    (room_id, category),
                ).fetchone()
                if exists is None:
                    connection.execute(
                        """
                        INSERT INTO location_permissions
                            (id, room_id, category, viewable_by, created_at, updated_at)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            uuid.uuid4().hex,
                            room_id,
                            category,
                            DEFAULT_LOCATION_PERMISSIONS[category],
                            _now(),
                            _now(),
                        ),
                    )
        if owns_connection:
            connection.commit()
    finally:
        if owns_connection:
            connection.close()


def backup_database() -> Path:
    """Create a consistent backup of the SQLite database using the backup API."""
    BACKUP_DIRECTORY.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    backup_path = BACKUP_DIRECTORY / f"salas-{timestamp}.sqlite3"

    with get_connection() as connection:
        with sqlite3.connect(backup_path) as backup_conn:
            connection.backup(backup_conn)

    return backup_path


def _now():
    return datetime.now(timezone.utc).isoformat()


def _normalize_invite_expiration(value: Optional[str]) -> Optional[str]:
    if value is None or not value.strip():
        return None
    try:
        expiration = datetime.fromisoformat(value.strip())
    except ValueError as error:
        raise ValueError(
            "Data de expiração inválida; use uma data e horário válidos."
        ) from error

    if expiration.tzinfo is None:
        expiration = expiration.replace(tzinfo=BRASILIA_TIMEZONE)
    expiration_utc = expiration.astimezone(timezone.utc)
    if expiration_utc <= datetime.now(timezone.utc):
        raise ValueError("A data de expiração deve estar no futuro.")
    return expiration_utc.isoformat()


def _parse_stored_invite_expiration(value: str) -> Optional[datetime]:
    try:
        expiration = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        LOGGER.warning("Ignoring invitation with an invalid expiration timestamp.")
        return None

    if expiration.tzinfo is None:
        expiration = expiration.replace(tzinfo=timezone.utc)
    return expiration.astimezone(timezone.utc)


def _hash_session(session_token):
    return hashlib.sha256(session_token.encode("utf-8")).hexdigest()


def has_admin_users():
    with get_connection() as connection:
        row = connection.execute("SELECT 1 FROM admin_users LIMIT 1").fetchone()
    return row is not None


def _password_hash(password, salt):
    return hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PASSWORD_HASH_ITERATIONS,
    ).hex()


def create_initial_admin(username, password):
    admin_id = uuid.uuid4().hex
    salt = secrets.token_bytes(16)
    password_digest = _password_hash(password, salt)
    created_at = _now()

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute("SELECT 1 FROM admin_users LIMIT 1").fetchone():
            raise ValueError("A conta inicial já foi criada.")
        connection.execute(
            """
            INSERT INTO admin_users
                (id, username, password_salt, password_hash, is_platform_owner, created_at)
            VALUES (?, ?, ?, ?, 1, ?)
            """,
            (admin_id, username, salt.hex(), password_digest, created_at),
        )
        connection.execute(
            """
            UPDATE members
            SET admin_user_id = ?
            WHERE role = 'owner' AND admin_user_id IS NULL
            """,
            (admin_id,),
        )
        connection.execute(
            """
            UPDATE rooms
            SET owner_admin_id = ?
            WHERE owner_admin_id IS NULL
              AND id IN (
                  SELECT room_id
                  FROM members
                  WHERE role = 'owner' AND admin_user_id = ?
              )
            """,
            (admin_id, admin_id),
        )
    return {"id": admin_id, "username": username, "is_platform_owner": True}


def authenticate_admin(username, password):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, username, password_salt, password_hash, is_platform_owner
            FROM admin_users
            WHERE username = ?
            """,
            (username,),
        ).fetchone()
    if row is None:
        return None

    try:
        salt = bytes.fromhex(row["password_salt"])
    except ValueError:
        return None
    password_digest = _password_hash(password, salt)
    if not hmac.compare_digest(password_digest, row["password_hash"]):
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "is_platform_owner": bool(row["is_platform_owner"]),
    }


def create_admin_session(admin_user_id):
    session_token = secrets.token_urlsafe(32)
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO admin_sessions
                (id, admin_user_id, token_hash, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                uuid.uuid4().hex,
                admin_user_id,
                _hash_session(session_token),
                (datetime.now(timezone.utc) + timedelta(days=ADMIN_SESSION_DAYS)).isoformat(),
                _now(),
            ),
        )
    return session_token


def get_admin_by_session(session_token):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT admin_users.id, admin_users.username, admin_users.is_platform_owner
            FROM admin_sessions
            JOIN admin_users ON admin_users.id = admin_sessions.admin_user_id
            WHERE admin_sessions.token_hash = ? AND admin_sessions.expires_at > ?
            """,
            (_hash_session(session_token), _now()),
        ).fetchone()
    if row is None:
        return None
    admin = dict(row)
    admin["is_platform_owner"] = bool(admin["is_platform_owner"])
    return admin


def delete_admin_session(session_token):
    with get_connection() as connection:
        connection.execute(
            "DELETE FROM admin_sessions WHERE token_hash = ?",
            (_hash_session(session_token),),
        )


def get_room_member_for_admin(room_id, admin_user_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, room_id, display_name,
                   CASE WHEN role = 'owner' THEN 'owner'
                        WHEN is_helper = 1 THEN 'admin'
                        ELSE 'guest'
                   END AS role,
                   avatar_filename
            FROM members
            WHERE room_id = ? AND admin_user_id = ?
              AND (role = 'owner' OR is_helper = 1)
            """,
            (room_id, admin_user_id),
        ).fetchone()
    return dict(row) if row else None


def list_rooms_for_admin(admin_user_id):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT rooms.id, rooms.name, rooms.event_date, rooms.description,
                   CASE WHEN members.role = 'owner' THEN 'owner' ELSE 'admin' END AS role
            FROM members
            JOIN rooms ON rooms.id = members.room_id
            WHERE members.admin_user_id = ?
              AND (members.role = 'owner' OR members.is_helper = 1)
            ORDER BY rooms.created_at DESC
            """,
            (admin_user_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def create_admin_activation(room_id, member_id):
    activation_id = uuid.uuid4().hex
    activation_code = "".join(
        secrets.choice(ACCESS_CODE_CHARACTERS) for _ in range(10)
    )
    with get_connection() as connection:
        member = connection.execute(
            """
            SELECT 1
            FROM members
            WHERE room_id = ? AND id = ? AND role = 'guest'
              AND admin_user_id IS NULL
            """,
            (room_id, member_id),
        ).fetchone()
        if member is None:
            raise ValueError("Participante não encontrado ou já possui acesso ADM.")
        connection.execute(
            """
            INSERT INTO admin_activations
                (id, room_id, member_id, code_hash, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                activation_id,
                room_id,
                member_id,
                _hash_session(activation_code),
                (
                    datetime.now(timezone.utc)
                    + timedelta(hours=ADMIN_ACTIVATION_HOURS)
                ).isoformat(),
                _now(),
            ),
        )
    return {"id": activation_id, "code": activation_code}


def get_admin_activation(activation_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT admin_activations.id, admin_activations.room_id,
                   admin_activations.expires_at, admin_activations.consumed_at,
                   members.display_name, rooms.name AS room_name
            FROM admin_activations
            JOIN members ON members.id = admin_activations.member_id
            JOIN rooms ON rooms.id = admin_activations.room_id
            WHERE admin_activations.id = ?
            """,
            (activation_id,),
        ).fetchone()
    return dict(row) if row else None


def complete_admin_activation(activation_id, activation_code, username, password):
    admin_id = uuid.uuid4().hex
    session_token = secrets.token_urlsafe(32)
    salt = secrets.token_bytes(16)
    password_digest = _password_hash(password, salt)
    now = _now()

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        activation = connection.execute(
            """
            SELECT room_id, member_id, code_hash, expires_at, consumed_at
            FROM admin_activations
            WHERE id = ?
            """,
            (activation_id,),
        ).fetchone()
        if activation is None:
            raise ValueError("O link de ativação não é válido.")
        if activation["consumed_at"] is not None:
            raise ValueError("Este link de ativação já foi utilizado.")
        if activation["expires_at"] <= now:
            raise ValueError("O link de ativação expirou.")
        if not hmac.compare_digest(
            activation["code_hash"],
            _hash_session(activation_code),
        ):
            raise ValueError("O código de ativação está incorreto.")
        if connection.execute(
            "SELECT 1 FROM admin_users WHERE username = ?",
            (username,),
        ).fetchone():
            raise ValueError("Este nome de usuário já está em uso.")

        connection.execute(
            """
            INSERT INTO admin_users
                (id, username, password_salt, password_hash, is_platform_owner, created_at)
            VALUES (?, ?, ?, ?, 0, ?)
            """,
            (admin_id, username, salt.hex(), password_digest, now),
        )
        member_update = connection.execute(
            """
            UPDATE members
            SET is_helper = 1, admin_user_id = ?
            WHERE room_id = ? AND id = ? AND role = 'guest'
              AND admin_user_id IS NULL
            """,
            (admin_id, activation["room_id"], activation["member_id"]),
        )
        if member_update.rowcount == 0:
            raise ValueError("Este participante não pode mais receber acesso ADM.")

        activation_update = connection.execute(
            """
            UPDATE admin_activations
            SET consumed_at = ?
            WHERE id = ? AND consumed_at IS NULL
            """,
            (now, activation_id),
        )
        if activation_update.rowcount == 0:
            raise ValueError("Este link de ativação já foi utilizado.")
        connection.execute(
            """
            INSERT INTO admin_sessions
                (id, admin_user_id, token_hash, expires_at, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                uuid.uuid4().hex,
                admin_id,
                _hash_session(session_token),
                (
                    datetime.now(timezone.utc)
                    + timedelta(days=ADMIN_SESSION_DAYS)
                ).isoformat(),
                now,
            ),
        )
    return {
        "admin": {"id": admin_id, "username": username},
        "room_id": activation["room_id"],
        "session_token": session_token,
    }


def create_room_with_owner(name, event_date, description, owner_admin_id):
    room_id = uuid.uuid4().hex
    owner_id = uuid.uuid4().hex
    session_token = secrets.token_urlsafe(32)
    session_hash = _hash_session(session_token)
    created_at = _now()

    with get_connection() as connection:
        while True:
            access_code = "".join(
                secrets.choice(ACCESS_CODE_CHARACTERS) for _ in range(12)
            )
            exists = connection.execute(
                "SELECT 1 FROM rooms WHERE access_code = ?",
                (access_code,),
            ).fetchone()
            if exists is None:
                break

        connection.execute(
            """
            INSERT INTO rooms
                (id, name, access_code, event_date, description, owner_admin_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                room_id,
                name,
                access_code,
                event_date,
                description,
                owner_admin_id,
                created_at,
            ),
        )
        connection.execute(
            """
            INSERT INTO members
                (id, room_id, display_name, role, session_hash, admin_user_id, created_at)
            VALUES (?, ?, ?, 'owner', ?, ?, ?)
            """,
            (owner_id, room_id, "Organizador", session_hash, owner_admin_id, created_at),
        )

    return {
        "id": room_id,
        "name": name,
        "access_code": access_code,
        "owner_id": owner_id,
        "event_date": event_date,
        "description": description,
        "session_token": session_token,
    }


def get_room(room_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, name, access_code, event_date, description, created_at
            FROM rooms
            WHERE id = ?
            """,
            (room_id,),
        ).fetchone()
    return dict(row) if row else None


def get_room_by_code(access_code):
    code = "".join(access_code.upper().split())
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, name, access_code, event_date, description, created_at
            FROM rooms
            WHERE access_code = ?
            """,
            (code,),
        ).fetchone()
        if row is None:
            row = connection.execute(
                """
                SELECT rooms.id, rooms.name, rooms.access_code,
                       rooms.event_date, rooms.description, rooms.created_at
                FROM convites
                JOIN rooms ON rooms.id = convites.room_id
                WHERE convites.codigo = ? AND convites.status = 'ativo'
                """,
                (code,),
            ).fetchone()
    return dict(row) if row else None


def create_guest_member(room_id, display_name):
    member_id = uuid.uuid4().hex
    session_token = secrets.token_urlsafe(32)
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO members
                (id, room_id, display_name, role, session_hash, created_at)
            VALUES (?, ?, ?, 'guest', ?, ?)
            """,
            (member_id, room_id, display_name, _hash_session(session_token), _now()),
        )
    return {"id": member_id, "session_token": session_token, "display_name": display_name}


def get_member(room_id, session_token):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, room_id, display_name,
                   CASE WHEN role = 'owner' THEN 'owner'
                        WHEN is_helper = 1 THEN 'admin'
                        ELSE 'guest'
                   END AS role,
                   avatar_filename
            FROM members
            WHERE room_id = ? AND session_hash = ?
            """,
            (room_id, _hash_session(session_token)),
        ).fetchone()
    return dict(row) if row else None


def list_room_members(room_id, page=1, page_size=50, search=None):
    offset = (page - 1) * page_size
    with get_connection() as connection:
        where_clause = "WHERE room_id = ?"
        params = [room_id]
        if search:
            where_clause += " AND display_name LIKE ?"
            params.append(f"%{search}%")
        params.extend([page_size, offset])
        rows = connection.execute(
            f"""
            SELECT id, display_name,
                   CASE WHEN role = 'owner' THEN 'owner'
                        WHEN is_helper = 1 THEN 'admin'
                        ELSE 'guest'
                   END AS role,
                   avatar_filename,
                   CASE WHEN admin_user_id IS NULL THEN 0 ELSE 1 END AS has_admin_account
            FROM members
            {where_clause}
            ORDER BY created_at, id
            LIMIT ? OFFSET ?
            """,
            params,
        ).fetchall()
        count_params = [room_id]
        if search:
            count_params.append(f"%{search}%")
        total = connection.execute(
            f"SELECT COUNT(*) FROM members {where_clause}",
            count_params,
        ).fetchone()[0]
    return {
        "items": [dict(row) for row in rows],
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": (total + page_size - 1) // page_size,
    }


def update_room_details(room_id, name, event_date, description):
    with get_connection() as connection:
        connection.execute(
            """
            UPDATE rooms
            SET name = ?, event_date = ?, description = ?
            WHERE id = ?
            """,
            (name, event_date, description, room_id),
        )


def set_member_helper(room_id, member_id, is_helper):
    if is_helper:
        return False
    with get_connection() as connection:
        member = connection.execute(
            """
            SELECT admin_user_id
            FROM members
            WHERE room_id = ? AND id = ? AND role = 'guest' AND is_helper = 1
            """,
            (room_id, member_id),
        ).fetchone()
        if member is None:
            return False
        cursor = connection.execute(
            """
            UPDATE members
            SET is_helper = 0, admin_user_id = NULL
            WHERE room_id = ? AND id = ? AND role = 'guest' AND is_helper = 1
            """,
            (room_id, member_id),
        )
        if member["admin_user_id"] is not None:
            connection.execute(
                """
                DELETE FROM admin_users
                WHERE id = ? AND is_platform_owner = 0
                  AND NOT EXISTS (
                      SELECT 1 FROM members WHERE admin_user_id = ?
                  )
                """,
                (member["admin_user_id"], member["admin_user_id"]),
            )
    return cursor.rowcount > 0


def remove_guest_member(room_id, member_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT avatar_filename
            FROM members
            WHERE room_id = ? AND id = ? AND role = 'guest' AND is_helper = 0
            """,
            (room_id, member_id),
        ).fetchone()
        if row is None:
            return None

        photos = connection.execute(
            "SELECT filename FROM photos WHERE member_id = ?",
            (member_id,),
        ).fetchall()
        documents = connection.execute(
            "SELECT filename FROM documents WHERE member_id = ?",
            (member_id,),
        ).fetchall()
        connection.execute(
            "DELETE FROM members WHERE room_id = ? AND id = ?",
            (room_id, member_id),
        )
    return {
        "avatar": row["avatar_filename"],
        "photos": [photo["filename"] for photo in photos],
        "documents": [document["filename"] for document in documents],
    }


def list_room_photos(room_id, page=1, page_size=50, search=None):
    offset = (page - 1) * page_size
    with get_connection() as connection:
        where_clause = "WHERE photos.room_id = ?"
        params = [room_id]
        if search:
            where_clause += " AND members.display_name LIKE ?"
            params.append(f"%{search}%")
        params.extend([page_size, offset])
        rows = connection.execute(
            f"""
            SELECT photos.id, photos.member_id, photos.filename, photos.created_at,
                   members.display_name
            FROM photos
            JOIN members ON members.id = photos.member_id
            {where_clause}
            ORDER BY photos.created_at DESC
            LIMIT ? OFFSET ?
            """,
            params,
        ).fetchall()
        count_params = [room_id]
        if search:
            count_params.append(f"%{search}%")
        total = connection.execute(
            f"SELECT COUNT(*) FROM photos JOIN members ON members.id = photos.member_id {where_clause}",
            count_params,
        ).fetchone()[0]
    return {
        "items": [dict(row) for row in rows],
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": (total + page_size - 1) // page_size,
    }


def add_message(room_id, member_id, body):
    message_id = uuid.uuid4().hex
    created_at = _now()
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO messages (id, room_id, member_id, body, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (message_id, room_id, member_id, body, created_at),
        )
        connection.execute(
            """
            INSERT INTO message_reads (id, message_id, member_id, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (uuid.uuid4().hex, message_id, member_id, created_at),
        )
    return {"id": message_id, "body": body, "created_at": created_at, "member_id": member_id}


def list_room_messages(room_id, page=1, page_size=50, search=None):
    offset = (page - 1) * page_size
    with get_connection() as connection:
        where_clause = "WHERE messages.room_id = ?"
        params = [room_id]
        if search:
            where_clause += " AND (messages.body LIKE ? OR members.display_name LIKE ?)"
            params.extend([f"%{search}%", f"%{search}%"])
        params.extend([page_size, offset])
        rows = connection.execute(
            f"""
            SELECT messages.id, messages.member_id, messages.body, messages.created_at,
                   members.display_name
            FROM messages
            JOIN members ON members.id = messages.member_id
            {where_clause}
            ORDER BY messages.created_at DESC
            LIMIT ? OFFSET ?
            """,
            params,
        ).fetchall()
        count_params = [room_id]
        if search:
            count_params.extend([f"%{search}%", f"%{search}%"])
        total = connection.execute(
            f"SELECT COUNT(*) FROM messages JOIN members ON members.id = messages.member_id {where_clause}",
            count_params,
        ).fetchone()[0]
    return {
        "items": [dict(row) for row in rows],
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": (total + page_size - 1) // page_size,
    }


def delete_message(room_id, message_id):
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM messages WHERE room_id = ? AND id = ?",
            (room_id, message_id),
        )
    return cursor.rowcount > 0


def add_document(room_id, member_id, filename, display_name):
    document_id = uuid.uuid4().hex
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO documents
                (id, room_id, member_id, filename, display_name, created_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (document_id, room_id, member_id, filename, display_name, _now()),
        )
    return document_id


def list_room_documents(room_id, page=1, page_size=50, search=None):
    offset = (page - 1) * page_size
    with get_connection() as connection:
        where_clause = "WHERE documents.room_id = ?"
        params = [room_id]
        if search:
            where_clause += " AND (documents.display_name LIKE ? OR members.display_name LIKE ?)"
            params.extend([f"%{search}%", f"%{search}%"])
        params.extend([page_size, offset])
        rows = connection.execute(
            f"""
            SELECT documents.id, documents.filename, documents.display_name,
                   documents.created_at, members.display_name AS uploaded_by
            FROM documents
            JOIN members ON members.id = documents.member_id
            {where_clause}
            ORDER BY documents.created_at DESC
            LIMIT ? OFFSET ?
            """,
            params,
        ).fetchall()
        count_params = [room_id]
        if search:
            count_params.extend([f"%{search}%", f"%{search}%"])
        total = connection.execute(
            f"SELECT COUNT(*) FROM documents JOIN members ON members.id = documents.member_id {where_clause}",
            count_params,
        ).fetchone()[0]
    return {
        "items": [dict(row) for row in rows],
        "page": page,
        "page_size": page_size,
        "total": total,
        "total_pages": (total + page_size - 1) // page_size,
    }


def get_document(room_id, document_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, room_id, member_id, filename, display_name
            FROM documents
            WHERE room_id = ? AND id = ?
            """,
            (room_id, document_id),
        ).fetchone()
    return dict(row) if row else None


def delete_document(room_id, document_id):
    with get_connection() as connection:
        row = connection.execute(
            "SELECT filename FROM documents WHERE room_id = ? AND id = ?",
            (room_id, document_id),
        ).fetchone()
        if row is None:
            return None
        connection.execute(
            "DELETE FROM documents WHERE room_id = ? AND id = ?",
            (room_id, document_id),
        )
    return row["filename"]


def add_photo(room_id, member_id, filename):
    photo_id = uuid.uuid4().hex
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO photos (id, room_id, member_id, filename, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (photo_id, room_id, member_id, filename, _now()),
        )
    return photo_id


def get_photo(room_id, photo_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, room_id, member_id, filename
            FROM photos
            WHERE room_id = ? AND id = ?
            """,
            (room_id, photo_id),
        ).fetchone()
    return dict(row) if row else None


def delete_photo(room_id, photo_id):
    with get_connection() as connection:
        row = connection.execute(
            "SELECT filename FROM photos WHERE room_id = ? AND id = ?",
            (room_id, photo_id),
        ).fetchone()
        if row is None:
            return None
        connection.execute(
            "DELETE FROM photos WHERE room_id = ? AND id = ?",
            (room_id, photo_id),
        )
    return row["filename"]


def update_member_avatar(room_id, member_id, filename):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT avatar_filename FROM members
            WHERE room_id = ? AND id = ?
            """,
            (room_id, member_id),
        ).fetchone()
        if row is None:
            return None
        connection.execute(
            "UPDATE members SET avatar_filename = ? WHERE room_id = ? AND id = ?",
            (filename, room_id, member_id),
        )
    return row["avatar_filename"]


def get_member_avatar(room_id, member_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT avatar_filename FROM members
            WHERE room_id = ? AND id = ?
            """,
            (room_id, member_id),
        ).fetchone()
    return row["avatar_filename"] if row else None


def create_notification(room_id, member_id, type, title, body):
    notification_id = uuid.uuid4().hex
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO notifications (id, room_id, member_id, type, title, body, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (notification_id, room_id, member_id, type, title, body, _now()),
        )
    return notification_id


def get_notifications(room_id, member_id, unread_only=False, limit=50):
    with get_connection() as connection:
        query = """
            SELECT id, type, title, body, read, created_at
            FROM notifications
            WHERE room_id = ? AND member_id = ?
        """
        params = [room_id, member_id]
        if unread_only:
            query += " AND read = 0"
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        rows = connection.execute(query, params).fetchall()
    return [dict(row) for row in rows]


def mark_notification_read(room_id, member_id, notification_id):
    with get_connection() as connection:
        cursor = connection.execute(
            "UPDATE notifications SET read = 1 WHERE id = ? AND room_id = ? AND member_id = ?",
            (notification_id, room_id, member_id),
        )
    return cursor.rowcount > 0


def mark_all_notifications_read(room_id, member_id):
    with get_connection() as connection:
        connection.execute(
            "UPDATE notifications SET read = 1 WHERE room_id = ? AND member_id = ?",
            (room_id, member_id),
        )


def mark_message_read(room_id, message_id, member_id):
    with get_connection() as connection:
        connection.execute(
            """
            INSERT OR IGNORE INTO message_reads (id, message_id, member_id, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (uuid.uuid4().hex, message_id, member_id, _now()),
        )


def mark_all_messages_read(room_id, member_id):
    with get_connection() as connection:
        unread = connection.execute(
            """
            SELECT messages.id AS message_id FROM messages
            WHERE messages.room_id = ?
              AND messages.id NOT IN (
                  SELECT message_id FROM message_reads WHERE member_id = ?
              )
            """,
            (room_id, member_id),
        ).fetchall()
        now = _now()
        connection.executemany(
            """
            INSERT OR IGNORE INTO message_reads (id, message_id, member_id, created_at)
            VALUES (?, ?, ?, ?)
            """,
            [
                (uuid.uuid4().hex, row["message_id"], member_id, now)
                for row in unread
            ],
        )


def count_unread_messages(room_id, member_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT COUNT(*) AS total
            FROM messages
            WHERE messages.room_id = ?
              AND messages.id NOT IN (
                  SELECT message_id FROM message_reads WHERE member_id = ?
              )
            """,
            (room_id, member_id),
        ).fetchone()
    return row["total"] if row else 0


# ---------------------------------------------------------------------------
# Localização em tempo real
# ---------------------------------------------------------------------------

def get_room_location(room_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, room_id, address, latitude, longitude, created_at, updated_at
            FROM room_locations
            WHERE room_id = ?
            """,
            (room_id,),
        ).fetchone()
    return dict(row) if row else None


def set_room_location(room_id, address, latitude, longitude):
    now = _now()
    with get_connection() as connection:
        existing = connection.execute(
            "SELECT id FROM room_locations WHERE room_id = ?",
            (room_id,),
        ).fetchone()
        if existing is None:
            connection.execute(
                """
                INSERT INTO room_locations
                    (id, room_id, address, latitude, longitude, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (uuid.uuid4().hex, room_id, address, latitude, longitude, now, now),
            )
        else:
            connection.execute(
                """
                UPDATE room_locations
                SET address = ?, latitude = ?, longitude = ?, updated_at = ?
                WHERE room_id = ?
                """,
                (address, latitude, longitude, now, room_id),
            )
    return get_room_location(room_id)


def delete_room_location(room_id):
    with get_connection() as connection:
        connection.execute(
            "DELETE FROM room_locations WHERE room_id = ?",
            (room_id,),
        )


def get_location_permissions(room_id):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT category, viewable_by
            FROM location_permissions
            WHERE room_id = ?
            """,
            (room_id,),
        ).fetchall()
    permissions = {row["category"]: row["viewable_by"] for row in rows}
    for category in LOCATION_CATEGORIES:
        permissions.setdefault(category, DEFAULT_LOCATION_PERMISSIONS[category])
    return permissions


def set_location_permission(room_id, category, viewable_by):
    if category not in LOCATION_CATEGORIES or viewable_by not in LOCATION_VIEWABLE_BY:
        raise ValueError("Categoria ou nível de visibilidade inválido.")
    now = _now()
    with get_connection() as connection:
        existing = connection.execute(
            """
            SELECT id FROM location_permissions
            WHERE room_id = ? AND category = ?
            """,
            (room_id, category),
        ).fetchone()
        if existing is None:
            connection.execute(
                """
                INSERT INTO location_permissions
                    (id, room_id, category, viewable_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (uuid.uuid4().hex, room_id, category, viewable_by, now, now),
            )
        else:
            connection.execute(
                """
                UPDATE location_permissions
                SET viewable_by = ?, updated_at = ?
                WHERE room_id = ? AND category = ?
                """,
                (viewable_by, now, room_id, category),
            )
    return get_location_permissions(room_id)


def _coords_valid(latitude, longitude):
    try:
        lat = float(latitude)
        lng = float(longitude)
    except (TypeError, ValueError):
        return False
    return -90 <= lat <= 90 and -180 <= lng <= 180


def get_member_location(room_id, member_id):
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, room_id, member_id, sharing_enabled, sharing_paused,
                   latitude, longitude, accuracy, updated_at, started_at, expires_at
            FROM member_locations
            WHERE room_id = ? AND member_id = ?
            """,
            (room_id, member_id),
        ).fetchone()
    return dict(row) if row else None


def set_member_location(room_id, member_id, enabled, paused, latitude=None,
                        longitude=None, accuracy=None):
    if not _coords_valid(latitude, longitude) and (latitude is not None or longitude is not None):
        raise ValueError("Coordenadas inválidas.")
    now = datetime.now(timezone.utc)
    now_iso = now.isoformat()
    expires_at = None
    started_at = None
    if enabled and not paused:
        started_at = now_iso
        expires_at = (now + timedelta(days=LOCATION_RETENTION_DAYS)).isoformat()
    with get_connection() as connection:
        existing = connection.execute(
            """
            SELECT id FROM member_locations
            WHERE room_id = ? AND member_id = ?
            """,
            (room_id, member_id),
        ).fetchone()
        if existing is None:
            connection.execute(
                """
                INSERT INTO member_locations
                    (id, room_id, member_id, sharing_enabled, sharing_paused,
                     latitude, longitude, accuracy, updated_at, started_at, expires_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uuid.uuid4().hex,
                    room_id,
                    member_id,
                    1 if enabled else 0,
                    1 if paused else 0,
                    latitude,
                    longitude,
                    accuracy,
                    now_iso,
                    started_at,
                    expires_at,
                ),
            )
        else:
            connection.execute(
                """
                UPDATE member_locations
                SET sharing_enabled = ?, sharing_paused = ?,
                    latitude = ?, longitude = ?, accuracy = ?,
                    updated_at = ?, started_at = ?, expires_at = ?
                WHERE room_id = ? AND member_id = ?
                """,
                (
                    1 if enabled else 0,
                    1 if paused else 0,
                    latitude,
                    longitude,
                    accuracy,
                    now_iso,
                    started_at,
                    expires_at,
                    room_id,
                    member_id,
                ),
            )
    return get_member_location(room_id, member_id)


def stop_member_location(room_id, member_id):
    with get_connection() as connection:
        connection.execute(
            """
            UPDATE member_locations
            SET sharing_enabled = 0, sharing_paused = 0,
                latitude = NULL, longitude = NULL, accuracy = NULL,
                updated_at = ?, started_at = NULL, expires_at = NULL
            WHERE room_id = ? AND member_id = ?
            """,
            (_now(), room_id, member_id),
        )
    return get_member_location(room_id, member_id)


def _member_can_view_category(viewer_role, category, viewable_by):
    if viewable_by == "todos":
        return True
    if viewable_by == "equipe":
        return viewer_role in ("owner", "admin")
    if viewable_by == "dono":
        return viewer_role == "owner"
    return False


def get_viewable_locations(room_id, viewer_member_id):
    """Retorna as posições compartilhadas que o viewer tem permissão de ver."""
    permissions = get_location_permissions(room_id)
    with get_connection() as connection:
        viewer = connection.execute(
            """
            SELECT id,
                   CASE WHEN role = 'owner' THEN 'owner'
                        WHEN is_helper = 1 THEN 'admin'
                        ELSE 'guest'
                   END AS role
            FROM members
            WHERE room_id = ? AND id = ?
            """,
            (room_id, viewer_member_id),
        ).fetchone()
        if viewer is None:
            return []
        viewer_role = viewer["role"]

        now = _now()
        rows = connection.execute(
            """
            SELECT ml.member_id, m.display_name,
                   CASE WHEN m.role = 'owner' THEN 'owner'
                        WHEN m.is_helper = 1 THEN 'admin'
                        ELSE 'guest'
                   END AS role,
                   ml.latitude, ml.longitude, ml.accuracy, ml.updated_at
            FROM member_locations ml
            JOIN members m ON m.id = ml.member_id
            WHERE ml.room_id = ? AND ml.sharing_enabled = 1
              AND ml.sharing_paused = 0
              AND ml.latitude IS NOT NULL AND ml.longitude IS NOT NULL
              AND (ml.expires_at IS NULL OR ml.expires_at > ?)
            """,
            (room_id, now),
        ).fetchall()

    viewable = []
    for row in rows:
        member_id = row["member_id"]
        if member_id == viewer_member_id:
            viewable.append(dict(row))
            continue
        if row["role"] in ("owner", "admin"):
            category = "equipe"
        else:
            category = "convidados"
        viewable_by = permissions.get(category, DEFAULT_LOCATION_PERMISSIONS[category])
        if _member_can_view_category(viewer_role, category, viewable_by):
            viewable.append(dict(row))
    return viewable


def cleanup_expired_locations():
    """Remove coordenadas de membros cujo prazo de retenção expirou."""
    now = _now()
    with get_connection() as connection:
        expired = connection.execute(
            """
            SELECT id, room_id, member_id FROM member_locations
            WHERE sharing_enabled = 1 AND expires_at IS NOT NULL AND expires_at <= ?
            """,
            (now,),
        ).fetchall()
        for row in expired:
            connection.execute(
                """
                UPDATE member_locations
                SET sharing_enabled = 0, sharing_paused = 0,
                    latitude = NULL, longitude = NULL, accuracy = NULL,
                    updated_at = ?, started_at = NULL, expires_at = NULL
                WHERE id = ?
                """,
                (now, row["id"]),
            )
        return len(expired)


# ---------------------------------------------------------------------------
# Eventos e controle de acesso (nova funcionalidade)
# ---------------------------------------------------------------------------

def _hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = _password_hash(password, salt)
    return f"{salt.hex()}${digest}"


def _verify_password(password: str, stored: str) -> bool:
    if not stored or "$" not in stored:
        return False
    salt_hex, digest = stored.split("$", 1)
    try:
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        return False
    return hmac.compare_digest(_password_hash(password, salt), digest)


def create_event_room(
    name: str,
    tipo_evento: str,
    event_date: Optional[str],
    description: str,
    responsavel: str,
    privacidade: str,
    senha: Optional[str],
    admin_username: Optional[str] = None,
    admin_password: Optional[str] = None,
):
    """Cria um evento/sala a partir do formulário público.

    O responsável torna-se o dono (owner) da sala e recebe um token de sessão
    de proprietário, podendo gerenciar o evento imediatamente.

    Quando ``admin_username`` e ``admin_password`` são informados, também é
    criada uma conta administrativa (admin_users) para a organizadora. Essa
    conta é a credencial de acesso (login) da dona da sala e fica associada à
    sala (rooms.owner_admin_id) e ao membro proprietário (members.admin_user_id)
    com o papel DONO/ADM. A senha administrativa é independente da senha
    opcional de acesso dos convidados (``senha``).
    """
    room_id = uuid.uuid4().hex
    owner_id = uuid.uuid4().hex
    session_token = secrets.token_urlsafe(32)
    access_code = _generate_unique_access_code()
    created_at = _now()
    senha_hash = _hash_password(senha) if senha else None

    if privacidade not in ("privada", "link"):
        privacidade = "privada"

    admin_id = None
    if admin_username and admin_password:
        admin_id = uuid.uuid4().hex
        admin_salt = secrets.token_bytes(16)
        admin_digest = _password_hash(admin_password, admin_salt)

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")

        if admin_id is not None:
            if connection.execute(
                "SELECT 1 FROM admin_users WHERE username = ?", (admin_username,)
            ).fetchone():
                raise ValueError("Este nome de usuário já está em uso.")
            connection.execute(
                """
                INSERT INTO admin_users
                    (id, username, password_salt, password_hash, is_platform_owner, created_at)
                VALUES (?, ?, ?, ?, 0, ?)
                """,
                (admin_id, admin_username, admin_salt.hex(), admin_digest, created_at),
            )

        connection.execute(
            """
            INSERT INTO rooms
                (id, name, access_code, tipo_evento, event_date, description,
                 privacidade, ativo, senha_hash, owner_admin_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?)
            """,
            (
                room_id,
                name.strip(),
                access_code,
                tipo_evento.strip() or "geral",
                event_date,
                description.strip(),
                privacidade,
                senha_hash,
                admin_id,
                created_at,
            ),
        )
        connection.execute(
            """
            INSERT INTO members
                (id, room_id, display_name, role, session_hash, admin_user_id, created_at)
            VALUES (?, ?, ?, 'owner', ?, ?, ?)
            """,
            (
                owner_id,
                room_id,
                responsavel.strip() or "Organizador",
                _hash_session(session_token),
                admin_id,
                created_at,
            ),
        )

        # O código de acesso da sala também é registrado como um convite ativo.
        connection.execute(
            """
            INSERT INTO convites
                (id, room_id, codigo, tipo, status, criado_em)
            VALUES (?, ?, ?, 'codigo', 'ativo', ?)
            """,
            (uuid.uuid4().hex, room_id, access_code, created_at),
        )

    return {
        "id": room_id,
        "name": name.strip(),
        "access_code": access_code,
        "tipo_evento": tipo_evento or "geral",
        "event_date": event_date,
        "description": description.strip(),
        "privacidade": privacidade,
        "ativo": 1,
        "owner_id": owner_id,
        "session_token": session_token,
        "senha": senha,
        "admin": (
            {"id": admin_id, "username": admin_username} if admin_id else None
        ),
    }


def _generate_unique_access_code() -> str:
    with get_connection() as connection:
        while True:
            code = "".join(
                secrets.choice(ACCESS_CODE_CHARACTERS) for _ in range(12)
            )
            exists = connection.execute(
                "SELECT 1 FROM rooms WHERE access_code = ?",
                (code,),
            ).fetchone()
            if exists is None:
                convite_exists = connection.execute(
                    "SELECT 1 FROM convites WHERE codigo = ?",
                    (code,),
                ).fetchone()
                if convite_exists is None:
                    return code


def get_room_full(room_id: str):
    """Retorna a sala com todos os campos de controle de acesso."""
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, name, access_code, tipo_evento, event_date, description,
                   privacidade, ativo, senha_hash, owner_admin_id, created_at
            FROM rooms
            WHERE id = ?
            """,
            (room_id,),
        ).fetchone()
    return dict(row) if row else None


def update_room_access(
    room_id: str,
    access_code: Optional[str] = None,
    senha: Optional[str] = None,
    privacidade: Optional[str] = None,
    ativo: Optional[int] = None,
):
    """Permite ao dono alterar código, senha, privacidade e status da sala."""
    updates = []
    params = []
    if access_code is not None:
        code = access_code.strip().upper()
        if not code:
            raise ValueError("O código de acesso não pode ficar vazio.")
        # Garante unicidade do código entre salas e convites.
        existing_room = connection_room_with_code(code)
        if existing_room is not None and existing_room["id"] != room_id:
            raise ValueError("Este código de acesso já está em uso por outra sala.")
        existing_convite = connection_convite_with_code(code)
        if existing_convite is not None and existing_convite["room_id"] != room_id:
            raise ValueError("Este código de acesso já está em uso por outra sala.")
        updates.append("access_code = ?")
        params.append(code)
    if senha is not None:
        updates.append("senha_hash = ?")
        params.append(_hash_password(senha) if senha else None)
    if privacidade is not None:
        if privacidade not in ("privada", "link"):
            raise ValueError("Privacidade inválida.")
        updates.append("privacidade = ?")
        params.append(privacidade)
    if ativo is not None:
        updates.append("ativo = ?")
        params.append(1 if ativo else 0)

    if not updates:
        return False

    params.append(room_id)
    with get_connection() as connection:
        cursor = connection.execute(
            f"UPDATE rooms SET {', '.join(updates)} WHERE id = ?",
            params,
        )
    return cursor.rowcount > 0


def connection_room_with_code(code: str):
    with get_connection() as connection:
        return (
            connection.execute(
                "SELECT id FROM rooms WHERE access_code = ?", (code,)
            ).fetchone()
        )


def connection_convite_with_code(code: str):
    with get_connection() as connection:
        return (
            connection.execute(
                "SELECT id, room_id, expira_em, status FROM convites WHERE codigo = ?",
                (code,),
            ).fetchone()
        )


def set_room_active(room_id: str, ativo: bool):
    with get_connection() as connection:
        cursor = connection.execute(
            "UPDATE rooms SET ativo = ? WHERE id = ?",
            (1 if ativo else 0, room_id),
        )
    return cursor.rowcount > 0


def generate_convite(room_id: str, tipo: str = "codigo", expira_em: Optional[str] = None):
    """Gera um novo convite (código de acesso) para a sala."""
    if tipo not in ("codigo", "link"):
        raise ValueError("Tipo de convite inválido.")
    expira_em = _normalize_invite_expiration(expira_em)
    with get_connection() as connection:
        room = connection.execute(
            "SELECT 1 FROM rooms WHERE id = ?", (room_id,)
        ).fetchone()
        if room is None:
            raise ValueError("Sala não encontrada.")
        while True:
            code = "".join(
                secrets.choice(ACCESS_CODE_CHARACTERS) for _ in range(12)
            )
            room_code_exists = connection.execute(
                "SELECT 1 FROM rooms WHERE access_code = ?",
                (code,),
            ).fetchone()
            convite_code_exists = connection.execute(
                "SELECT 1 FROM convites WHERE codigo = ?", (code,)
            ).fetchone()
            if room_code_exists is None and convite_code_exists is None:
                break
        connection.execute(
            """
            INSERT INTO convites
                (id, room_id, codigo, tipo, status, criado_em, expira_em)
            VALUES (?, ?, ?, ?, 'ativo', ?, ?)
            """,
            (
                uuid.uuid4().hex,
                room_id,
                code,
                tipo,
                _now(),
                expira_em,
            ),
        )
    return {"codigo": code, "tipo": tipo, "expira_em": expira_em, "status": "ativo"}


def revoke_convite(room_id: str, convite_id: str):
    """Revoga um convite existente (não pode revogar o código principal da sala)."""
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT id, codigo, status FROM convites
            WHERE id = ? AND room_id = ?
            """,
            (convite_id, room_id),
        ).fetchone()
        if row is None:
            return False
        if row["status"] != "ativo":
            return False
        # Não permite revogar o código principal (access_code) pela tabela de convites
        # apenas marca como revogado; o acesso principal segue em rooms.access_code.
        connection.execute(
            "UPDATE convites SET status = 'revogado' WHERE id = ?",
            (convite_id,),
        )
    return True


def list_convites(room_id: str):
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT id, codigo, tipo, status, criado_em, expira_em, usado_em
            FROM convites
            WHERE room_id = ?
            ORDER BY criado_em DESC
            """,
            (room_id,),
        ).fetchall()
    return [dict(row) for row in rows]


def validate_room_access(room_id: str, code: str, senha: Optional[str] = None):
    """Valida o acesso de um convidado.

    Retorna os dados da sala se o acesso for permitido, ou None caso contrário.
    """
    room = get_room_full(room_id)
    if room is None:
        return None
    if not room["ativo"]:
        return None

    code = "".join(code.upper().split())

    def codigo_valido(codigo: str) -> bool:
        if room["access_code"] and hmac.compare_digest(room["access_code"], codigo):
            return True
        convite = connection_convite_with_code(codigo)
        if convite is None:
            return False
        if convite["status"] != "ativo":
            return False
        if convite["room_id"] != room_id:
            return False
        if convite["expira_em"] is not None:
            expiration = _parse_stored_invite_expiration(convite["expira_em"])
            if expiration is None or expiration <= datetime.now(timezone.utc):
                return False
        return True

    acesso_por_codigo = codigo_valido(code)

    # Senha alternativa (apenas quando configurada).
    acesso_por_senha = False
    if senha and room["senha_hash"]:
        acesso_por_senha = _verify_password(senha, room["senha_hash"])

    # Sala do tipo 'link' permite entrada apenas pelo link (código não obrigatório).
    if room["privacidade"] == "link" and not acesso_por_codigo and not senha:
        return room

    if acesso_por_codigo or acesso_por_senha:
        # Marca uso do convite quando aplicável.
        try:
            with get_connection() as conn:
                conn.execute(
                    "UPDATE convites SET usado_em = ? WHERE codigo = ? AND room_id = ? AND status = 'ativo'",
                    (_now(), code, room_id),
                )
        except Exception:
            pass
        return room

    return None


# ---------------------------------------------------------------------------
# Log persistente de auditoria de ações administrativas
# ---------------------------------------------------------------------------

def write_audit_log(
    room_id: str,
    action: str,
    resource_type: str,
    resource_id: Optional[str] = None,
    admin_user_id: Optional[str] = None,
    member_id: Optional[str] = None,
):
    """Registra uma ação administrativa no log persistente de auditoria.

    Não armazena senhas, tokens de sessão ou cookies.
    """
    audit_id = uuid.uuid4().hex
    with get_connection() as connection:
        connection.execute(
            """
            INSERT INTO audit_log
                (id, room_id, admin_user_id, member_id, action, resource_type, resource_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                audit_id,
                room_id,
                admin_user_id,
                member_id,
                action,
                resource_type,
                resource_id,
                _now(),
            ),
        )
    return audit_id


def get_audit_logs(
    room_id: str,
    admin_user_id: Optional[str] = None,
    action: Optional[str] = None,
    limit: int = 100,
):
    """Retorna registros de auditoria de uma sala, filtrados opcionalmente.

    Apenas registros da sala especificada são retornados (isolamento por sala).
    """
    with get_connection() as connection:
        query = """
            SELECT id, room_id, admin_user_id, member_id, action,
                   resource_type, resource_id, created_at
            FROM audit_log
            WHERE room_id = ?
        """
        params: list = [room_id]
        if admin_user_id is not None:
            query += " AND admin_user_id = ?"
            params.append(admin_user_id)
        if action is not None:
            query += " AND action = ?"
            params.append(action)
        query += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)
        rows = connection.execute(query, params).fetchall()
    return [dict(row) for row in rows]
