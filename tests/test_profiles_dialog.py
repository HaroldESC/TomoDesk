"""Pruebas del diálogo de perfiles locales."""

import pytest
from PySide6.QtCore import Qt

from src.core.profiles import DEFAULT_PROFILE_ID, ProfileManager
from src.core.state import StateManager
from src.memory.database import DatabaseManager
from src.memory.memory import MemoryManager

from tests.mock_chroma import MockChroma


@pytest.fixture
def ensure_qapp(qapp):
    return qapp


@pytest.fixture
def profile_env(tmp_path):
    db = DatabaseManager(tmp_path / "profiles_gui.db")
    db.initialize()
    memory = MemoryManager(db, MockChroma(), {"memory": {}})
    state = StateManager({"personality": {}})
    manager = ProfileManager(db, memory, state)
    yield manager, memory, state, db
    db.close()


@pytest.fixture
def make_dialog(qtbot, mock_i18n, monkeypatch):
    from src.gui.windows import profiles_dialog as module

    monkeypatch.setattr(module, "force_taskbar_entry", lambda widget: False)

    def _make(manager):
        dialog = module.ProfilesDialog(manager, i18n=mock_i18n)
        qtbot.addWidget(dialog)
        return dialog

    return _make


def _item_for(dialog, user_id):
    for row in range(dialog.profile_list.count()):
        item = dialog.profile_list.item(row)
        if item.data(Qt.ItemDataRole.UserRole) == user_id:
            return item
    return None


def test_lists_default_profile_as_active(profile_env, make_dialog):
    manager, *_ = profile_env
    dialog = make_dialog(manager)
    assert dialog.profile_list.count() == 1
    item = _item_for(dialog, DEFAULT_PROFILE_ID)
    assert item is not None
    assert "dialogs.profiles.active" in item.text()
    assert dialog.use_btn.isEnabled() is False
    assert dialog.delete_btn.isEnabled() is False
    assert dialog.name_edit.text() == "User"


def test_create_and_edit_profile(profile_env, make_dialog):
    manager, *_ = profile_env
    dialog = make_dialog(manager)

    dialog._start_create()
    dialog.name_edit.setText("Ana")
    dialog.preferred_edit.setText("Anita")
    dialog.language_combo.setCurrentIndex(dialog.language_combo.findData("en"))
    dialog.style_combo.setCurrentIndex(dialog.style_combo.findData("concise"))
    dialog._save()

    profiles = manager.list_profiles()
    assert {p["display_name"] for p in profiles} == {"User", "Ana"}
    ana = next(p for p in profiles if p["display_name"] == "Ana")
    assert ana["preferred_name"] == "Anita"
    assert ana["language"] == "en"
    assert ana["response_style"] == "concise"
    assert dialog.profile_list.count() == 2
    assert dialog.profile_list.currentItem().data(Qt.ItemDataRole.UserRole) == ana["id"]

    dialog.name_edit.setText("Ana María")
    dialog._save()
    assert manager.get_profile(ana["id"])["display_name"] == "Ana María"

    # Un nombre vacío no guarda ni rompe.
    dialog.name_edit.setText("  ")
    dialog._save()
    assert manager.get_profile(ana["id"])["display_name"] == "Ana María"


def test_dialog_loads_saves_and_clears_preferences(profile_env, make_dialog):
    manager, *_ = profile_env
    manager.update_preferences(
        DEFAULT_PROFILE_ID,
        about="Estudia física",
        interests="Ajedrez",
        communication="Habla con calma",
    )
    dialog = make_dialog(manager)
    assert dialog.about_edit.text() == "Estudia física"
    assert dialog.interests_edit.text() == "Ajedrez"
    assert dialog.communication_edit.text() == "Habla con calma"
    assert dialog.about_edit.maxLength() == 500
    assert dialog.interests_edit.maxLength() == 300
    assert dialog.communication_edit.maxLength() == 300

    dialog.about_edit.setText("Le gusta la lectura")
    dialog.interests_edit.setText("Cine")
    dialog.communication_edit.setText("")
    dialog._save()
    assert manager.get_preferences(DEFAULT_PROFILE_ID) == {
        "about": "Le gusta la lectura",
        "interests": "Cine",
        "communication": "",
    }

    dialog._start_create()
    assert dialog.about_edit.text() == ""
    assert dialog.interests_edit.text() == ""
    assert dialog.communication_edit.text() == ""


