"""Pruebas de perfiles locales, aislamiento de datos y migración."""

import sqlite3

import pytest

from src.core.profiles import DEFAULT_PROFILE_ID, ProfileManager
from src.core.state import StateManager
from src.memory.database import DatabaseManager
from src.memory.memory import MemoryManager

from tests.mock_chroma import MockChroma


@pytest.fixture
def db(tmp_path):
    db = DatabaseManager(tmp_path / "profiles.db")
    db.initialize()
    yield db
    db.close()


@pytest.fixture
def chroma():
    return MockChroma()


@pytest.fixture
def config():
    return {
        "memory": {"max_short_term_messages": 20},
        "personality": {
            "initial_happiness": 0.5,
            "initial_energy": 0.8,
            "initial_curiosity": 0.6,
            "initial_closeness": 0.1,
            "initial_connection": 0.5,
        },
    }


@pytest.fixture
def env(db, chroma, config):
    memory = MemoryManager(db, chroma, config)
    state = StateManager(config)
    profiles = ProfileManager(db, memory, state)
    return profiles, memory, state, db, chroma


class TestMigration:
    def test_legacy_rows_become_default_profile(self, tmp_path):
        path = tmp_path / "legacy.db"
        conn = sqlite3.connect(path)
        conn.executescript(
            """
            CREATE TABLE user_profile (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                key TEXT UNIQUE NOT NULL,
                value TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE notes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                title TEXT NOT NULL,
                content TEXT,
                tags TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE reminders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message TEXT NOT NULL,
                trigger_time TIMESTAMP NOT NULL,
                recurring TEXT DEFAULT NULL,
                active INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE interaction_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                event_type TEXT NOT NULL,
                data_json TEXT
            );
            CREATE TABLE episodic_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                summary TEXT NOT NULL,
                importance_score REAL DEFAULT 0.5,
                source TEXT DEFAULT 'manual',
                chroma_id TEXT
            );
            INSERT INTO user_profile (key, value) VALUES ('closeness', '0.42');
            INSERT INTO notes (title, content) VALUES ('Old note', 'Legacy content');
            INSERT INTO reminders (message, trigger_time) VALUES ('Old reminder', '2030-01-01 00:00:00');
            INSERT INTO interaction_log (event_type, data_json) VALUES ('old_event', '{}');
            INSERT INTO episodic_log (summary, importance_score) VALUES ('Old summary', 0.7);
            """
        )
        conn.commit()
        conn.close()

        db = DatabaseManager(path)
        db.initialize()
        # Idempotente: una segunda inicialización no debe fallar.
        db.initialize()

        assert db.execute(
            "SELECT user_id FROM notes WHERE title = 'Old note'"
        ).fetchone()["user_id"] == DEFAULT_PROFILE_ID
        assert db.execute(
            "SELECT user_id FROM reminders WHERE message = 'Old reminder'"
        ).fetchone()["user_id"] == DEFAULT_PROFILE_ID
        assert db.execute(
            "SELECT user_id FROM interaction_log WHERE event_type = 'old_event'"
        ).fetchone()["user_id"] == DEFAULT_PROFILE_ID
        episode = db.execute(
            "SELECT user_id, kind FROM episodic_log WHERE summary = 'Old summary'"
        ).fetchone()
        assert episode["user_id"] == DEFAULT_PROFILE_ID
        assert episode["kind"] == "event"

        profiles = ProfileManager(db)
        assert profiles.get_active_user_id() == DEFAULT_PROFILE_ID
        profile = profiles.get_profile(DEFAULT_PROFILE_ID)
        assert profile is not None
        assert profile["display_name"] == "User"

        # La cercanía antigua sigue disponible como fuente de migración.
        memory = MemoryManager(db, MockChroma(), {"memory": {}})
        assert memory.get_preference("closeness") == "0.42"


