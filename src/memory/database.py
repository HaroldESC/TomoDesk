import logging
import sqlite3
import threading
from pathlib import Path

from src.config.secure_files import secure_file

logger = logging.getLogger(__name__)

_CREATE_TABLES_SQL = [
    # Preferencias globales de la instalación (UI, ventana, hints). No es el
    # perfil de usuario: eso vive en ``profiles``/``user_preferences``.
    """
    CREATE TABLE IF NOT EXISTS user_profile (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        key TEXT UNIQUE NOT NULL,
        value TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS notes (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL DEFAULT 'default',
        title TEXT NOT NULL,
        content TEXT,
        tags TEXT,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS reminders (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        user_id TEXT NOT NULL DEFAULT 'default',
        message TEXT NOT NULL,
        trigger_time TIMESTAMP NOT NULL,
        recurring TEXT DEFAULT NULL,
        active INTEGER DEFAULT 1,
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS interaction_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        user_id TEXT NOT NULL DEFAULT 'default',
        event_type TEXT NOT NULL,
        data_json TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS episodic_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        user_id TEXT NOT NULL DEFAULT 'default',
        summary TEXT NOT NULL,
        importance_score REAL DEFAULT 0.5,
        source TEXT DEFAULT 'manual',
        chroma_id TEXT,
        kind TEXT NOT NULL DEFAULT 'event',
        status TEXT NOT NULL DEFAULT 'active',
        closed_at TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS profiles (
        id TEXT PRIMARY KEY,
        display_name TEXT NOT NULL,
        preferred_name TEXT DEFAULT '',
        language TEXT DEFAULT 'es',
        response_style TEXT DEFAULT 'balanced',
        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        last_seen_at TIMESTAMP
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_preferences (
        user_id TEXT NOT NULL,
        key TEXT NOT NULL,
        value TEXT,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
        PRIMARY KEY (user_id, key)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS user_state (
        user_id TEXT PRIMARY KEY,
        happiness REAL,
        energy REAL,
        curiosity REAL,
        closeness REAL,
        connection REAL,
        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """,
]

#: Columnas añadidas después de la v1.10 y que hay que migrar en bases vivas.
_USER_SCOPED_TABLES = ("notes", "reminders", "interaction_log", "episodic_log")

_DEFAULT_PROFILE_KEYS = [
    ("name", "User"),
    ("language", "es"),
]


class DatabaseManager:
    def __init__(self, db_path: str | Path):
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row

    def initialize(self) -> None:
        with self._lock:
            try:
                secure_file(self._db_path)
            except Exception:
                logger.warning(
                    "Failed to secure database file %s", self._db_path, exc_info=True
                )
            self._conn.executescript("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys = ON;")
            for ddl in _CREATE_TABLES_SQL:
                self._conn.execute(ddl)

            self._migrate()

            for key, value in _DEFAULT_PROFILE_KEYS:
                self._conn.execute(
                    "INSERT OR IGNORE INTO user_profile (key, value) VALUES (?, ?)",
                    (key, value),
                )

            self._conn.execute(
                "INSERT OR IGNORE INTO profiles (id, display_name, preferred_name, language) "
                "VALUES ('default', 'User', '', 'es')"
            )
            self._conn.execute(
                "INSERT OR IGNORE INTO user_profile (key, value) VALUES ('active_user_id', 'default')"
            )
            self._conn.commit()

    def execute(self, sql: str, params=()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def execute_many(self, sql: str, params_list: list[tuple]) -> None:
        if not params_list:
            return
        with self._lock:
            self._conn.executemany(sql, params_list)

    def commit(self) -> None:
        with self._lock:
            self._conn.commit()

    def _migrate(self) -> None:
        """Migraciones idempotentes de bases anteriores a perfiles.

        Las filas antiguas no tenían dueño: se asignan al perfil ``default``
        para que sigan visibles tras actualizar. ``PRAGMA table_info`` evita
        depender del texto del error de SQLite.
        """
        self._add_column_if_missing("episodic_log", "chroma_id", "TEXT")
        self._add_column_if_missing("episodic_log", "kind", "TEXT NOT NULL DEFAULT 'event'")
        self._add_column_if_missing(
            "episodic_log", "status", "TEXT NOT NULL DEFAULT 'active'"
        )
        self._add_column_if_missing("episodic_log", "closed_at", "TIMESTAMP")
        for table in _USER_SCOPED_TABLES:
            self._add_column_if_missing(
                table, "user_id", "TEXT NOT NULL DEFAULT 'default'"
            )
            self._conn.execute(
                f"CREATE INDEX IF NOT EXISTS idx_{table}_user_id ON {table}(user_id)"
            )

    def _add_column_if_missing(self, table: str, column: str, definition: str) -> None:
        columns = {
            row[1] for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        }
        if column not in columns:
            self._conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")

    def vacuum(self) -> None:
        """Rebuild the database file to reclaim space from deleted rows.

        ``VACUUM`` cannot run inside a transaction, so the lock is held while
        the command is issued and the connection is committed cleanly.
        """
        with self._lock:
            try:
                self._conn.execute("VACUUM")
                self._conn.commit()
                logger.info("Database vacuumed: %s", self._db_path)
            except sqlite3.Error:
                logger.error("Failed to vacuum database %s", self._db_path, exc_info=True)
                raise

    def _get_connection(self) -> sqlite3.Connection:
        return self._conn

    def close(self) -> None:
        with self._lock:
            self._conn.close()
