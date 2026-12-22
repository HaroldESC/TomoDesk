import os

import pytest

pytestmark = [
    pytest.mark.skipif(
        os.environ.get("DISPLAY", "") == "" and os.name != "nt",
        reason="GUI tests require a display server"
    ),
    pytest.mark.usefixtures("qapp"),
]

from PySide6.QtGui import QImage, QPixmap

from src.core.intents import VisualIntent
from src.core.visual_state_resolver import VisualStateResolver
from src.gui.sprites.sprite_manager import SpriteManager


def _config(size=150):
    return {
        "personality": {"name": "Tomo"},
        "ui": {"character_size": size}
    }


def test_sprite_manager_creation(qapp, tmp_path):
    sm = SpriteManager(_config(), str(tmp_path))
    assert sm.character_size == 150
    assert sm.animation_controller is not None
    pixmap = sm.get_current_pixmap()
    assert not pixmap.isNull()


def test_initial_state_on_error(qapp, tmp_path):
    sm = SpriteManager(_config(100), str(tmp_path))
    assert sm.current_state == "error"


def test_set_state_on_error(qapp, tmp_path):
    sm = SpriteManager(_config(100), str(tmp_path))
    sm.set_state(VisualIntent.TALKING)
    assert sm.current_state == "error"
    assert sm.current_frame == 0


def test_get_current_pixmap(qapp, tmp_path):
    sm = SpriteManager(_config(100), str(tmp_path))
    pixmap = sm.get_current_pixmap()
    assert isinstance(pixmap, QPixmap)
    assert not pixmap.isNull()
    assert pixmap.width() == 100
    assert pixmap.height() == 100


def test_stop_start_animation(qapp, tmp_path):
    sm = SpriteManager(_config(100), str(tmp_path))
    assert not sm.is_animating()
    sm.start_animation()
    assert sm.is_animating()
    sm.stop_animation()
    assert not sm.is_animating()
    sm.start_animation()
    assert sm.is_animating()


def _write_context_pack(packs_dir, pack_id, events):
    import json
    pack_dir = packs_dir / pack_id
    pack_dir.mkdir(parents=True, exist_ok=True)
    with open(pack_dir / "manifest.json", "w", encoding="utf-8") as f:
        json.dump({
            "id": pack_id,
            "name": pack_id,
            "version": "1.0.0",
            "format": "context-pack-v1",
            "events": events,
        }, f)


def _resolver(packs_dir, *active):
    from src.context.context_pack import ContextPackManager
    from src.core.visual_state_resolver import VisualStateResolver
    cfg = {"context": {"active_packs": list(active)}}
    return VisualStateResolver(ContextPackManager(cfg, str(packs_dir)))


def test_set_state_routes_agent_intent_through_resolver(qapp, tmp_path):
    sm = SpriteManager(_config(100), "data/sprites", resolver=_resolver(tmp_path))
    sm.set_state(VisualIntent.TALKING)
    sm._sync_from_resolver()
    assert sm.current_state == "TALKING"

    sm.set_state(VisualIntent.IDLE)
    sm._sync_from_resolver()
    assert sm.current_state == "IDLE"


def test_push_event_sets_context_base_intent(qapp, tmp_path):
    packs_dir = tmp_path / "context"
    _write_context_pack(packs_dir, "vscode", {
        "app.foreground": {
            "match": {"app": ["code"]},
            "intent": "WORKING_CODE",
            "priority": 2,
        }
    })
    resolver = _resolver(packs_dir, "vscode")
    sm = SpriteManager(_config(100), "data/sprites", resolver=resolver)

    sm.push_event("app.foreground", {"app": "Visual Studio Code"})
    sm._sync_from_resolver()
    assert sm.resolver.resolve() == VisualIntent.WORKING_CODE
    assert sm.animation_controller.current_clip_name == "idle"

    sm.set_state(VisualIntent.TALKING)
    sm._sync_from_resolver()
    assert sm.current_state == "TALKING"

    sm.set_state(VisualIntent.IDLE)
    sm._sync_from_resolver()
    assert sm.current_state == "WORKING_CODE"


def test_push_event_clears_context_base(qapp, tmp_path):
    packs_dir = tmp_path / "context"
    _write_context_pack(packs_dir, "vscode", {
        "app.foreground": {
            "match": {"app": ["code"]},
            "intent": "WORKING_CODE",
            "priority": 2,
        }
    })
    resolver = _resolver(packs_dir, "vscode")
    sm = SpriteManager(_config(100), "data/sprites", resolver=resolver)

    sm.push_event("app.foreground", {"app": "Visual Studio Code"})
    sm._sync_from_resolver()
    assert sm.resolver.resolve() == VisualIntent.WORKING_CODE

    sm.push_event("app.foreground", {"app": "Discord"})
    sm._sync_from_resolver()
    assert sm.resolver.resolve() == VisualIntent.IDLE