class TestProfileCrud:
    def test_default_profile_exists(self, env):
        profiles, *_ = env
        assert profiles.get_active_user_id() == DEFAULT_PROFILE_ID
        listed = profiles.list_profiles()
        assert [p["id"] for p in listed] == [DEFAULT_PROFILE_ID]
        assert listed[0]["relationship"]["stage"] in {
            "new", "warming", "close", "trusted"
        }

    def test_create_update_and_validation(self, env):
        profiles, *_ = env
        created = profiles.create_profile(
            "  Ana  ", preferred_name="Anita", language="EN", response_style="detailed"
        )
        assert created["display_name"] == "Ana"
        assert created["preferred_name"] == "Anita"
        assert created["language"] == "en"
        assert created["response_style"] == "detailed"
        assert created["id"] != DEFAULT_PROFILE_ID

        updated = profiles.update_profile(
            created["id"], display_name="Ana María", language="fr", response_style="raro"
        )
        assert updated["display_name"] == "Ana María"
        assert updated["language"] == "es"
        assert updated["response_style"] == "balanced"

        with pytest.raises(ValueError):
            profiles.create_profile("   ")
        assert profiles.update_profile("missing", display_name="X") is None

    def test_delete_default_active_and_inactive(self, env):
        profiles, *_ = env
        assert profiles.delete_profile(DEFAULT_PROFILE_ID) is False

        other = profiles.create_profile("Otro")
        assert profiles.switch_profile(other["id"]) is True
        assert profiles.delete_profile(other["id"]) is False

        third = profiles.create_profile("Tercero")
        assert profiles.delete_profile(third["id"]) is True
        assert profiles.get_profile(third["id"]) is None
        # Un perfil inexistente no rompe.
        assert profiles.delete_profile("no-existe") is False


class TestProfilePreferences:
    def test_defaults_are_empty(self, env):
        profiles, *_ = env
        empty = {"about": "", "interests": "", "communication": ""}
        assert profiles.get_preferences(DEFAULT_PROFILE_ID) == empty
        profile = profiles.get_profile(DEFAULT_PROFILE_ID)
        assert profile is not None
        assert profile["preferences"] == empty
        assert profiles.list_profiles()[0]["preferences"] == empty

    def test_update_get_and_lists(self, env):
        profiles, *_ = env
        updated = profiles.update_preferences(
            DEFAULT_PROFILE_ID,
            about="  Le gusta la astronomía  ",
            interests="Python",
            communication="Usa un tono cercano",
        )
        expected = {
            "about": "Le gusta la astronomía",
            "interests": "Python",
            "communication": "Usa un tono cercano",
        }
        assert updated == expected
        assert profiles.get_preferences(DEFAULT_PROFILE_ID) == expected
        assert profiles.get_profile(DEFAULT_PROFILE_ID)["preferences"] == expected
        assert profiles.list_profiles()[0]["preferences"] == expected
        assert profiles.get_preferences("otro") == {
            "about": "",
            "interests": "",
            "communication": "",
        }

    def test_unknown_key_and_missing_profile(self, env):
        profiles, *_ = env
        with pytest.raises(ValueError):
            profiles.update_preferences(DEFAULT_PROFILE_ID, nickname="x")
        assert profiles.update_preferences("no-existe", about="x") is None

    def test_truncates_and_clears_rows(self, env):
        profiles, memory, state, db, chroma = env
        updated = profiles.update_preferences(
            DEFAULT_PROFILE_ID,
            about="  " + ("a" * 600),
            interests="  " + ("b" * 400),
            communication="  " + ("c" * 400),
        )
        assert updated["about"] == "a" * 500
        assert updated["interests"] == "b" * 300
        assert updated["communication"] == "c" * 300

        cleared = profiles.update_preferences(
            DEFAULT_PROFILE_ID, about="   ", interests="", communication=""
        )
        assert cleared == {"about": "", "interests": "", "communication": ""}
        assert db.execute(
            "SELECT COUNT(*) AS c FROM user_preferences WHERE user_id = ? "
            "AND key IN ('about', 'interests', 'communication')",
            (DEFAULT_PROFILE_ID,),
        ).fetchone()["c"] == 0

    def test_preferences_are_isolated_and_ignore_active_profile(self, env):
        profiles, memory, *_ = env
        other = profiles.create_profile("Otra")
        profiles.update_preferences(DEFAULT_PROFILE_ID, about="Default")
        # El perfil inactivo se edita por id explícito.
        profiles.update_preferences(other["id"], about="Otra", interests="Música")
        assert profiles.get_preferences(other["id"]) == {
            "about": "Otra",
            "interests": "Música",
            "communication": "",
        }

        profiles.switch_profile(other["id"])
        assert profiles.get_preferences(other["id"])["about"] == "Otra"
        assert memory.get_user_preference("about") == "Otra"
        profiles.update_preferences(DEFAULT_PROFILE_ID, interests="Cine")
        assert profiles.get_preferences(DEFAULT_PROFILE_ID)["about"] == "Default"
        assert profiles.get_preferences(DEFAULT_PROFILE_ID)["interests"] == "Cine"

        profiles.switch_profile(DEFAULT_PROFILE_ID)
        assert profiles.get_preferences(DEFAULT_PROFILE_ID) == {
            "about": "Default",
            "interests": "Cine",
            "communication": "",
        }
        assert profiles.get_preferences(other["id"])["interests"] == "Música"