def test_create_profile_with_preferences(profile_env, make_dialog):
    manager, *_ = profile_env
    dialog = make_dialog(manager)
    dialog._start_create()
    dialog.name_edit.setText("Ana")
    dialog.about_edit.setText("Trabaja de noche")
    dialog.interests_edit.setText("Astronomía")
    dialog.communication_edit.setText("Directa y breve")
    dialog._save()

    ana = next(p for p in manager.list_profiles() if p["display_name"] == "Ana")
    assert ana["preferences"] == {
        "about": "Trabaja de noche",
        "interests": "Astronomía",
        "communication": "Directa y breve",
    }
    assert dialog.about_edit.text() == "Trabaja de noche"

    # Cambiar de perfil recarga sus preferencias.
    dialog.profile_list.setCurrentItem(_item_for(dialog, DEFAULT_PROFILE_ID))
    assert dialog.about_edit.text() == ""
    assert dialog.interests_edit.text() == ""
    assert dialog.communication_edit.text() == ""

    dialog.profile_list.setCurrentItem(_item_for(dialog, ana["id"]))
    assert dialog.about_edit.text() == "Trabaja de noche"
    assert dialog.interests_edit.text() == "Astronomía"
    assert dialog.communication_edit.text() == "Directa y breve"


def test_empty_name_is_ignored_on_create(profile_env, make_dialog):
    manager, *_ = profile_env
    dialog = make_dialog(manager)
    dialog._start_create()
    dialog.name_edit.setText("   ")
    dialog._save()
    assert len(manager.list_profiles()) == 1


def test_switch_and_delete_profile(profile_env, make_dialog, monkeypatch):
    manager, *_ = profile_env
    dialog = make_dialog(manager)

    dialog._start_create()
    dialog.name_edit.setText("Borrable")
    dialog._save()
    other = next(p for p in manager.list_profiles() if p["display_name"] == "Borrable")

    dialog.profile_list.setCurrentItem(_item_for(dialog, other["id"]))
    assert dialog.use_btn.isEnabled() is True
    assert dialog.delete_btn.isEnabled() is True

    dialog._use_profile()
    assert manager.get_active_user_id() == other["id"]
    assert dialog.switched is True
    assert dialog.use_btn.isEnabled() is False
    assert dialog.delete_btn.isEnabled() is False

    # El perfil activo no se puede borrar desde el diálogo.
    dialog._delete_profile()
    assert manager.get_profile(other["id"]) is not None

    # Se cambia de vuelta y se borra el perfil inactivo.
    dialog.profile_list.setCurrentItem(_item_for(dialog, DEFAULT_PROFILE_ID))
    dialog._use_profile()
    assert manager.get_active_user_id() == DEFAULT_PROFILE_ID

    dialog.profile_list.setCurrentItem(_item_for(dialog, other["id"]))
    monkeypatch.setattr(
        "src.gui.windows.profiles_dialog.confirm", lambda *a, **k: False
    )
    dialog._delete_profile()
    assert manager.get_profile(other["id"]) is not None

    monkeypatch.setattr(
        "src.gui.windows.profiles_dialog.confirm", lambda *a, **k: True
    )
    dialog._delete_profile()
    assert manager.get_profile(other["id"]) is None
    assert dialog.profile_list.count() == 1


def test_relationship_summary_shows_stats(profile_env, make_dialog, mock_i18n):
    manager, memory, state, *_ = profile_env
    memory.log_interaction("chat")
    state._state["closeness"] = 0.9
    state.save_to_preferences(memory)

    dialog = make_dialog(manager)
    text = dialog.relationship_label.text()
    assert "dialogs.profiles.relationship_summary" in text
    summary_call = next(
        call
        for call in mock_i18n.t.call_args_list
        if call.args and call.args[0] == "dialogs.profiles.relationship_summary"
    )
    meta = summary_call.kwargs
    assert meta["stage"] == "dialogs.profiles.stage_trusted"
    assert meta["closeness"] == 90
    assert meta["count"] >= 1
    assert "dialogs.profiles.relationship_top_stage" in text


def test_relationship_shows_progress_to_next_stage(profile_env, make_dialog):
    manager, memory, state, *_ = profile_env
    state._state["closeness"] = 0.35
    state.save_to_preferences(memory)

    dialog = make_dialog(manager)
    profile = manager.get_profile("default")
    rel = profile["relationship"]
    assert rel["stage"] == "warming"
    assert rel["next_stage"] == "close"
    assert rel["stage_progress"] == pytest.approx(0.5)
    text = dialog.relationship_label.text()
    assert "dialogs.profiles.relationship_progress" in text
    progress_call = next(
        call
        for call in dialog.i18n.t.call_args_list
        if call.args and call.args[0] == "dialogs.profiles.relationship_progress"
    )
    assert progress_call.kwargs["next_stage"] == "dialogs.profiles.stage_close"
    assert progress_call.kwargs["progress"] == 50
