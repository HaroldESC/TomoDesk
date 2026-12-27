import json
import logging
import threading
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any, Dict, List

from src.memory.recall import rank_episodic

if TYPE_CHECKING:  # avoids importing chromadb through this module
    from src.memory.chroma_manager import ChromaManager
    from src.memory.database import DatabaseManager

logger = logging.getLogger(__name__)

DEFAULT_USER_ID = "default"
STATE_FIELDS = ("happiness", "energy", "curiosity", "closeness", "connection")
VALID_GOAL_STATUSES = ("active", "completed", "abandoned")
_USER_COLLECTIONS = (
    "personality",
    "memories",
    "episodic_memory",
    "notes_index",
    "context_rules",
)


class MemoryManager:
    """Facade over the three memory tiers (short/mid/long term).

    Short-term memory lives in a plain list and is touched from several
    threads (GUI chat, overlay chat workers, event triggers), so every
    mutation goes through ``_short_term_lock``.
    """

    def __init__(
        self,
        db_manager: "DatabaseManager",
        chroma_manager: "ChromaManager",
        config: dict,
    ):
        self._db = db_manager
        self._chroma = chroma_manager
        self._config = config
        self._user_id = DEFAULT_USER_ID
        self._user_lock = threading.RLock()
        self.short_term_messages: List[Dict[str, str]] = []
        self._short_term_lock = threading.Lock()

    # ── User scope ─────────────────────────────────────────────────────

    @property
    def user_id(self) -> str:
        return self._user_id

    def set_user(self, user_id: str) -> None:
        """Cambia el perfil activo y descarta la memoria de corto plazo."""
        if not isinstance(user_id, str) or not user_id.strip():
            raise ValueError("user_id must be a non-empty string")
        with self._user_lock:
            if user_id == self._user_id:
                return
            self.clear_short_term()
            self._user_id = user_id

    def _uid(self, user_id: str | None = None) -> str:
        return user_id or self._user_id

    @staticmethod
    def _owner(metadata: Dict | None) -> str:
        """Dueño de un documento de Chroma; los antiguos son del perfil default."""
        return str((metadata or {}).get("user_id") or DEFAULT_USER_ID)

    def _owned(self, items: List[Dict[str, Any]], user_id: str | None = None) -> List[Dict[str, Any]]:
        uid = self._uid(user_id)
        return [i for i in items if self._owner(i.get("metadata")) == uid]

    def _short_term_config(self) -> tuple[bool, int]:
        memory_config = self._config.get("memory", {})
        enabled = bool(memory_config.get("short_term_enabled", True))
        max_messages = int(memory_config.get("max_short_term_messages", 20))
        return enabled, max(1, max_messages)

    # ── Short-term memory ──────────────────────────────────────────────

    def add_message(self, role: str, content: str) -> None:
        enabled, max_messages = self._short_term_config()
        if not enabled:
            return
        with self._short_term_lock:
            self.short_term_messages.append(
                {"role": role, "content": content, "timestamp": datetime.now().isoformat()}
            )
            while len(self.short_term_messages) > max_messages:
                self.short_term_messages.pop(0)

    def get_recent_messages(self, n: int | None = None) -> List[Dict[str, str]]:
        enabled, _ = self._short_term_config()
        if not enabled:
            return []
        with self._short_term_lock:
            if n is None:
                return list(self.short_term_messages)
            return list(self.short_term_messages[-n:])

    def clear_short_term(self) -> None:
        with self._short_term_lock:
            self.short_term_messages.clear()

    # ── Notes (SQLite) ─────────────────────────────────────────────────

    def add_note(
        self, title: str, content: str, tags: str = "", user_id: str | None = None
    ) -> int:
        uid = self._uid(user_id)
        cursor = self._db.execute(
            "INSERT INTO notes (user_id, title, content, tags) VALUES (?, ?, ?, ?)",
            (uid, title, content, tags),
        )
        self._db.commit()
        note_id = cursor.lastrowid
        self._index_note(note_id, title, content, uid)
        return note_id

    def _index_note(self, note_id: int, title: str, content: str, user_id: str) -> None:
        document = f"{title}\n{content}"
        self._chroma.add_to_collection(
            "notes_index",
            documents=[document],
            metadatas=[{"note_id": note_id, "title": title, "user_id": user_id}],
            ids=[f"note_{note_id}"],
        )

    def _deindex_note(self, note_id: int) -> None:
        try:
            self._chroma.delete_from_collection("notes_index", [f"note_{note_id}"])
        except Exception:
            logger.warning(f"Failed to deindex note {note_id}", exc_info=True)

    def search_notes_semantic(
        self, query: str, n: int = 5, user_id: str | None = None
    ) -> List[Dict]:
        candidates = self._chroma.query_collection(
            "notes_index", query, n_results=max(n * 4, 20)
        )
        return self._owned(candidates, user_id)[:n]

    def get_note(self, note_id: int, user_id: str | None = None) -> Dict | None:
        cursor = self._db.execute(
            "SELECT * FROM notes WHERE id = ? AND user_id = ?",
            (note_id, self._uid(user_id)),
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    def list_notes(self, user_id: str | None = None) -> List[Dict]:
        cursor = self._db.execute(
            "SELECT * FROM notes WHERE user_id = ? ORDER BY id DESC LIMIT 500",
            (self._uid(user_id),),
        )
        return [dict(row) for row in cursor.fetchall()]

    def update_note(
        self,
        note_id: int,
        title: str | None = None,
        content: str | None = None,
        tags: str | None = None,
    ) -> None:
        fields = []
        params = []
        if title is not None:
            fields.append("title = ?")
            params.append(title)
        if content is not None:
            fields.append("content = ?")
            params.append(content)
        if tags is not None:
            fields.append("tags = ?")
            params.append(tags)
        if not fields:
            return
        fields.append("updated_at = CURRENT_TIMESTAMP")
        params.extend([note_id, self._user_id])
        self._db.execute(
            f"UPDATE notes SET {', '.join(fields)} WHERE id = ? AND user_id = ?", params
        )
        self._db.commit()

    def delete_note(self, note_id: int) -> None:
        uid = self._user_id
        if self.get_note(note_id, uid) is None:
            return
        self._deindex_note(note_id)
        self._db.execute(
            "DELETE FROM notes WHERE id = ? AND user_id = ?", (note_id, uid)
        )
        self._db.commit()

    # ── Reminders (SQLite) ─────────────────────────────────────────────

    def add_reminder(
        self,
        message: str,
        trigger_time: str,
        recurring: str | None = None,
        user_id: str | None = None,
    ) -> int:
        cursor = self._db.execute(
            "INSERT INTO reminders (user_id, message, trigger_time, recurring) "
            "VALUES (?, ?, ?, ?)",
            (self._uid(user_id), message, trigger_time, recurring),
        )
        self._db.commit()
        return cursor.lastrowid

    def get_due_reminders(self, user_id: str | None = None) -> List[Dict]:
        uid = self._uid(user_id)
        cursor = self._db.execute(
            "SELECT * FROM reminders WHERE user_id = ? "
            "AND trigger_time <= datetime('now') AND active = 1",
            (uid,),
        )
        return [dict(row) for row in cursor.fetchall()]

    def deactivate_reminder(self, reminder_id: int) -> None:
        self._db.execute(
            "UPDATE reminders SET active = 0 WHERE id = ? AND user_id = ?",
            (reminder_id, self._user_id),
        )
        self._db.commit()

    def list_reminders(
        self, active_only: bool = True, user_id: str | None = None
    ) -> List[Dict]:
        uid = self._uid(user_id)
        if active_only:
            cursor = self._db.execute(
                "SELECT * FROM reminders WHERE user_id = ? AND active = 1 "
                "ORDER BY trigger_time ASC",
                (uid,),
            )
        else:
            cursor = self._db.execute(
                "SELECT * FROM reminders WHERE user_id = ? ORDER BY trigger_time ASC",
                (uid,),
            )
        return [dict(row) for row in cursor.fetchall()]

    # ── Interaction log (SQLite) ───────────────────────────────────────

    def log_interaction(
        self,
        event_type: str,
        data: Dict | None = None,
        user_id: str | None = None,
    ) -> None:
        data_json = json.dumps(data) if data else None
        self._db.execute(
            "INSERT INTO interaction_log (user_id, event_type, data_json) VALUES (?, ?, ?)",
            (self._uid(user_id), event_type, data_json),
        )
        self._db.commit()

    def log_interactions_batch(
        self,
        events: list[tuple[str, Dict | None]],
        user_id: str | None = None,
    ) -> None:
        if not events:
            return
        uid = self._uid(user_id)
        params = [
            (uid, event_type, json.dumps(data) if data else None)
            for event_type, data in events
        ]
        self._db.execute_many(
            "INSERT INTO interaction_log (user_id, event_type, data_json) VALUES (?, ?, ?)",
            params,
        )
        self._db.commit()

    # ── Episodic log (SQLite) ──────────────────────────────────────────

    def add_episodic_log(
        self,
        summary: str,
        importance_score: float,
        source: str,
        chroma_id: str | None = None,
        user_id: str | None = None,
        kind: str = "event",
        status: str = "active",
    ) -> int:
        if status not in VALID_GOAL_STATUSES:
            raise ValueError(f"Invalid goal status: {status}")
        cursor = self._db.execute(
            "INSERT INTO episodic_log "
            "(user_id, summary, importance_score, source, chroma_id, kind, status) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                self._uid(user_id),
                summary,
                importance_score,
                source,
                chroma_id,
                kind,
                status if kind == "goal" else "active",
            ),
        )
        self._db.commit()
        return cursor.lastrowid

    # ── Global app preferences (SQLite) ────────────────────────────────
    # ``user_profile`` conserva su nombre histórico, pero solo guarda
    # preferencias de la instalación (ventana, overlay, hints). Los datos
    # personales están en ``user_preferences`` y ``user_state``.

    def get_preference(self, key: str) -> str | None:
        cursor = self._db.execute(
            "SELECT value FROM user_profile WHERE key = ?", (key,)
        )
        row = cursor.fetchone()
        return row["value"] if row else None

    def set_preference(self, key: str, value: str) -> None:
        self._db.execute(
            "INSERT INTO user_profile (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, "
            "updated_at = CURRENT_TIMESTAMP",
            (key, value),
        )
        self._db.commit()

    # ── Per-user preferences and emotional state (SQLite) ──────────────

    def get_user_preference(self, key: str, user_id: str | None = None) -> str | None:
        cursor = self._db.execute(
            "SELECT value FROM user_preferences WHERE user_id = ? AND key = ?",
            (self._uid(user_id), key),
        )
        row = cursor.fetchone()
        return row["value"] if row else None

    def set_user_preference(
        self, key: str, value: str, user_id: str | None = None
    ) -> None:
        self._db.execute(
            "INSERT INTO user_preferences (user_id, key, value) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value, "
            "updated_at = CURRENT_TIMESTAMP",
            (self._uid(user_id), key, value),
        )
        self._db.commit()

    def load_user_state(self, user_id: str | None = None) -> Dict[str, float] | None:
        cursor = self._db.execute(
            "SELECT happiness, energy, curiosity, closeness, connection "
            "FROM user_state WHERE user_id = ?",
            (self._uid(user_id),),
        )
        row = cursor.fetchone()
        if row is None:
            return None
        result: Dict[str, float] = {}
        for field in STATE_FIELDS:
            try:
                result[field] = min(1.0, max(0.0, float(row[field])))
            except (TypeError, ValueError):
                continue
        return result or None

    def save_user_state(
        self, state: Dict[str, float], user_id: str | None = None
    ) -> None:
        uid = self._uid(user_id)
        values = [state.get(field, 0.5) for field in STATE_FIELDS]
        self._db.execute(
            "INSERT INTO user_state "
            "(user_id, happiness, energy, curiosity, closeness, connection, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP) "
            "ON CONFLICT(user_id) DO UPDATE SET "
            "happiness=excluded.happiness, energy=excluded.energy, "
            "curiosity=excluded.curiosity, closeness=excluded.closeness, "
            "connection=excluded.connection, updated_at=CURRENT_TIMESTAMP",
            (uid, *values),
        )
        self._db.commit()

    # ── Long-term memory (ChromaDB) ────────────────────────────────────

    def add_long_term_memory(
        self,
        content: str,
        memory_type: str,
        importance: float = 0.5,
        metadata: Dict | None = None,
    ) -> str:
        doc_id = uuid.uuid4().hex
        meta = {
            "type": memory_type,
            "timestamp": datetime.now().isoformat(),
            "importance": importance,
            "user_id": self._user_id,
        }
        if metadata:
            meta.update(metadata)
        self._chroma.add_to_collection(
            "memories", [content], [meta], [doc_id]
        )
        return doc_id

    def query_memories(
        self, query: str, n: int = 5, user_id: str | None = None
    ) -> List[Dict[str, Any]]:
        candidates = self._chroma.query_collection(
            "memories", query, n_results=max(n * 4, 20)
        )
        return self._owned(candidates, user_id)[:n]

    # ── Personality (ChromaDB) ─────────────────────────────────────────

    def add_personality_trait(self, description: str) -> str:
        doc_id = uuid.uuid4().hex
        meta = {"trait": description[:50], "user_id": self._user_id}
        self._chroma.add_to_collection(
            "personality", [description], [meta], [doc_id]
        )
        return doc_id

    def query_personality(
        self, query: str, n: int = 3, user_id: str | None = None
    ) -> List[Dict[str, Any]]:
        candidates = self._chroma.query_collection(
            "personality", query, n_results=max(n * 4, 20)
        )
        return self._owned(candidates, user_id)[:n]

    # ── Context rules (ChromaDB) ───────────────────────────────────────

    def add_context_rule(
        self,
        trigger_desc: str,
        app: str | None = None,
        document: str = "",
        active: bool = True,
    ) -> str:
        doc_id = uuid.uuid4().hex
        meta = {
            "trigger": trigger_desc,
            "app": app or "",
            "active": bool(active),
            "user_id": self._user_id,
        }
        self._chroma.add_to_collection(
            "context_rules", [document or trigger_desc], [meta], [doc_id]
        )
        return doc_id

    def get_context_rules(
        self, include_inactive: bool = False, user_id: str | None = None
    ) -> List[Dict[str, Any]]:
        rules = self._owned(self._chroma.get_all("context_rules"), user_id)
        if include_inactive:
            return rules
        return [r for r in rules if r.get("metadata", {}).get("active", True)]

    def update_context_rule(
        self,
        doc_id: str,
        trigger_desc: str,
        app: str | None = None,
        document: str = "",
        active: bool = True,
    ) -> bool:
        existing = {r.get("id"): r for r in self.get_context_rules(include_inactive=True)}
        if doc_id not in existing:
            return False
        meta = {
            "trigger": trigger_desc,
            "app": app or "",
            "active": bool(active),
            "user_id": self._user_id,
        }
        self._chroma.update_in_collection(
            "context_rules",
            [doc_id],
            documents=[document or trigger_desc],
            metadatas=[meta],
        )
        return True

    def delete_context_rule(self, doc_id: str) -> bool:
        existing = {r.get("id") for r in self.get_context_rules(include_inactive=True)}
        if doc_id not in existing:
            return False
        self._chroma.delete_from_collection("context_rules", [doc_id])
        return True

    # ── Episodic memory (ChromaDB + SQLite) ────────────────────────────

    def add_episodic_memory(
        self,
        summary: str,
        importance_score: float,
        source: str = "manual",
        kind: str = "event",
        user_id: str | None = None,
    ) -> str:
        uid = self._uid(user_id)
        doc_id = f"episodic_{uuid.uuid4().hex[:12]}"
        resolved_kind = kind or "event"
        meta = {
            "timestamp": datetime.now().isoformat(),
            "importance_score": importance_score,
            "source": source,
            "kind": resolved_kind,
            "user_id": uid,
        }
        if resolved_kind == "goal":
            meta["status"] = "active"
        self._chroma.add_to_collection(
            "episodic_memory", [summary], [meta], [doc_id]
        )
        self.add_episodic_log(
            summary, importance_score, source, chroma_id=doc_id, user_id=uid,
            kind=resolved_kind,
        )
        return doc_id

    # ── Goals (episodic entries with lifecycle) ────────────────────────

    def add_goal(
        self,
        summary: str,
        importance_score: float = 0.7,
        source: str = "manual",
        user_id: str | None = None,
    ) -> int:
        """Crea un objetivo activo y devuelve su id en ``episodic_log``."""
        text = str(summary or "").strip()
        if not text:
            raise ValueError("goal summary cannot be empty")
        uid = self._uid(user_id)
        doc_id = f"episodic_{uuid.uuid4().hex[:12]}"
        log_id = self.add_episodic_log(
            text,
            importance_score,
            source,
            chroma_id=doc_id,
            user_id=uid,
            kind="goal",
            status="active",
        )
        meta = {
            "timestamp": datetime.now().isoformat(),
            "importance_score": importance_score,
            "source": source,
            "kind": "goal",
            "status": "active",
            "user_id": uid,
        }
        try:
            self._chroma.add_to_collection("episodic_memory", [text], [meta], [doc_id])
        except Exception:
            logger.warning("Could not index goal in ChromaDB", exc_info=True)
        return log_id

    def list_goals(
        self,
        status: str | None = None,
        user_id: str | None = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """Lista objetivos del perfil; activos primero y más recientes antes."""
        if status is not None and status not in VALID_GOAL_STATUSES:
            raise ValueError(f"Invalid goal status: {status}")
        sql = (
            "SELECT id, timestamp, summary, importance_score, source, chroma_id, "
            "kind, status, closed_at FROM episodic_log "
            "WHERE user_id = ? AND kind = 'goal'"
        )
        params: list[Any] = [self._uid(user_id)]
        if status is not None:
            sql += " AND status = ?"
            params.append(status)
        sql += (
            " ORDER BY CASE WHEN status = 'active' THEN 0 ELSE 1 END, "
            "timestamp DESC, id DESC LIMIT ?"
        )
        params.append(max(1, int(limit)))
        rows = self._db.execute(sql, tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def get_goal(self, log_id: int, user_id: str | None = None) -> Dict[str, Any] | None:
        row = self._db.execute(
            "SELECT id, timestamp, summary, importance_score, source, chroma_id, "
            "kind, status, closed_at FROM episodic_log "
            "WHERE id = ? AND user_id = ? AND kind = 'goal'",
            (log_id, self._uid(user_id)),
        ).fetchone()
        return dict(row) if row else None

    def set_goal_status(
        self, log_id: int, status: str, user_id: str | None = None
    ) -> bool:
        """Cambia el ciclo de vida de un objetivo (SQLite + metadata Chroma)."""
        if status not in VALID_GOAL_STATUSES:
            raise ValueError(f"Invalid goal status: {status}")
        uid = self._uid(user_id)
        goal = self.get_goal(log_id, user_id=uid)
        if goal is None:
            return False
        self._db.execute(
            "UPDATE episodic_log SET status = ?, "
            "closed_at = CASE WHEN ? = 'active' THEN NULL ELSE CURRENT_TIMESTAMP END "
            "WHERE id = ? AND user_id = ? AND kind = 'goal'",
            (status, status, log_id, uid),
        )
        self._db.commit()

        chroma_id = goal.get("chroma_id")
        if chroma_id:
            meta = {
                "timestamp": goal.get("timestamp") or datetime.now().isoformat(),
                "importance_score": goal.get("importance_score", 0.7),
                "source": goal.get("source", "manual"),
                "kind": "goal",
                "status": status,
                "user_id": uid,
            }
            try:
                self._chroma.update_in_collection(
                    "episodic_memory",
                    [chroma_id],
                    documents=[goal.get("summary", "")],
                    metadatas=[meta],
                )
            except Exception:
                logger.warning(
                    "Could not update goal status in ChromaDB", exc_info=True
                )
        return True

    def query_episodic(
        self,
        query: str,
        n: int = 3,
        purpose: str = "chat",
        user_id: str | None = None,
    ) -> List[Dict[str, Any]]:
        """Recupera y ordena recuerdos por similitud, importancia y recencia."""
        candidates = self._chroma.query_collection(
            "episodic_memory", query, n_results=max(n * 6, 20)
        )
        owned = self._owned(candidates, user_id)
        return rank_episodic(owned, limit=n, purpose=purpose)

    def recall_episodic(
        self, query: str, n: int = 3, purpose: str = "proactive"
    ) -> List[Dict[str, Any]]:
        return self.query_episodic(query, n=n, purpose=purpose)

    def list_episodic_log(self, user_id: str | None = None) -> List[Dict]:
        cursor = self._db.execute(
            "SELECT id, timestamp, summary, importance_score, source, chroma_id, "
            "kind, status, closed_at, user_id FROM episodic_log WHERE user_id = ? "
            "ORDER BY timestamp DESC LIMIT 500",
            (self._uid(user_id),),
        )
        return [dict(row) for row in cursor.fetchall()]

    def has_recent_suggestion(self, hours: int = 1) -> bool:
        cursor = self._db.execute(
            "SELECT 1 FROM episodic_log WHERE user_id = ? AND source = 'suggestion' "
            "AND timestamp > datetime('now', ?) LIMIT 1",
            (self._user_id, f"-{hours} hours"),
        )
        return cursor.fetchone() is not None

    def delete_episodic_memory(self, log_id: int) -> bool:
        cursor = self._db.execute(
            "SELECT summary, chroma_id FROM episodic_log WHERE id = ? AND user_id = ?",
            (log_id, self._user_id),
        )
        row = cursor.fetchone()
        if not row:
            return False

        chroma_id = row["chroma_id"]
        self._db.execute(
            "DELETE FROM episodic_log WHERE id = ? AND user_id = ?",
            (log_id, self._user_id),
        )
        self._db.commit()

        if chroma_id:
            try:
                self._chroma.delete_from_collection("episodic_memory", [chroma_id])
            except Exception:
                logger.warning("Could not delete from ChromaDB")
        else:
            logger.warning("Episodic memory %d has no chroma_id, skipping ChromaDB deletion", log_id)

        return True

    # ── Maintenance (used by Settings) ─────────────────────────────────

    def _delete_user_chroma_data(self, user_id: str) -> None:
        for collection_name in _USER_COLLECTIONS:
            try:
                docs = self._chroma.get_all(collection_name)
                ids = [
                    doc.get("id")
                    for doc in docs
                    if doc.get("id") and self._owner(doc.get("metadata")) == user_id
                ]
                if ids:
                    self._chroma.delete_from_collection(collection_name, ids)
            except Exception:
                logger.exception(
                    "Failed to clear ChromaDB collection %s for user %s",
                    collection_name,
                    user_id,
                )

    def _wipe_user_data(self, user_id: str) -> None:
        for table in ("notes", "reminders", "interaction_log", "episodic_log"):
            self._db.execute(f"DELETE FROM {table} WHERE user_id = ?", (user_id,))
        self._db.commit()
        self._delete_user_chroma_data(user_id)

    def clear_all_memories(self) -> None:
        """Borra las memorias del perfil activo, no las de otros perfiles."""
        uid = self._user_id
        with self._short_term_lock:
            self.short_term_messages.clear()
        self._wipe_user_data(uid)
        logger.info("All memories cleared for user %s", uid)

    def delete_user_data(self, user_id: str) -> None:
        """Elimina todas las memorias y preferencias de un perfil concreto."""
        self._wipe_user_data(user_id)
        self._db.execute("DELETE FROM user_preferences WHERE user_id = ?", (user_id,))
        self._db.execute("DELETE FROM user_state WHERE user_id = ?", (user_id,))
        self._db.commit()

    def reindex_notes(self) -> int:
        """Rebuild the notes embedding collection from the SQLite rows.

        Returns the number of notes indexed. Used after a ChromaDB
        corruption or an embedding-model change.
        """
        try:
            indexed = self._chroma.get_all("notes_index")
            stale_ids = [
                doc.get("id")
                for doc in indexed
                if doc.get("id") and self._owner(doc.get("metadata")) == self._user_id
            ]
            if stale_ids:
                self._chroma.delete_from_collection("notes_index", stale_ids)
        except Exception:
            logger.exception("Failed to clear user's notes index")
        notes = self.list_notes()
        for note in notes:
            self._index_note(
                note["id"], note["title"], note["content"] or "", self._user_id
            )
        logger.info("Reindexed %d notes", len(notes))
        return len(notes)