class TestProfileSwitchingAndIsolation:
    def test_switch_saves_restores_and_isolates_memory(self, env):
        profiles, memory, state, db, chroma = env
        memory.add_message("user", "hola default")
        memory.add_note("Nota default", "contenido")
        memory.add_long_term_memory("Al default le gusta el té", "preference", 0.8)
        memory.add_episodic_memory("Default terminó un proyecto", 0.9, "manual")
        memory.add_context_rule("Regla default", app="Code")
        memory.log_interaction("chat")

        state._state.update(
            happiness=0.2, energy=0.3, curiosity=0.4, closeness=0.7, connection=0.8
        )

        other = profiles.create_profile("Otra")
        assert profiles.switch_profile(other["id"]) is True
        assert memory.user_id == other["id"]
        assert memory.get_recent_messages() == []
        assert memory.list_notes() == []
        assert memory.list_reminders() == []
        assert memory.list_episodic_log() == []
        assert memory.get_context_rules() == []
        assert memory.query_memories("té") == []
        assert memory.query_episodic("proyecto") == []

        # El perfil nuevo empieza con los valores iniciales.
        fresh_state = state.get_state()
        assert fresh_state["closeness"] == pytest.approx(0.1)

        memory.add_message("user", "hola otra")
        memory.add_note("Nota otra", "contenido otra")
        memory.log_interaction("chat", {"n": 2})
        state._state.update(closeness=0.33)
        state.save_to_preferences(memory)

        # Volver al perfil original restaura su estado y sus datos.
        assert profiles.switch_profile(DEFAULT_PROFILE_ID) is True
        restored = state.get_state()
        assert restored["happiness"] == pytest.approx(0.2, abs=0.001)
        assert restored["energy"] == pytest.approx(0.3, abs=0.001)
        assert restored["curiosity"] == pytest.approx(0.4, abs=0.001)
        assert restored["closeness"] == pytest.approx(0.7, abs=0.001)
        assert restored["connection"] == pytest.approx(0.8, abs=0.001)
        # La memoria de corto plazo es solo en memoria y se limpia al cambiar.
        assert memory.get_recent_messages() == []
        assert [n["title"] for n in memory.list_notes()] == ["Nota default"]
        assert memory.query_memories("té")[0]["document"].endswith("té")
        assert memory.query_episodic("proyecto")[0]["document"].startswith("Default")
        assert len(memory.get_context_rules()) == 1

        stats = profiles.get_profile(DEFAULT_PROFILE_ID)["relationship"]
        assert stats["interaction_count"] >= 1
        assert stats["last_interaction_at"] is not None

        # El estado de la otra cuenta quedó guardado por separado.
        other_stats = profiles.get_profile(other["id"])["relationship"]
        assert other_stats["closeness"] == pytest.approx(0.33, abs=0.001)

    def test_switch_to_missing_profile_fails(self, env):
        profiles, memory, *_ = env
        before = profiles.get_active_user_id()
        assert profiles.switch_profile("missing") is False
        assert memory.user_id == before

    def test_delete_profile_wipes_only_its_data(self, env):
        profiles, memory, state, db, chroma = env
        default_note = memory.add_note("Default note", "keep me")
        memory.add_episodic_memory("Default recuerdo", 0.8, "manual")

        other = profiles.create_profile("Borrar")
        profiles.switch_profile(other["id"])
        memory.add_note("Other note", "delete me")
        memory.add_reminder("Other reminder", "2099-01-01 00:00:00")
        memory.add_episodic_memory("Other recuerdo", 0.8, "manual")
        memory.add_long_term_memory("Other long term", "fact", 0.7)
        memory.add_context_rule("Other rule", app="Code")
        memory.log_interaction("chat")
        memory.set_user_preference("tone", "brief")
        state._state["closeness"] = 0.9
        state.save_to_preferences(memory)

        profiles.switch_profile(DEFAULT_PROFILE_ID)
        assert profiles.delete_profile(other["id"]) is True

        assert memory.get_note(default_note) is not None
        assert memory.list_notes() == [memory.get_note(default_note)]
        assert [e["summary"] for e in memory.list_episodic_log()] == ["Default recuerdo"]

        assert db.execute(
            "SELECT COUNT(*) AS c FROM notes WHERE user_id = ?", (other["id"],)
        ).fetchone()["c"] == 0
        assert db.execute(
            "SELECT COUNT(*) AS c FROM reminders WHERE user_id = ?", (other["id"],)
        ).fetchone()["c"] == 0
        assert db.execute(
            "SELECT COUNT(*) AS c FROM interaction_log WHERE user_id = ?", (other["id"],)
        ).fetchone()["c"] == 0
        assert db.execute(
            "SELECT COUNT(*) AS c FROM episodic_log WHERE user_id = ?", (other["id"],)
        ).fetchone()["c"] == 0
        assert db.execute(
            "SELECT COUNT(*) AS c FROM user_preferences WHERE user_id = ?", (other["id"],)
        ).fetchone()["c"] == 0
        assert db.execute(
            "SELECT COUNT(*) AS c FROM user_state WHERE user_id = ?", (other["id"],)
        ).fetchone()["c"] == 0

        for collection in (
            "memories", "episodic_memory", "notes_index", "context_rules"
        ):
            docs = chroma.get_all(collection)
            assert all(
                doc["metadata"].get("user_id", DEFAULT_PROFILE_ID)
                != other["id"]
                for doc in docs
            )

    def test_clear_all_memories_only_clears_active_user(self, env):
        profiles, memory, *_ = env
        other = profiles.create_profile("Otro")
        memory.add_note("Default", "x")

        profiles.switch_profile(other["id"])
        memory.add_note("Other", "y")
        memory.add_episodic_memory("Recuerdo other", 0.8, "manual")
        memory.add_long_term_memory("Long other", "fact", 0.7)
        memory.clear_all_memories()

        assert memory.list_notes() == []
        assert memory.list_episodic_log() == []
        assert memory.query_memories("Long") == []

        profiles.switch_profile(DEFAULT_PROFILE_ID)
        assert [n["title"] for n in memory.list_notes()] == ["Default"]


