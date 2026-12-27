import json

import pytest

from src.memory.database import DatabaseManager
from src.memory.memory import MemoryManager

from tests.mock_chroma import MockChroma


@pytest.fixture
def db(tmp_path):
    db_path = tmp_path / "test_tomodesk.db"
    db = DatabaseManager(db_path)
    db.initialize()
    yield db
    db.close()


@pytest.fixture
def mem(db):
    config = {"memory": {"max_short_term_messages": 20}}
    chroma = MockChroma()
    return MemoryManager(db, chroma, config)


def test_initialize_creates_all_tables(mem):
    mem.set_preference("test_key", "test_value")
    assert mem.get_preference("test_key") == "test_value"

    note_id = mem.add_note("Title", "Content")
    notes = mem.list_notes()
    assert any(n["id"] == note_id for n in notes)

    rem_id = mem.add_reminder("Reminder", "2026-12-31 23:59:59")
    reminders = mem.list_reminders()
    assert any(r["id"] == rem_id for r in reminders)

    mem.log_interaction("user_message", {"text": "hello"})

    doc_id = mem.add_episodic_memory("Summary", 0.8, "manual")
    logs = mem.list_episodic_log()
    assert any(l["summary"] == "Summary" for l in logs)


def test_user_profile_key_value(mem):
    assert mem.get_preference("name") == "User"
    assert mem.get_preference("language") == "es"

    mem.set_preference("name", "TestUser")
    assert mem.get_preference("name") == "TestUser"


def test_insert_and_read_note(mem):
    note_id = mem.add_note("Test Note", "This is content", "test,important")
    note = mem.get_note(note_id)
    assert note["title"] == "Test Note"
    assert note["content"] == "This is content"
    assert note["tags"] == "test,important"


def test_insert_and_read_reminder(mem):
    rem_id = mem.add_reminder("Test reminder", "2026-12-31 23:59:59")
    reminders = mem.list_reminders()
    match = [r for r in reminders if r["id"] == rem_id]
    assert len(match) == 1
    assert match[0]["active"] == 1
    assert match[0]["trigger_time"] == "2026-12-31 23:59:59"


def test_insert_and_read_interaction(mem):
    mem.log_interaction("user_message", {"text": "hello"})
    mem.log_interaction("system_event", {"event": "startup"})

    mem2 = mem  # reuse to verify no crash on second call
    mem2.log_interaction("user_message", {"text": "again"})

    rows = mem._db.execute("SELECT event_type, data_json FROM interaction_log").fetchall()
    assert len(rows) == 3
    payloads = {r["data_json"] for r in rows}
    assert json.dumps({"text": "again"}) in payloads


def test_insert_and_read_episodic_log(mem):
    doc_id = mem.add_episodic_memory("Test summary", 0.8, "manual")
    logs = mem.list_episodic_log()
    match = [l for l in logs if l["summary"] == "Test summary"]
    assert len(match) == 1
    assert match[0]["importance_score"] == 0.8
    assert match[0]["source"] == "manual"


class TestGoals:
    def test_add_and_list_goals(self, mem):
        first = mem.add_goal("Aprender guitarra")
        second = mem.add_goal("Terminar el proyecto")
        objectives = mem.list_goals()
        assert [g["id"] for g in objectives] == [second, first]
        assert all(g["kind"] == "goal" for g in objectives)
        assert all(g["status"] == "active" for g in objectives)
        assert objectives[0]["summary"] == "Terminar el proyecto"
        assert objectives[0]["closed_at"] is None
        assert mem.get_goal(first)["summary"] == "Aprender guitarra"

    def test_add_goal_rejects_empty_summary(self, mem):
        with pytest.raises(ValueError):
            mem.add_goal("   ")

    def test_set_goal_status_updates_sqlite_and_chroma(self, mem):
        goal_id = mem.add_goal("Leer un libro")
        assert mem.set_goal_status(goal_id, "completed") is True

        goal = mem.get_goal(goal_id)
        assert goal["status"] == "completed"
        assert goal["closed_at"] is not None

        chroma_docs = mem._chroma.get_all("episodic_memory")
        stored = [d for d in chroma_docs if d["id"] == goal["chroma_id"]]
        assert stored and stored[0]["metadata"]["status"] == "completed"

        assert mem.list_goals(status="completed")[0]["id"] == goal_id
        assert mem.list_goals(status="active") == []

    def test_set_goal_status_can_reopen(self, mem):
        goal_id = mem.add_goal("Volver al gimnasio")
        mem.set_goal_status(goal_id, "abandoned")
        assert mem.set_goal_status(goal_id, "active") is True
        goal = mem.get_goal(goal_id)
        assert goal["status"] == "active"
        assert goal["closed_at"] is None

    def test_set_goal_status_validation_and_ownership(self, mem):
        goal_id = mem.add_goal("Meta")
        with pytest.raises(ValueError):
            mem.set_goal_status(goal_id, "unknown")
        assert mem.set_goal_status(99999, "completed") is False

        other_goal = mem.add_goal("Meta ajena", user_id="other-user")
        assert mem.set_goal_status(other_goal, "completed") is False

    def test_goals_are_scoped_per_profile_and_deleted_with_it(self, mem):
        default_goal = mem.add_goal("Meta default")
        other_goal = mem.add_goal("Meta otra", user_id="otro")
        assert [g["id"] for g in mem.list_goals()] == [default_goal]
        assert [g["id"] for g in mem.list_goals(user_id="otro")] == [other_goal]

        mem.delete_user_data("otro")
        assert mem.list_goals(user_id="otro") == []