# ── Eventos de sistema (window-sitting) ──────────────────────────────────────

def _write_png(path, size=64):
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(0xFFFFFFFF)
    img.save(str(path))


def _default_sitting_clips():
    return {
        "idle": {"mode": "loop", "frames": [{"file": "idle.png", "duration_ms": 4000}]},
        "move": {"mode": "loop", "frames": [{"file": "move.png", "duration_ms": 100}]},
        "landed": {
            "mode": "once",
            "frames": [{"file": "landed.png", "duration_ms": 100}],
            "return_to": "IDLE",
        },
        "fallback": {
            "mode": "once",
            "frames": [{"file": "fallback.png", "duration_ms": 100}],
        },
        "talking": {"mode": "loop", "frames": [{"file": "talking.png", "duration_ms": 100}]},
    }


def _write_sprite_pack(root, name="sitting", clips=None, intent_map=None):
    import json
    clips = clips or _default_sitting_clips()
    intent_map = intent_map or {
        "IDLE": "idle",
        "SITTING_MOVE": "move",
        "SITTING_LANDED": "landed",
        "SITTING_FALLBACK": "fallback",
        "TALKING": "talking",
    }
    pack_dir = root / name
    pack_dir.mkdir(parents=True, exist_ok=True)
    for clip in clips.values():
        for frame in clip["frames"]:
            _write_png(pack_dir / frame["file"])
    with open(pack_dir / "manifest.json", "w", encoding="utf-8") as f:
        json.dump({
            "id": name,
            "name": name,
            "version": "1.0.0",
            "format": "sprite-pack-v1",
            "assets": {
                "image_format": "png",
                "frame_width": 64,
                "frame_height": 64,
            },
            "intent_map": intent_map,
            "fallbacks": {},
            "clips": clips,
        }, f)
    return pack_dir


def _sitting_manager(tmp_path, resolver=None, name="sitting", clips=None,
                     intent_map=None):
    _write_sprite_pack(tmp_path, name=name, clips=clips, intent_map=intent_map)
    cfg = _config(64)
    cfg["ui"]["sprite"] = {"active": name}
    return SpriteManager(cfg, str(tmp_path), resolver=resolver)


def test_start_system_intent_without_clip_does_not_activate_resolver(qapp, tmp_path):
    clips = {
        "idle": {"mode": "loop", "frames": [{"file": "idle.png", "duration_ms": 4000}]},
        "talking": {"mode": "loop", "frames": [{"file": "talking.png", "duration_ms": 100}]},
    }
    resolver = VisualStateResolver()
    sm = _sitting_manager(
        tmp_path, resolver=resolver, name="plain", clips=clips,
        intent_map={"IDLE": "idle", "TALKING": "talking"},
    )
    assert sm.start_system_intent(VisualIntent.SITTING_MOVE) is False
    assert resolver.system_intent is None
    assert sm.trigger_system_intent(VisualIntent.SITTING_LANDED) is False
    assert resolver.system_intent is None
    sm._sync_from_resolver()
    assert sm.current_state == "IDLE"


def test_start_system_intent_loop_persists(qapp, tmp_path):
    resolver = VisualStateResolver()
    sm = _sitting_manager(tmp_path, resolver=resolver)
    assert sm.start_system_intent(VisualIntent.SITTING_MOVE) is True
    assert resolver.system_intent is VisualIntent.SITTING_MOVE
    assert resolver.system_is_once is False

    sm._sync_from_resolver()
    assert sm.current_state == "SITTING_MOVE"
    assert sm.animation_controller.current_clip_name == "move"

    sm.animation_controller.update(150)
    sm._sync_from_resolver()
    assert resolver.system_intent is VisualIntent.SITTING_MOVE
    assert sm.current_state == "SITTING_MOVE"

    sm.clear_system_intent(VisualIntent.SITTING_LANDED)
    assert resolver.system_intent is VisualIntent.SITTING_MOVE

    sm.clear_system_intent(VisualIntent.SITTING_MOVE)
    assert resolver.system_intent is None
    sm._sync_from_resolver()
    assert sm.current_state == "IDLE"