class TestUserScopedPreferencesAndState:
    def test_preferences_are_per_user_and_global_stays_separate(self, env):
        profiles, memory, *_ = env
        other = profiles.create_profile("Otro")
        memory.set_user_preference("tone", "default-loud")
        memory.set_preference("theme", "dark")

        profiles.switch_profile(other["id"])
        assert memory.get_user_preference("tone") is None
        memory.set_user_preference("tone", "other-soft")
        assert memory.get_user_preference("tone") == "other-soft"
        assert memory.get_preference("theme") == "dark"

        profiles.switch_profile(DEFAULT_PROFILE_ID)
        assert memory.get_user_preference("tone") == "default-loud"

    def test_state_loads_all_five_fields_and_clamps(self, db, config):
        memory = MemoryManager(db, MockChroma(), config)
        memory.save_user_state(
            {
                "happiness": 0.11,
                "energy": 0.22,
                "curiosity": 0.33,
                "closeness": 0.44,
                "connection": 0.55,
            }
        )
        state = StateManager(config)
        state.load_from_preferences(memory)
        loaded = state.get_state()
        assert loaded == pytest.approx(
            {
                "happiness": 0.11,
                "energy": 0.22,
                "curiosity": 0.33,
                "closeness": 0.44,
                "connection": 0.55,
            }
        )

        db.execute(
            "UPDATE user_state SET happiness = 5.0, energy = -2.0 WHERE user_id = 'default'"
        )
        db.commit()
        clamped = memory.load_user_state()
        assert clamped["happiness"] == 1.0
        assert clamped["energy"] == 0.0

    def test_legacy_closeness_migrates_only_when_no_state(self, db, config):
        memory = MemoryManager(db, MockChroma(), config)
        memory.set_preference("closeness", "0.37")
        state = StateManager(config)
        state.load_from_preferences(memory)
        assert state.get_state()["closeness"] == pytest.approx(0.37)
        assert state.get_state()["happiness"] == pytest.approx(0.5)
