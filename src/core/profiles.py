"""Perfiles locales de usuario y su relación con el personaje.

Un perfil no es una cuenta con autenticación: separa datos dentro de la misma
instalación. Las contraseñas, el cifrado y la sincronización quedan fuera de
esta capa.
"""

from __future__ import annotations

import logging
import threading
import uuid
from typing import Any, Dict, List

from src.core.relationship import stage_for, stage_info

logger = logging.getLogger(__name__)

DEFAULT_PROFILE_ID = "default"
ACTIVE_USER_KEY = "active_user_id"
VALID_RESPONSE_STYLES = ("concise", "balanced", "detailed")
PREFERENCE_LIMITS: Dict[str, int] = {
    "about": 500,
    "interests": 300,
    "communication": 300,
}


class ProfileManager:
    def __init__(
        self,
        db_manager,
        memory_manager=None,
        state_manager=None,
    ):
        self._db = db_manager
        self._memory_manager = memory_manager
        self._state_manager = state_manager
        self._lock = threading.RLock()

    # ── Active profile ─────────────────────────────────────────────────

    def get_active_user_id(self) -> str:
        row = self._db.execute(
            "SELECT value FROM user_profile WHERE key = ?", (ACTIVE_USER_KEY,)
        ).fetchone()
        candidate = row["value"] if row else None
        if candidate and self.get_profile(candidate) is not None:
            return candidate
        return DEFAULT_PROFILE_ID

    def _set_active_user_id(self, user_id: str) -> None:
        self._db.execute(
            "INSERT INTO user_profile (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = CURRENT_TIMESTAMP",
            (ACTIVE_USER_KEY, user_id),
        )
        self._db.commit()

    # ── CRUD ───────────────────────────────────────────────────────────

    def list_profiles(self) -> List[Dict[str, Any]]:
        rows = self._db.execute(
            "SELECT id, display_name, preferred_name, language, response_style, "
            "created_at, updated_at, last_seen_at FROM profiles "
            "ORDER BY (id = 'default') DESC, created_at ASC, id ASC"
        ).fetchall()
        return [self._with_relationship(dict(row)) for row in rows]

    def get_profile(self, user_id: str) -> Dict[str, Any] | None:
        row = self._db.execute(
            "SELECT id, display_name, preferred_name, language, response_style, "
            "created_at, updated_at, last_seen_at FROM profiles WHERE id = ?",
            (user_id,),
        ).fetchone()
        return self._with_relationship(dict(row)) if row else None

    def _with_relationship(self, profile: Dict[str, Any]) -> Dict[str, Any]:
        uid = profile["id"]
        profile["preferences"] = self.get_preferences(uid)
        state_row = self._db.execute(
            "SELECT happiness, energy, curiosity, closeness, connection "
            "FROM user_state WHERE user_id = ?",
            (uid,),
        ).fetchone()
        closeness = 0.1
        connection = 0.5
        if state_row is not None:
            closeness = self._safe_float(state_row["closeness"], closeness)
            connection = self._safe_float(state_row["connection"], connection)

        stats = self._db.execute(
            "SELECT COUNT(*) AS n, MIN(timestamp) AS first_at, MAX(timestamp) AS last_at "
            "FROM interaction_log WHERE user_id = ?",
            (uid,),
        ).fetchone()
        info = stage_info(closeness)
        relationship = {
            "closeness": closeness,
            "connection": connection,
            "stage": self._relationship_stage(closeness),
            "next_stage": info.next_stage,
            "next_threshold": info.next_threshold,
            "stage_progress": info.progress,
            "interaction_count": int(stats["n"] or 0) if stats else 0,
            "first_interaction_at": stats["first_at"] if stats else None,
            "last_interaction_at": stats["last_at"] if stats else None,
        }
        profile["relationship"] = relationship
        return profile

    # ── Per-profile preferences ────────────────────────────────────────

    def get_preferences(self, user_id: str) -> Dict[str, str]:
        """Devuelve las preferencias del perfil indicado con las claves siempre presentes."""
        preferences: Dict[str, str] = {key: "" for key in PREFERENCE_LIMITS}
        rows = self._db.execute(
            "SELECT key, value FROM user_preferences WHERE user_id = ?",
            (user_id,),
        ).fetchall()
        for row in rows:
            key = row["key"]
            if key in preferences:
                preferences[key] = row["value"] or ""
        return preferences

    def update_preferences(
        self, user_id: str, **fields
    ) -> Dict[str, str] | None:
        """Guarda las preferencias editables de un perfil; devuelve None si no existe."""
        unknown = sorted(key for key in fields if key not in PREFERENCE_LIMITS)
        if unknown:
            raise ValueError(f"Unknown preference key(s): {', '.join(unknown)}")
        if self.get_profile(user_id) is None:
            return None
        with self._lock:
            for key, raw in fields.items():
                text = "" if raw is None else str(raw)
                value = text.strip()[: PREFERENCE_LIMITS[key]]
                if value:
                    self._db.execute(
                        "INSERT INTO user_preferences (user_id, key, value) "
                        "VALUES (?, ?, ?) "
                        "ON CONFLICT(user_id, key) DO UPDATE SET "
                        "value = excluded.value, updated_at = CURRENT_TIMESTAMP",
                        (user_id, key, value),
                    )
                else:
                    self._db.execute(
                        "DELETE FROM user_preferences WHERE user_id = ? AND key = ?",
                        (user_id, key),
                    )
            self._db.commit()
        return self.get_preferences(user_id)

    @staticmethod
    def _safe_float(value, fallback: float) -> float:
        try:
            return min(1.0, max(0.0, float(value)))
        except (TypeError, ValueError):
            return fallback

    @staticmethod
    def _relationship_stage(closeness: float) -> str:
        return stage_for(closeness)

    def create_profile(
        self,
        display_name: str,
        preferred_name: str = "",
        language: str = "es",
        response_style: str = "balanced",
    ) -> Dict[str, Any]:
        name = self._clean_name(display_name)
        with self._lock:
            user_id = uuid.uuid4().hex
            self._db.execute(
                "INSERT INTO profiles (id, display_name, preferred_name, language, "
                "response_style) VALUES (?, ?, ?, ?, ?)",
                (
                    user_id,
                    name,
                    (preferred_name or "").strip()[:80],
                    self._clean_language(language),
                    self._clean_style(response_style),
                ),
            )
            self._db.commit()
        logger.info("Created profile %s", user_id)
        return self.get_profile(user_id)

    def update_profile(self, user_id: str, **fields) -> Dict[str, Any] | None:
        current = self.get_profile(user_id)
        if current is None:
            return None
        updates: Dict[str, Any] = {}
        if "display_name" in fields:
            updates["display_name"] = self._clean_name(fields["display_name"])
        if "preferred_name" in fields:
            updates["preferred_name"] = str(fields["preferred_name"] or "").strip()[:80]
        if "language" in fields:
            updates["language"] = self._clean_language(fields["language"])
        if "response_style" in fields:
            updates["response_style"] = self._clean_style(fields["response_style"])
        if not updates:
            return current
        assignments = ", ".join(f"{column} = ?" for column in updates)
        params = list(updates.values()) + [user_id]
        with self._lock:
            self._db.execute(
                f"UPDATE profiles SET {assignments}, updated_at = CURRENT_TIMESTAMP "
                "WHERE id = ?",
                params,
            )
            self._db.commit()
        return self.get_profile(user_id)

    def _clean_name(self, value: str) -> str:
        name = str(value or "").strip()
        if not name:
            raise ValueError("display_name cannot be empty")
        return name[:80]

    @staticmethod
    def _clean_language(value: str) -> str:
        language = str(value or "es").strip().lower()
        return language if language in ("es", "en") else "es"

    @staticmethod
    def _clean_style(value: str) -> str:
        style = str(value or "balanced").strip().lower()
        return style if style in VALID_RESPONSE_STYLES else "balanced"

    def delete_profile(self, user_id: str) -> bool:
        with self._lock:
            if user_id == DEFAULT_PROFILE_ID or user_id == self.get_active_user_id():
                return False
            count = self._db.execute("SELECT COUNT(*) FROM profiles").fetchone()[0]
            if count <= 1 or self.get_profile(user_id) is None:
                return False
            if self._memory_manager is not None:
                self._memory_manager.delete_user_data(user_id)
            else:
                for table in (
                    "notes", "reminders", "interaction_log", "episodic_log",
                    "user_preferences", "user_state",
                ):
                    self._db.execute(
                        f"DELETE FROM {table} WHERE user_id = ?", (user_id,)
                    )
            self._db.execute(
                "DELETE FROM user_preferences WHERE user_id = ?", (user_id,)
            )
            self._db.execute("DELETE FROM user_state WHERE user_id = ?", (user_id,))
            self._db.execute("DELETE FROM profiles WHERE id = ?", (user_id,))
            self._db.commit()
        logger.info("Deleted profile %s", user_id)
        return True

    # ── Switching ──────────────────────────────────────────────────────

    def switch_profile(self, user_id: str) -> bool:
        """Activa otro perfil guardando el estado emocional del saliente."""
        with self._lock:
            target = self.get_profile(user_id)
            if target is None:
                return False
            current_id = self.get_active_user_id()
            if current_id == user_id:
                return True
            if self._memory_manager is not None and self._state_manager is not None:
                self._state_manager.save_to_preferences(self._memory_manager)
                self._memory_manager.set_user(user_id)
                self._state_manager.reset_to_defaults()
                self._state_manager.load_from_preferences(self._memory_manager)
            elif self._memory_manager is not None:
                self._memory_manager.set_user(user_id)
            self._set_active_user_id(user_id)
            self._db.execute(
                "UPDATE profiles SET last_seen_at = CURRENT_TIMESTAMP WHERE id = ?",
                (user_id,),
            )
            self._db.commit()
        logger.info("Switched active profile to %s", user_id)
        return True