@pytest.mark.parametrize(
    "intent, clip_name",
    [
        (VisualIntent.SITTING_LANDED, "landed"),
        (VisualIntent.SITTING_FALLBACK, "fallback"),
    ],
)
def test_system_one_shot_auto_clears_on_completion(
        qapp, tmp_path, intent, clip_name):
    resolver = VisualStateResolver()
    sm = _sitting_manager(tmp_path, resolver=resolver)
    assert sm.trigger_system_intent(intent) is True
    assert resolver.system_intent is intent
    assert resolver.system_is_once is True

    sm._sync_from_resolver()
    assert sm.current_state == intent.value
    assert sm.animation_controller.current_clip_name == clip_name

    sm.animation_controller.update(150)
    assert sm.animation_controller.once_completions == 1

    sm._sync_from_resolver()
    assert resolver.system_intent is None
    assert resolver.system_is_once is False
    assert sm.current_state == "IDLE"


def test_system_loop_hidden_by_agent_stays_active(qapp, tmp_path):
    resolver = VisualStateResolver()
    sm = _sitting_manager(tmp_path, resolver=resolver)
    assert sm.start_system_intent(VisualIntent.SITTING_MOVE) is True
    sm.set_state(VisualIntent.TALKING)
    sm._sync_from_resolver()
    assert sm.current_state == "TALKING"
    assert resolver.system_intent is VisualIntent.SITTING_MOVE

    sm.set_state(VisualIntent.IDLE)
    sm._sync_from_resolver()
    assert sm.current_state == "SITTING_MOVE"


def test_system_one_shot_discarded_when_agent_takes_over(qapp, tmp_path):
    resolver = VisualStateResolver()
    sm = _sitting_manager(tmp_path, resolver=resolver)
    assert sm.trigger_system_intent(VisualIntent.SITTING_LANDED) is True
    sm.set_state(VisualIntent.TALKING)
    sm._sync_from_resolver()
    assert resolver.system_intent is None
    assert sm.current_state == "TALKING"


def test_unaccepted_system_one_shot_is_cleared_and_not_queued(qapp, tmp_path):
    clips = _default_sitting_clips()
    clips["sleeping"] = {
        "mode": "hold",
        "interruptible": False,
        "frames": [{"file": "sleeping.png", "duration_ms": 100}],
    }
    intent_map = {
        "IDLE": "idle",
        "SLEEPING": "sleeping",
        "SITTING_LANDED": "landed",
    }
    resolver = VisualStateResolver()
    sm = _sitting_manager(
        tmp_path, resolver=resolver, name="sleepy",
        clips=clips, intent_map=intent_map,
    )
    sm.animation_controller.force_intent(VisualIntent.SLEEPING)
    assert sm.trigger_system_intent(VisualIntent.SITTING_LANDED) is True
    sm._sync_from_resolver()
    assert resolver.system_intent is None
    assert sm.animation_controller._queued_intent is None
    assert sm.current_state == "SLEEPING"

    sm.animation_controller.update(200)
    sm._sync_from_resolver()
    assert sm.current_state == "SLEEPING"


def test_system_intents_without_resolver(qapp, tmp_path):
    sm = _sitting_manager(tmp_path, resolver=None)
    assert sm.start_system_intent(VisualIntent.SITTING_MOVE) is True
    assert sm.current_state == "SITTING_MOVE"

    sm.clear_system_intent()
    assert sm.current_state == "SITTING_MOVE"

    assert sm.trigger_system_intent(VisualIntent.SITTING_LANDED) is True
    assert sm.current_state == "SITTING_LANDED"
    assert sm.trigger_system_intent("DANCING") is False


def test_system_event_does_not_block_context_intent(qapp, tmp_path):
    packs_dir = tmp_path / "context"
    _write_context_pack(packs_dir, "vscode", {
        "app.foreground": {
            "match": {"app": ["code"]},
            "intent": "WORKING_CODE",
            "priority": 2,
        }
    })
    resolver = _resolver(packs_dir, "vscode")
    sm = _sitting_manager(tmp_path, resolver=resolver, name="ctx")
    sm.push_event("app.foreground", {"app": "Visual Studio Code"})
    sm._sync_from_resolver()
    assert resolver.resolve() == VisualIntent.WORKING_CODE

    assert sm.start_system_intent(VisualIntent.SITTING_MOVE) is True
    sm._sync_from_resolver()
    assert sm.current_state == "SITTING_MOVE"
    assert resolver.base_intent == VisualIntent.WORKING_CODE

    sm.clear_system_intent()
    sm._sync_from_resolver()
    assert resolver.resolve() == VisualIntent.WORKING_CODE