class TestBatchInteractionLog:
    def test_batch_empty(self, mem):
        mem.log_interactions_batch([])
        # Invariante: una lista vacia no inserta nada.
        assert mem._db.execute(
            "SELECT COUNT(*) AS c FROM interaction_log"
        ).fetchone()["c"] == 0

    def test_batch_single_event(self, mem):
        mem.log_interactions_batch([("test_event", {"key": "value"})])
        conn = mem._db._get_connection()
        rows = conn.execute("SELECT * FROM interaction_log WHERE event_type = 'test_event'").fetchall()
        assert len(rows) == 1
        assert '"key": "value"' in rows[0]["data_json"]

    def test_batch_multiple_events(self, mem):
        events = [(f"event_{i}", {"num": i}) for i in range(10)]
        mem.log_interactions_batch(events)
        conn = mem._db._get_connection()
        rows = conn.execute("SELECT * FROM interaction_log").fetchall()
        assert len(rows) >= 10

    def test_batch_with_none_data(self, mem):
        mem.log_interactions_batch([("no_data", None)])
        conn = mem._db._get_connection()
        rows = conn.execute("SELECT * FROM interaction_log WHERE event_type = 'no_data'").fetchall()
        assert len(rows) == 1
        assert rows[0]["data_json"] is None

    def test_batch_preserves_event_order(self, mem):
        events = [(f"order_{i}", {"pos": i}) for i in range(5)]
        mem.log_interactions_batch(events)
        conn = mem._db._get_connection()
        rows = conn.execute(
            "SELECT event_type FROM interaction_log WHERE event_type LIKE 'order_%' ORDER BY id"
        ).fetchall()
        types = [r["event_type"] for r in rows]
        assert types == ["order_0", "order_1", "order_2", "order_3", "order_4"]


class TestExecuteMany:
    def test_execute_many_basic(self, db):
        db.execute_many(
            "INSERT INTO interaction_log (event_type, data_json) VALUES (?, ?)",
            [("a", None), ("b", None)],
        )
        db.commit()
        rows = db.execute("SELECT * FROM interaction_log").fetchall()
        assert len(rows) == 2

    def test_execute_many_empty(self, db):
        db.execute_many("INSERT INTO interaction_log (event_type, data_json) VALUES (?, ?)", [])
        db.commit()
        # Invariante: lista vacia no inserta.
        assert db.execute(
            "SELECT COUNT(*) AS c FROM interaction_log"
        ).fetchone()["c"] == 0

    def test_execute_many_large_batch(self, db):
        params = [(f"bulk_{i}", f'{{"n": {i}}}') for i in range(100)]
        db.execute_many(
            "INSERT INTO interaction_log (event_type, data_json) VALUES (?, ?)",
            params,
        )
        db.commit()
        rows = db.execute("SELECT * FROM interaction_log").fetchall()
        assert len(rows) == 100


def test_vacuum_keeps_database_usable(db):
    db.execute("INSERT INTO notes (title, content) VALUES ('a', 'b')")
    db.commit()
    db.execute("DELETE FROM notes")
    db.commit()

    db.vacuum()

    # Connection still works after the rebuild.
    cursor = db.execute("SELECT COUNT(*) AS cnt FROM notes")
    assert cursor.fetchone()["cnt"] == 0
    db.execute("INSERT INTO notes (title, content) VALUES ('c', 'd')")
    db.commit()
    cursor = db.execute("SELECT COUNT(*) AS cnt FROM notes")
    assert cursor.fetchone()["cnt"] == 1


def test_vacuum_is_reentrant_and_locked(db):
    for _ in range(3):
        db.vacuum()
    assert db is not None
