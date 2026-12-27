import copy
import logging
import shutil
import tempfile
from pathlib import Path

from PySide6.QtCore import QThread, Qt, Signal
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QMessageBox, QProgressDialog, QPushButton, QScrollArea, QSizePolicy,
    QSlider, QSpinBox, QStackedWidget, QTextEdit, QVBoxLayout, QWidget,
    QListWidgetItem,
)

from src.config.config import get_config_path, save_config
from src.config.credentials import CredentialManager
from src.config.runtime_flags import debug_prompts_enabled
from src.config.paths import (
    bundled_defaults_dir,
    default_sprite_dir,
    is_frozen,
    log_dir,
    resolve as resolve_path,
    user_resolve,
)
from src.context.context_pack import ContextPackManager
from src.gui.managers.window_sitting import FALLBACK_POSITIONS, TARGET_MODES
from src.gui.sprites.sprite_loader import SpriteLoader
from src.gui.styles.styles import get_style_set, sprite_preview_qss
from src.gui.utils import force_taskbar_entry
from src.gui.widgets.provider_settings import (
    ModelDownloadWorker,
    ProviderSettingsWidget,
)
from src.gui.widgets.speech_bubble import BubbleStyle
from src.llm.llama_cpp import is_llama_cpp_available
from src.llm.provider_specs import (
    PROVIDER_OPENAI_COMPATIBLE,
    build_provider_info,
    get_provider_label,
)
from src.personality.personality_pack import packs_root
from src.platform import PlatformCapabilities, get_platform

logger = logging.getLogger(__name__)
_creds = CredentialManager()
_BUBBLE_STYLE_VALUES = frozenset(s.value for s in BubbleStyle)

# Etiqueta traducible de cada estilo de burbuja: el combo muestra texto, no
# la clave cruda que se guarda en ``ui.bubble_style``.
_BUBBLE_STYLE_LABEL_KEY: dict[str, str] = {
    style.value: f"dialogs.settings.bubble_style_{style.value}"
    for style in BubbleStyle
}

# Valores que acepta ``ui.overlay_default_position``.
_OVERLAY_POSITION_LABEL_KEY: dict[str, str] = {
    "bottom-right": "dialogs.settings.position_bottom_right",
    "bottom-left": "dialogs.settings.position_bottom_left",
    "top-right": "dialogs.settings.position_top_right",
    "top-left": "dialogs.settings.position_top_left",
    "center": "dialogs.settings.position_center",
}

# Idiomas ofrecidos en el combo: texto traducido + valor de configuracion.
_LANGUAGE_LABEL_KEY: dict[str, str] = {
    "auto": "dialogs.settings.language_auto",
    "en": "dialogs.settings.language_en",
    "es": "dialogs.settings.language_es",
}


# Alias compartido con el widget reutilizable (los tests/downstream siguen
# encontrando el mismo objeto de clase).
_ModelDownloadWorker = ModelDownloadWorker


def _soft_wrap_path(text: str) -> str:
    """Inserta espacios de ancho cero tras '/' y '\\\\' para que el QLabel
    pueda envolver rutas largas sin romper la ventana al borde de la pantalla."""
    return text.replace("\\", "\\\u200b").replace("/", "/\u200b")


def _search_text(label: str, aliases: tuple[str, ...] = ()) -> str:
    """Texto buscable de una fila: etiqueta traducida mas alias tecnicos.

    Los alias son terminos neutros respecto al idioma (los mismos en es y en)
    para que teclear "timeout", "endpoint" o "chroma" encuentre el ajuste
    aunque la interfaz este en espanol y la etiqueta diga otra cosa.
    """
    return " ".join([(label or "").lower(), *(a.lower() for a in aliases)])


def _focusable_buddy(widget: QWidget) -> QWidget | None:
    """Primer control focusable dentro de ``widget`` (o el propio ``widget``).

    Varias filas envuelven un ``QLineEdit`` junto a un boton "Examinar" en un
    ``QWidget`` contenedor: ese contenedor no recibe el foco, asi que la
    etiqueta de la fila debe apuntar al control interior para que al pulsarla
    se enfoque el campo. Si no hay ningun hijo focusable se devuelve ``None``
    y la etiqueta se queda sin buddy en lugar de fallar.
    """
    if widget is None:
        return None
    if widget.focusPolicy() != Qt.NoFocus:
        return widget
    for child in widget.findChildren(QWidget):
        if child.focusPolicy() != Qt.NoFocus:
            return child
    return None


def _group_row_labels(group: QGroupBox) -> str:
    """Etiquetas de fila de un grupo, en minusculas y separadas por espacios.

    El buscador solo miraba el titulo del grupo, asi que escribir "timeout" o
    "api" no encontraba nada aunque el ajuste estuviera escrito en pantalla.
    Cada control construido con ``_add_row`` / ``_labeled_slider`` guarda su
    etiqueta traducida en la propiedad ``_row_label``.
    """
    labels = []
    for widget in group.findChildren(QWidget):
        label = widget.property("_row_label")
        if label:
            labels.append(str(label))
    return " ".join(labels)


class SettingsDialog(QDialog):
    sprite_changed = Signal(str)
    language_changed = Signal()
    character_changed = Signal(str)
    provider_changed = Signal(object)

    def __init__(self, config, proactive_engine=None, parent=None, i18n=None, styles=None,
                 context_manager=None, provider_runtime=None, memory_manager=None):
        super().__init__(parent)
        self.config = config
        self.proactive_engine = proactive_engine
        self.provider_runtime = provider_runtime
        self.memory_manager = memory_manager
        self.i18n = i18n
        if styles is None:
            styles = get_style_set("light")
        self.setWindowTitle(self.i18n.t("dialogs.settings.title"))
        self.setMinimumSize(760, 580)
        self.setStyleSheet(styles["dialog"])
        self._sprite_loader = SpriteLoader(config, str(default_sprite_dir()))
        ctx_bundled = bundled_defaults_dir("data", "context_packs")
        self.context_manager = context_manager or ContextPackManager(
            config,
            str(resolve_path(config, "context", "directory")),
            bundled_dir=str(ctx_bundled) if ctx_bundled else None,
        )
        self._dirty = False
        self._setup_ui()
        self._connect_dirty_tracking()
        force_taskbar_entry(self)

    # ── helpers ──────────────────────────────────────────────────────────────

    def _add_row(self, layout, label, widget, aliases: tuple[str, ...] = ()):
        row = QHBoxLayout()
        lbl = QLabel(label)
        lbl.setMinimumWidth(130)
        row.addWidget(lbl, 0)
        row.addWidget(widget, 1)
        layout.addLayout(row)
        # Pulsar la etiqueta enfoca su control (accesorios de teclado).
        buddy = _focusable_buddy(widget)
        if buddy is not None:
            lbl.setBuddy(buddy)
        # La etiqueta traducida mas los alias tecnicos son lo que el buscador
        # compara: "timeout", "api" o "chroma" encuentran el ajuste aunque la
        # interfaz este en espanol.
        widget.setProperty("_row_label", _search_text(label, aliases))

    def _add_group(self, layout, title_key, controls_builder):
        group = QGroupBox(self.i18n.t(title_key))
        group.setProperty("_search_text", self.i18n.t(title_key).lower())
        gl = QVBoxLayout(group)
        gl.setContentsMargins(12, 8, 12, 8)
        controls_builder(gl)
        layout.addWidget(group)

    def _make_page(self, nav_key):
        page = QWidget()
        page.setProperty("_search_text", self.i18n.t(nav_key).lower())
        page_layout = QVBoxLayout(page)
        heading = QLabel(self.i18n.t(nav_key))
        heading.setObjectName("page_heading")
        page_layout.addWidget(heading)
        body = QWidget()
        body_layout = QVBoxLayout(body)
        page_layout.addWidget(self._scrollable(body), 1)
        return page, body_layout

    def _slider_with_label(self, lo, hi, val, suffix="%"):
        s = QSlider(Qt.Horizontal)
        s.setRange(lo, hi)
        s.setValue(val)
        lbl = QLabel(f"{val}{suffix}")
        s.valueChanged.connect(lambda v, l=lbl, sf=suffix: l.setText(f"{v}{sf}"))
        row = QHBoxLayout()
        row.addWidget(s, stretch=1)
        row.addWidget(lbl)
        return s, row

    def _labeled_slider(self, layout, label, lo, hi, val, suffix="%", aliases=()):
        s, row = self._slider_with_label(lo, hi, val, suffix)
        lbl = QLabel(label)
        row.insertWidget(0, lbl)
        layout.addLayout(row)
        buddy = _focusable_buddy(s)
        if buddy is not None:
            lbl.setBuddy(buddy)
        # Esta fila se construye a mano: se registra igual que en _add_row
        # para que el buscador encuentre tambien los deslizadores.
        s.setProperty("_row_label", _search_text(label, aliases))
        return s

    def _scrollable(self, widget, hmargin=75):
        widget.setContentsMargins(hmargin, 0, hmargin, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(widget)
        return scroll

    # ── 1. Apariencia ────────────────────────────────────────────────────────

    def _build_appearance_page(self, layout):
        self._add_group(layout, "dialogs.settings.appearance_theme", self._build_appearance_theme)
        self._add_group(layout, "dialogs.settings.appearance_bubble", self._build_appearance_bubble)
        self._add_group(layout, "dialogs.settings.appearance_hints", self._build_appearance_hints)
        layout.addStretch()

    def _build_appearance_theme(self, layout):
        ui = self.config.get("ui", {})

        self.ui_lang = QComboBox()
        # Texto traducido a la vista, valor de configuracion en el userData.
        for value, label_key in _LANGUAGE_LABEL_KEY.items():
            self.ui_lang.addItem(self.i18n.t(label_key), value)
        self.ui_lang.setCurrentIndex(
            max(0, self.ui_lang.findData(ui.get("language", "auto")))
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.language"), self.ui_lang)

        self.ui_theme = QComboBox()
        self.ui_theme.addItem(self.i18n.t("dialogs.settings.theme_light"), "light")
        self.ui_theme.addItem(self.i18n.t("dialogs.settings.theme_dark"), "dark")
        self.ui_theme.setCurrentIndex(
            max(0, self.ui_theme.findData(ui.get("theme", "light")))
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.theme"), self.ui_theme,
                      aliases=("tema", "light", "dark"))

        self.ui_char_size = self._labeled_slider(
            layout, self.i18n.t("dialogs.settings.character_size"),
            50, 500, ui.get("character_size", 150), "px",
        )
        self.ui_char_size.setToolTip(
            self.i18n.t("dialogs.settings.tip_ui_char_size")
        )

        self.ui_overlay_default = QComboBox()
        for value, label_key in _OVERLAY_POSITION_LABEL_KEY.items():
            self.ui_overlay_default.addItem(self.i18n.t(label_key), value)
        self.ui_overlay_default.setCurrentIndex(
            max(0, self.ui_overlay_default.findData(
                ui.get("overlay_default_position", "bottom-right")
            ))
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.overlay_default_position"),
                      self.ui_overlay_default)

        self.ui_overlay_opacity = self._labeled_slider(
            layout, self.i18n.t("dialogs.settings.overlay_opacity"),
            0, 100, int(ui.get("overlay_opacity", 1.0) * 100),
        )

        self.ui_status_icons = QCheckBox(self.i18n.t("dialogs.settings.status_icons"))
        self.ui_status_icons.setChecked(bool(ui.get("status_icons", False)))
        self.ui_status_icons.setToolTip(
            self.i18n.t("dialogs.settings.status_icons_tip")
        )
        layout.addWidget(self.ui_status_icons)

    def _build_appearance_bubble(self, layout):
        ui = self.config.get("ui", {})

        self.ui_overlay = QCheckBox(self.i18n.t("dialogs.settings.overlay_enabled"))
        self.ui_overlay.setChecked(ui.get("overlay_enabled", True))
        layout.addWidget(self.ui_overlay)

        self.ui_bubble_style = QComboBox()
        # The list is derived from the enum so it can never offer a value
        # the widget would reject at startup.
        for style in BubbleStyle:
            label_key = _BUBBLE_STYLE_LABEL_KEY.get(
                style.value, f"dialogs.settings.bubble_style_{style.value}"
            )
            self.ui_bubble_style.addItem(self.i18n.t(label_key), style.value)
        current = ui.get("bubble_style", "comic")
        if current not in _BUBBLE_STYLE_VALUES:
            current = BubbleStyle.DARK.value
        self.ui_bubble_style.setCurrentIndex(
            max(0, self.ui_bubble_style.findData(current))
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.bubble_style"), self.ui_bubble_style)

        self.ui_bubble_lines = QSpinBox()
        self.ui_bubble_lines.setRange(1, 20)
        self.ui_bubble_lines.setValue(ui.get("bubble_max_lines", 5))
        self.ui_bubble_lines.setToolTip(
            self.i18n.t("dialogs.settings.tip_ui_bubble_lines")
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.bubble_max_lines"), self.ui_bubble_lines)

        self.ui_bubble_type = QSpinBox()
        self.ui_bubble_type.setRange(0, 500)
        self.ui_bubble_type.setSuffix(" ms")
        self.ui_bubble_type.setValue(ui.get("bubble_typewriter_interval_ms", 30))
        self.ui_bubble_type.setToolTip(
            self.i18n.t("dialogs.settings.tip_ui_bubble_type")
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.bubble_typewriter_interval"),
                      self.ui_bubble_type)

        self.ui_bubble_fade = QSpinBox()
        self.ui_bubble_fade.setRange(0, 60)
        self.ui_bubble_fade.setSuffix(" s")
        self.ui_bubble_fade.setSpecialValueText(self.i18n.t("dialogs.settings.bubble_never"))
        fade_sec = ui.get("bubble_fade_delay_ms", 4000) // 1000
        self.ui_bubble_fade.setValue(fade_sec)
        self.ui_bubble_fade.setToolTip(
            self.i18n.t("dialogs.settings.tip_ui_bubble_fade")
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.bubble_duration"), self.ui_bubble_fade)

    def _build_appearance_hints(self, layout):
        hints = self.config.get("ui", {}).get("hints", {})

        self.ui_hints_enabled = QCheckBox(self.i18n.t("dialogs.settings.hints_enabled"))
        self.ui_hints_enabled.setChecked(hints.get("enabled", True))
        self.ui_hints_enabled.toggled.connect(self._on_hints_toggled)
        layout.addWidget(self.ui_hints_enabled)

        self.ui_hints_delay = QSpinBox()
        self.ui_hints_delay.setRange(0, 30000)
        self.ui_hints_delay.setSingleStep(500)
        self.ui_hints_delay.setSuffix(" ms")
        self.ui_hints_delay.setValue(hints.get("delay_ms", 2000))
        self.ui_hints_delay.setEnabled(self.ui_hints_enabled.isChecked())
        self._add_row(layout, self.i18n.t("dialogs.settings.hints_delay"), self.ui_hints_delay)

        reset_btn = QPushButton(self.i18n.t("dialogs.settings.hints_reset"))
        reset_btn.setObjectName("flat")
        reset_btn.clicked.connect(self._on_reset_hints)
        layout.addWidget(reset_btn)

    def _on_hints_toggled(self, enabled):
        self.ui_hints_delay.setEnabled(enabled)

    # ── 2. Personaje (identidad) ─────────────────────────────────────────────

    def _build_character_page(self, layout):
        self._add_group(layout, "dialogs.settings.character_personality",
                        self._build_character_personality)
        self._add_group(layout, "dialogs.settings.character_mood", self._build_character_mood)
        layout.addStretch()
        self._sync_pack_name_field()

    # ── 2b. Packs (Sprite + Personalidad + Contexto) ───────────────────────

    def _build_packs_page(self, layout):
        self._add_group(layout, "dialogs.settings.character_sprite", self._build_character_sprite)
        self._add_group(layout, "dialogs.settings.character_packs", self._build_character_packs)
        self._add_group(layout, "dialogs.settings.packs_context", self._build_context_packs)
        layout.addStretch()

    def _build_character_sprite(self, layout):
        sprite_cfg = self.config.get("ui", {}).get("sprite", {})

        sprite_sel = QHBoxLayout()
        left_col = QVBoxLayout()

        self.sprite_list = QListWidget()
        self.sprite_list.setMaximumWidth(200)
        available = self._sprite_loader.list_available_sprites()
        for name in available:
            self.sprite_list.addItem(name)
        active = self._sprite_loader.get_active_sprite_name()
        items = self.sprite_list.findItems(active, Qt.MatchExactly)
        if items:
            self.sprite_list.setCurrentItem(items[0])
        self.sprite_list.currentTextChanged.connect(self._on_sprite_selected)
        left_col.addWidget(self.sprite_list)

        self.sprite_delete_btn = QPushButton(self.i18n.t("dialogs.settings.sprite_delete"))
        # Borrar un sprite es destructivo: va en rojo, no como accion plana.
        self.sprite_delete_btn.setObjectName("danger")
        sel_name = self.sprite_list.currentItem()
        self.sprite_delete_btn.setEnabled(
            sel_name is not None and sel_name.text() != "default"
        )
        self.sprite_delete_btn.clicked.connect(self._on_delete_sprite)
        self.sprite_list.currentItemChanged.connect(self._on_sprite_item_changed)
        left_col.addWidget(self.sprite_delete_btn)

        sprite_sel.addLayout(left_col)

        preview_col = QVBoxLayout()
        self.sprite_preview = QLabel()
        self.sprite_preview.setFixedSize(150, 150)
        self.sprite_preview.setStyleSheet(sprite_preview_qss(self._preview_theme()))
        preview_col.addWidget(self.sprite_preview)

        self.ui_sprite_custom = QCheckBox(self.i18n.t("dialogs.settings.sprite_custom"))
        self.ui_sprite_custom.setChecked(sprite_cfg.get("use_custom", False))
        preview_col.addWidget(self.ui_sprite_custom)

        self.ui_sprite_path = QLineEdit(sprite_cfg.get("custom_path", "data/sprites/custom"))
        self.ui_sprite_path.setVisible(self.ui_sprite_custom.isChecked())
        self.ui_sprite_custom.toggled.connect(self.ui_sprite_path.setVisible)
        preview_col.addWidget(self.ui_sprite_path)

        self.ui_sprite_labels = QCheckBox(self.i18n.t("dialogs.settings.sprite_frame_labels"))
        self.ui_sprite_labels.setChecked(sprite_cfg.get("show_frame_labels", False))
        preview_col.addWidget(self.ui_sprite_labels)

        sprite_sel.addLayout(preview_col)
        layout.addLayout(sprite_sel)
        self._update_preview(active)

    def _build_character_personality(self, layout):
        pers = self.config.get("personality", {})
        self._manual_name = pers.get("name", "Tomo")
        self.pers_name = QLineEdit(self._manual_name)
        self.pers_name.textEdited.connect(self._on_manual_name_edited)
        self._add_row(layout, self.i18n.t("dialogs.settings.name"), self.pers_name)

        self.pers_name_hint = QLabel(self.i18n.t("dialogs.settings.pack_name_hint"))
        self.pers_name_hint.setProperty("colorRole", "muted")
        self.pers_name_hint.setWordWrap(True)
        self.pers_name_hint.setVisible(False)
        layout.addWidget(self.pers_name_hint)

        self.pers_traits = QLineEdit(pers.get("traits", "friendly, curious, helpful"))
        self._add_row(layout, self.i18n.t("dialogs.settings.traits"), self.pers_traits)

    def _on_manual_name_edited(self, text):
        self._manual_name = text

    def _build_character_mood(self, layout):
        pers = self.config.get("personality", {})
        mood_fields = [
            ("initial_happiness", "dialogs.settings.initial_happiness", 0.5),
            ("initial_energy", "dialogs.settings.initial_energy", 0.8),
            ("initial_curiosity", "dialogs.settings.initial_curiosity", 0.6),
            ("initial_closeness", "dialogs.settings.initial_closeness", 0.1),
            ("initial_connection", "dialogs.settings.initial_connection", 0.5),
        ]
        for key, label_key, default in mood_fields:
            row = QHBoxLayout()
            label = QLabel(self.i18n.t(label_key))
            row.addWidget(label)
            slider = QSlider(Qt.Horizontal)
            slider.setRange(0, 100)
            val = int(pers.get(key, default) * 100)
            slider.setValue(val)
            value_label = QLabel(f"{val}%")
            slider.valueChanged.connect(lambda v, lbl=value_label: lbl.setText(f"{v}%"))
            row.addWidget(slider, stretch=1)
            row.addWidget(value_label)
            layout.addLayout(row)
            label.setBuddy(slider)
            setattr(self, f"pers_{key}", slider)

    def _build_character_packs(self, layout):
        packs = self.config.get("personality_packs", {})

        self.pack_enabled = QCheckBox(self.i18n.t("dialogs.settings.pack_enabled"))
        self.pack_enabled.setChecked(packs.get("enabled", False))
        layout.addWidget(self.pack_enabled)

        self.pack_active = QComboBox()
        self.pack_active.setEditable(True)
        self._populate_pack_list(resolve_path(self.config, "personality_packs", "directory"))
        active = packs.get("active_pack")
        if active:
            idx = self.pack_active.findText(active)
            if idx >= 0:
                self.pack_active.setCurrentIndex(idx)
            else:
                self.pack_active.setCurrentText(active)
        self._add_row(layout, self.i18n.t("dialogs.settings.pack_active"), self.pack_active)
        self.pack_enabled.toggled.connect(self._sync_pack_name_field)
        self.pack_active.currentTextChanged.connect(self._sync_pack_name_field)

        path_row = QHBoxLayout()
        self.pack_directory = QLineEdit(packs.get("directory", "data/personality_packs"))
        path_row.addWidget(self.pack_directory, stretch=1)
        browse_btn = QPushButton(self.i18n.t("dialogs.settings.browse"))
        browse_btn.setObjectName("flat")
        browse_btn.clicked.connect(self._on_browse_pack_dir)
        path_row.addWidget(browse_btn)
        path_widget = QWidget()
        path_widget.setLayout(path_row)
        self._add_row(layout, self.i18n.t("dialogs.settings.pack_directory"), path_widget)

        btn_row = QHBoxLayout()
        reload_btn = QPushButton(self.i18n.t("dialogs.settings.pack_reload"))
        reload_btn.setObjectName("flat")
        reload_btn.clicked.connect(self._on_reload_packs)
        btn_row.addWidget(reload_btn)

        self.pack_delete_btn = QPushButton(self.i18n.t("dialogs.settings.pack_delete"))
        self.pack_delete_btn.setObjectName("danger")
        self.pack_delete_btn.setEnabled(self.pack_active.currentIndex() >= 0)
        self.pack_delete_btn.clicked.connect(self._on_delete_pack)
        self.pack_active.currentIndexChanged.connect(
            lambda i: self.pack_delete_btn.setEnabled(i >= 0)
        )
        btn_row.addWidget(self.pack_delete_btn)

        layout.addLayout(btn_row)

    def _populate_pack_list(self, directory):
        self.pack_active.clear()
        pack_dir = packs_root(Path(directory))
        if pack_dir.is_dir():
            for entry in sorted(pack_dir.iterdir()):
                if entry.is_dir() and (
                        (entry / "manifest.json").exists()
                        or (entry / "manifest.yaml").exists()):
                    self.pack_active.addItem(entry.name)
                elif entry.is_file() and entry.suffix == ".zip":
                    self.pack_active.addItem(entry.stem)

    def _pack_manager(self):
        engine = getattr(self, "proactive_engine", None)
        if engine and hasattr(engine, "pack_manager"):
            return engine.pack_manager
        return None

    def _resolve_active_pack_key(self, pack_ref):
        pm = self._pack_manager()
        if pm is None or not pack_ref:
            return None
        return pm.resolve_pack(pack_ref)

    def _sync_pack_name_field(self):
        if not hasattr(self, "pers_name"):
            return
        enabled = self.pack_enabled.isChecked()
        pack_ref = (self.pack_active.currentText() or "").strip()
        key = self._resolve_active_pack_key(pack_ref) if enabled and pack_ref else None
        pm = self._pack_manager()
        if key and pm is not None:
            self.pers_name.setText(pm.get_character_name(key))
            self.pers_name.setEnabled(False)
            self.pers_name_hint.setVisible(True)
        else:
            self.pers_name.setText(self._manual_name)
            self.pers_name.setEnabled(True)
            self.pers_name_hint.setVisible(False)

    # ── 2c. Context Packs ─────────────────────────────────────────────────

    def _build_context_packs(self, layout):
        context = self.config.setdefault("context", {})

        path_row = QHBoxLayout()
        self.ctx_directory = QLineEdit(context.get("directory", "data/context_packs"))
        path_row.addWidget(self.ctx_directory, stretch=1)
        browse_btn = QPushButton(self.i18n.t("dialogs.settings.browse"))
        browse_btn.setObjectName("flat")
        browse_btn.clicked.connect(self._on_browse_context_dir)
        path_row.addWidget(browse_btn)
        path_widget = QWidget()
        path_widget.setLayout(path_row)
        self._add_row(layout, self.i18n.t("dialogs.settings.context_directory"), path_widget)

        self.context_pack_list = QListWidget()
        self.context_pack_list.setMinimumHeight(140)
        self._populate_context_list()
        self.context_pack_list.itemChanged.connect(self._mark_dirty)
        self._add_row(layout, self.i18n.t("dialogs.settings.context_pack_list"),
                      self.context_pack_list)

        btn_row = QHBoxLayout()
        reload_btn = QPushButton(self.i18n.t("dialogs.settings.context_reload"))
        reload_btn.setObjectName("flat")
        reload_btn.clicked.connect(self._on_reload_context_packs)
        btn_row.addWidget(reload_btn)

        self.context_pack_delete_btn = QPushButton(self.i18n.t("dialogs.settings.context_delete"))
        self.context_pack_delete_btn.setObjectName("danger")
        self.context_pack_delete_btn.setEnabled(False)
        self.context_pack_delete_btn.clicked.connect(self._on_delete_context_pack)
        self.context_pack_list.currentItemChanged.connect(
            lambda cur, prev: self.context_pack_delete_btn.setEnabled(cur is not None)
        )
        btn_row.addWidget(self.context_pack_delete_btn)

        layout.addLayout(btn_row)

    def _populate_context_list(self):
        self.context_pack_list.clear()
        for pack in self.context_manager.list_packs():
            text = pack["name"]
            if pack.get("version"):
                text += f" (v{pack['version']})"
            item = QListWidgetItem(text)
            item.setData(Qt.UserRole, pack["id"])
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if pack["active"] else Qt.Unchecked)
            self.context_pack_list.addItem(item)

    def _checked_context_ids(self):
        ids = []
        for i in range(self.context_pack_list.count()):
            item = self.context_pack_list.item(i)
            if item.checkState() == Qt.Checked:
                ids.append(item.data(Qt.UserRole))
        return ids

    def _on_browse_context_dir(self):
        path = QFileDialog.getExistingDirectory(
            self, self.i18n.t("dialogs.settings.context_directory"),
            str(user_resolve(self.ctx_directory.text())),
        )
        if path:
            self.ctx_directory.setText(path)
            self._on_reload_context_packs()

    def _on_reload_context_packs(self):
        self.context_manager.packs_dir = user_resolve(self.ctx_directory.text())
        self.context_manager.scan_packs()
        self._populate_context_list()

    def _on_delete_context_pack(self):
        item = self.context_pack_list.currentItem()
        if not item:
            return
        pack_id = item.data(Qt.UserRole)
        name = item.text()
        reply = QMessageBox.question(
            self,
            self.i18n.t("dialogs.settings.confirm_title"),
            self.i18n.t("dialogs.settings.context_delete_confirm", name=name),
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        pack = self.context_manager._packs.get(pack_id)
        if not pack:
            logger.warning(f"Context pack '{pack_id}' not found in manager")
            return
        try:
            path = pack.path
            if path.suffix == ".zip":
                path.unlink()
            elif path.is_dir():
                shutil.rmtree(path)
            else:
                logger.warning(f"Unknown context pack path type: {path}")
                return
            logger.info(f"Deleted context pack: {name}")
            self.context_manager.scan_packs()
            self._populate_context_list()
            self.context_pack_delete_btn.setEnabled(False)
        except Exception as e:
            logger.error(f"Failed to delete context pack '{name}': {e}")
            QMessageBox.warning(
                self,
                self.i18n.t("dialogs.settings.confirm_title"),
                str(e),
            )

    # ── 3. Mente ─────────────────────────────────────────────────────────────

    def _build_mind_page(self, layout):
        self._add_group(layout, "dialogs.settings.mind_llm", self._build_mind_llm)

        mg = QGroupBox(self.i18n.t("dialogs.settings.memory_general"))
        mg.setProperty("_search_text", self.i18n.t("dialogs.settings.memory_general").lower())
        mgl = QVBoxLayout(mg)
        mgl.setContentsMargins(12, 8, 12, 8)
        self._build_memory_general(mgl)
        layout.addWidget(mg)

        mc = QGroupBox(self.i18n.t("dialogs.settings.memory_chroma"))
        mc.setProperty("_search_text", self.i18n.t("dialogs.settings.memory_chroma").lower())
        mcl = QVBoxLayout(mc)
        mcl.setContentsMargins(12, 8, 12, 8)
        self._build_memory_chroma(mcl)
        layout.addWidget(mc)

        me = QGroupBox(self.i18n.t("dialogs.settings.memory_episodic"))
        me.setProperty("_search_text", self.i18n.t("dialogs.settings.memory_episodic").lower())
        mel = QVBoxLayout(me)
        mel.setContentsMargins(12, 8, 12, 8)
        self._build_memory_episodic(mel)
        layout.addWidget(me)

        mr = QGroupBox(self.i18n.t("dialogs.settings.memory_context_rules"))
        mr.setProperty(
            "_search_text",
            _search_text(
                self.i18n.t("dialogs.settings.memory_context_rules"),
                ("reglas", "rules", "contexto", "context"),
            ),
        )
        mrl = QVBoxLayout(mr)
        mrl.setContentsMargins(12, 8, 12, 8)
        self._build_memory_rules(mrl)
        layout.addWidget(mr)

        layout.addStretch()

    def _build_mind_llm(self, layout):
        self.provider_widget = ProviderSettingsWidget(
            self.config,
            self.i18n,
            api_key=_creds.get_secret("llm_api_key") or "",
            provider_runtime=self.provider_runtime,
            llama_available=is_llama_cpp_available(),
        )
        layout.addWidget(self.provider_widget)
        pw = self.provider_widget
        # Atributos historicos del dialogo: apuntan a los controles del widget
        # para no romper busquedas, tooltips ni tests existentes.
        self.llm_provider = pw.provider_combo
        self.llm_model = pw.model_combo
        self.llm_endpoint = pw.endpoint_edit
        self.llm_api_key = pw.api_key_edit
        self.llm_timeout = pw.timeout_spin
        self.llm_temperature = pw.temperature_spin
        self.llm_temperature_auto = pw.temperature_auto
        self.llama_path = pw.llama_path
        self.llama_ctx = pw.llama_ctx
        self.llama_download_btn = pw.llama_download_btn
        pw.model_downloaded.connect(self._on_model_downloaded)
        pw.download_error.connect(self._on_provider_download_error)

    def _on_browse_llama_path(self):
        self.provider_widget._on_browse_llama_path()

    def _on_download_model(self):
        self.provider_widget.start_download()

    def _on_model_downloaded(self, dest):
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Information)
        box.setWindowTitle(self.i18n.t("dialogs.settings.title"))
        box.setText(
            _soft_wrap_path(
                self.i18n.t("dialogs.settings.model_downloaded", path=str(dest))
            )
        )
        box.setInformativeText(
            self.i18n.t("dialogs.settings.model_downloaded_provider")
        )
        label = box.findChild(QLabel)
        if label is not None:
            label.setWordWrap(True)
        box.exec()

    def _on_provider_download_error(self, error):
        if error == "cancelled":
            return
        QMessageBox.warning(
            self,
            self.i18n.t("dialogs.settings.title"),
            self.i18n.t("dialogs.settings.model_download_error", error=error),
        )

    @property
    def _download_worker(self):
        widget = getattr(self, "provider_widget", None)
        return getattr(widget, "_download_worker", None) if widget else None

    @_download_worker.setter
    def _download_worker(self, worker):
        if getattr(self, "provider_widget", None) is not None:
            self.provider_widget._download_worker = worker

    def _abort_download(self):
        widget = getattr(self, "provider_widget", None)
        if widget is not None:
            widget.abort_download()

    def _shutdown_provider_widget(self):
        widget = getattr(self, "provider_widget", None)
        if widget is not None:
            widget.shutdown()

    def closeEvent(self, event):
        if not self._confirm_discard():
            event.ignore()
            return
        self._dirty = False
        self._abort_download()
        self._shutdown_provider_widget()
        super().closeEvent(event)

    def reject(self):
        # La tecla Esc no pasa por closeEvent (QDialog llama a reject()), así
        # que la confirmación hay que repetirla aquí.
        if not self._confirm_discard():
            return
        self._dirty = False
        self._abort_download()
        self._shutdown_provider_widget()
        super().reject()

    def _confirm_discard(self) -> bool:
        """Pregunta por los cambios sin guardar; True si se puede cerrar.

        Sin cambios pendientes devuelve True directamente (no molesta al
        usuario con un diálogo que no tiene sentido).
        """
        if not self._dirty:
            return True
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(self.i18n.t("dialogs.settings.discard_title"))
        box.setText(self.i18n.t("dialogs.settings.discard_body"))
        keep_editing = box.addButton(
            self.i18n.t("dialogs.settings.discard_cancel"),
            QMessageBox.ButtonRole.RejectRole,
        )
        box.addButton(
            self.i18n.t("dialogs.settings.discard_confirm"),
            QMessageBox.ButtonRole.AcceptRole,
        )
        # Por defecto se conserva lo editado: descartar debe ser explícito.
        box.setDefaultButton(keep_editing)
        box.exec()
        return box.clickedButton() is not keep_editing

    def _build_memory_general(self, layout):
        mem = self.config.get("memory", {})

        self.mem_short_term_enabled = QCheckBox(
            self.i18n.t("dialogs.settings.memory_short_term_enabled")
        )
        self.mem_short_term_enabled.setChecked(
            bool(mem.get("short_term_enabled", True))
        )
        layout.addWidget(self.mem_short_term_enabled)

        self.mem_medium_term_enabled = QCheckBox(
            self.i18n.t("dialogs.settings.memory_medium_term_enabled")
        )
        self.mem_medium_term_enabled.setChecked(
            bool(mem.get("medium_term_enabled", True))
        )
        layout.addWidget(self.mem_medium_term_enabled)

        self.mem_long_term_enabled = QCheckBox(
            self.i18n.t("dialogs.settings.memory_long_term_enabled")
        )
        self.mem_long_term_enabled.setChecked(
            bool(mem.get("long_term_enabled", True))
        )
        layout.addWidget(self.mem_long_term_enabled)

        self.mem_context_rules_enabled = QCheckBox(
            self.i18n.t("dialogs.settings.memory_context_rules_enabled")
        )
        self.mem_context_rules_enabled.setChecked(
            bool(mem.get("context_rules_enabled", True))
        )
        layout.addWidget(self.mem_context_rules_enabled)

        self.mem_short_term = QSpinBox()
        self.mem_short_term.setRange(1, 100)
        self.mem_short_term.setValue(mem.get("max_short_term_messages", 20))
        self.mem_short_term.setToolTip(
            self.i18n.t("dialogs.settings.tip_mem_short_term")
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.max_short_term_messages"),
                      self.mem_short_term, aliases=("corto plazo", "short term"))

        self.mem_include_notes = QCheckBox(self.i18n.t("dialogs.settings.context_include_notes"))
        self.mem_include_notes.setChecked(mem.get("include_notes", True))
        layout.addWidget(self.mem_include_notes)

        clear_btn = QPushButton(self.i18n.t("dialogs.settings.memory_clear_all"))
        clear_btn.setObjectName("danger")
        clear_btn.clicked.connect(self._on_clear_memories)
        layout.addWidget(clear_btn)

    def _build_memory_chroma(self, layout):
        mem = self.config.get("memory", {})

        path_row = QHBoxLayout()
        self.mem_chroma_path = QLineEdit(mem.get("chroma_persist_path", "./chroma_db"))
        self.mem_chroma_path.setToolTip(
            self.i18n.t("dialogs.settings.tip_mem_chroma_path")
        )
        path_row.addWidget(self.mem_chroma_path, stretch=1)
        browse_btn = QPushButton(self.i18n.t("dialogs.settings.browse"))
        browse_btn.setObjectName("flat")
        browse_btn.clicked.connect(self._on_browse_chroma_path)
        path_row.addWidget(browse_btn)
        path_widget = QWidget()
        path_widget.setLayout(path_row)
        self._add_row(layout, self.i18n.t("dialogs.settings.chroma_path"), path_widget,
                      aliases=("chroma", "vector"))

        self.mem_embed_model = QComboBox()
        self.mem_embed_model.setEditable(True)
        self.mem_embed_model.setToolTip(
            self.i18n.t("dialogs.settings.tip_mem_embed_model")
        )
        known_models = [
            "all-MiniLM-L6-v2", "all-mpnet-base-v2",
            "BAAI/bge-small-en-v1.5", "intfloat/e5-small-v2",
        ]
        self.mem_embed_model.addItems(known_models)
        current = mem.get("embedding_model", "all-MiniLM-L6-v2")
        idx = self.mem_embed_model.findText(current)
        if idx >= 0:
            self.mem_embed_model.setCurrentIndex(idx)
        else:
            self.mem_embed_model.setCurrentText(current)
        self._add_row(layout, self.i18n.t("dialogs.settings.embedding_model"),
                      self.mem_embed_model,
                      aliases=("embeddings", "embedding", "vector"))

        reindex_btn = QPushButton(self.i18n.t("dialogs.settings.memory_reindex"))
        reindex_btn.setObjectName("flat")
        reindex_btn.clicked.connect(self._on_reindex_notes)
        layout.addWidget(reindex_btn)

    def _build_memory_episodic(self, layout):
        mem = self.config.get("memory", {})

        self.mem_episodic_msg = QSpinBox()
        self.mem_episodic_msg.setRange(5, 50)
        self.mem_episodic_msg.setValue(mem.get("episodic_message_threshold", 15))
        self.mem_episodic_msg.setToolTip(
            self.i18n.t("dialogs.settings.tip_mem_episodic_msg")
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.episodic_message_threshold"),
                      self.mem_episodic_msg,
                      aliases=("episódica", "episodica", "episodic"))

        self.mem_episodic_threshold = self._labeled_slider(
            layout, self.i18n.t("dialogs.settings.episodic_auto_threshold"),
            0, 100, int(mem.get("episodic_auto_threshold", 0.6) * 100),
            aliases=("episódica", "episodica", "episodic"),
        )
        self.mem_episodic_threshold.setToolTip(
            self.i18n.t("dialogs.settings.tip_mem_episodic_threshold")
        )

        self.mem_auto_summary = QCheckBox(self.i18n.t("dialogs.settings.episodic_auto_summary"))
        self.mem_auto_summary.setChecked(mem.get("auto_session_summary", False))
        layout.addWidget(self.mem_auto_summary)

    def _build_memory_rules(self, layout):
        self.rules_list = QListWidget()
        self.rules_list.setMinimumHeight(90)
        self.rules_list.currentItemChanged.connect(self._on_rule_selected)
        layout.addWidget(self.rules_list)

        trigger_row = QHBoxLayout()
        self.rule_trigger = QLineEdit()
        self.rule_trigger.setPlaceholderText(
            self.i18n.t("dialogs.settings.rule_trigger_placeholder")
        )
        trigger_row.addWidget(QLabel(self.i18n.t("dialogs.settings.rule_trigger")))
        trigger_row.addWidget(self.rule_trigger, stretch=1)
        layout.addLayout(trigger_row)

        app_row = QHBoxLayout()
        self.rule_app = QLineEdit()
        self.rule_app.setPlaceholderText(
            self.i18n.t("dialogs.settings.rule_app_placeholder")
        )
        app_row.addWidget(QLabel(self.i18n.t("dialogs.settings.rule_app")))
        app_row.addWidget(self.rule_app, stretch=1)
        layout.addLayout(app_row)

        self.rule_active = QCheckBox(self.i18n.t("dialogs.settings.rule_active"))
        self.rule_active.setChecked(True)
        layout.addWidget(self.rule_active)

        buttons = QHBoxLayout()
        self.rule_save_btn = QPushButton(self.i18n.t("dialogs.settings.rule_save"))
        self.rule_save_btn.clicked.connect(self._save_context_rule)
        buttons.addWidget(self.rule_save_btn)
        self.rule_delete_btn = QPushButton(self.i18n.t("dialogs.settings.rule_delete"))
        self.rule_delete_btn.setObjectName("flat")
        self.rule_delete_btn.clicked.connect(self._delete_context_rule)
        buttons.addWidget(self.rule_delete_btn)
        buttons.addStretch()
        layout.addLayout(buttons)

        self._rules_editing_id = None
        if self.memory_manager is None:
            self.rules_list.setEnabled(False)
            self.rule_trigger.setEnabled(False)
            self.rule_app.setEnabled(False)
            self.rule_active.setEnabled(False)
            self.rule_save_btn.setEnabled(False)
            self.rule_delete_btn.setEnabled(False)
        else:
            self._refresh_context_rules()

    def _refresh_context_rules(self):
        self.rules_list.clear()
        if self.memory_manager is None:
            return
        getter = getattr(self.memory_manager, "get_context_rules", None)
        if not callable(getter):
            return
        try:
            rules = getter(include_inactive=True) or []
        except Exception:
            logger.exception("No se pudieron cargar las reglas de contexto")
            return
        for rule in rules:
            meta = rule.get("metadata", {}) or {}
            text = rule.get("document") or meta.get("trigger") or ""
            inactive = "" if meta.get("active", True) else " [off]"
            app = f" ({meta.get('app')})" if meta.get("app") else ""
            item = QListWidgetItem(f"{text}{app}{inactive}")
            item.setData(Qt.ItemDataRole.UserRole, rule.get("id"))
            item.setData(Qt.ItemDataRole.UserRole + 1, rule)
            self.rules_list.addItem(item)

    def _on_rule_selected(self, current, previous=None):
        if current is None:
            self._rules_editing_id = None
            self.rule_delete_btn.setEnabled(False)
            return
        rule = current.data(Qt.ItemDataRole.UserRole + 1) or {}
        meta = rule.get("metadata", {}) or {}
        self._rules_editing_id = current.data(Qt.ItemDataRole.UserRole)
        self.rule_trigger.setText(rule.get("document") or meta.get("trigger", ""))
        self.rule_app.setText(meta.get("app", ""))
        self.rule_active.setChecked(bool(meta.get("active", True)))
        self.rule_delete_btn.setEnabled(True)

    def _save_context_rule(self):
        if self.memory_manager is None:
            return
        text = self.rule_trigger.text().strip()
        if not text:
            return
        app = self.rule_app.text().strip() or None
        active = self.rule_active.isChecked()
        try:
            if self._rules_editing_id:
                self.memory_manager.update_context_rule(
                    self._rules_editing_id, text, app=app, document=text,
                    active=active,
                )
            else:
                self.memory_manager.add_context_rule(
                    text, app=app, document=text, active=active
                )
        except Exception:
            logger.exception("No se pudo guardar la regla de contexto")
            return
        self._rules_editing_id = None
        self.rule_trigger.clear()
        self.rule_app.clear()
        self.rule_active.setChecked(True)
        self._refresh_context_rules()

    def _delete_context_rule(self):
        if self.memory_manager is None or not self._rules_editing_id:
            return
        try:
            self.memory_manager.delete_context_rule(self._rules_editing_id)
        except Exception:
            logger.exception("No se pudo borrar la regla de contexto")
            return
        self._rules_editing_id = None
        self.rule_trigger.clear()
        self.rule_app.clear()
        self._refresh_context_rules()
        self.rule_delete_btn.setEnabled(False)

    # ── 4. Comportamiento ────────────────────────────────────────────────────

    def _build_behavior_page(self, layout):
        self._add_group(layout, "dialogs.settings.behavior_proactive", self._build_behavior_proactive)
        self._add_group(layout, "dialogs.settings.behavior_sleep", self._build_behavior_sleep)
        self._add_group(layout, "dialogs.settings.behavior_modes", self._build_behavior_modes)
        self._add_group(layout, "dialogs.settings.privacy_group", self._build_behavior_privacy)
        layout.addStretch()

    def _build_behavior_proactive(self, layout):
        modes = self.config.get("modes", {})

        self.proactive_cb = QCheckBox(self.i18n.t("dialogs.settings.enable_comments"))
        self.proactive_cb.setChecked(modes.get("proactive_comments", False))
        layout.addWidget(self.proactive_cb)

        self.cooldown_spin = QSpinBox()
        self.cooldown_spin.setRange(60, 7200)
        self.cooldown_spin.setSuffix("s")
        self.cooldown_spin.setValue(modes.get("proactive_cooldown_seconds", 1800))
        self.cooldown_spin.setToolTip(
            self.i18n.t("dialogs.settings.tip_cooldown_spin")
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.cooldown_label"), self.cooldown_spin,
                      aliases=("cooldown", "espera"))

        self.max_spin = QSpinBox()
        self.max_spin.setRange(0, 20)
        self.max_spin.setValue(modes.get("max_comments_per_hour", 2))
        self.max_spin.setToolTip(
            self.i18n.t("dialogs.settings.tip_max_spin")
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.max_per_hour_label"), self.max_spin)

        self.prob_spin = self._labeled_slider(
            layout, self.i18n.t("dialogs.settings.random_prob_label"),
            0, 100, int(modes.get("comment_probability", 0.1) * 100),
            aliases=("probabilidad", "prob"),
        )
        self.prob_spin.setToolTip(
            self.i18n.t("dialogs.settings.tip_prob_spin")
        )

        self.idle_spin = QSpinBox()
        self.idle_spin.setRange(1, 120)
        self.idle_spin.setSuffix(" min")
        self.idle_spin.setValue(int(modes.get("proactive_idle_minutes", 10)))
        self.idle_spin.setToolTip(
            self.i18n.t("dialogs.settings.tip_idle_spin")
        )
        self._add_row(
            layout,
            self.i18n.t("dialogs.settings.idle_minutes_label"),
            self.idle_spin,
            aliases=("idle", "inactividad", "inactivo"),
        )

        self.quiet_spin = QSpinBox()
        self.quiet_spin.setRange(0, 120)
        self.quiet_spin.setSuffix(" min")
        self.quiet_spin.setValue(int(modes.get("proactive_quiet_minutes", 2)))
        self.quiet_spin.setToolTip(
            self.i18n.t("dialogs.settings.tip_quiet_spin")
        )
        self._add_row(
            layout,
            self.i18n.t("dialogs.settings.quiet_minutes_label"),
            self.quiet_spin,
            aliases=("quiet", "silencio", "pausa"),
        )

    def _build_behavior_sleep(self, layout):
        ui = self.config.get("ui", {})

        self.sleep_low_energy_cb = QCheckBox(
            self.i18n.t("dialogs.settings.sleep_low_energy")
        )
        self.sleep_low_energy_cb.setChecked(ui.get("sleep_low_energy_enabled", True))
        layout.addWidget(self.sleep_low_energy_cb)

        self.sleep_timeout_spin = QSpinBox()
        self.sleep_timeout_spin.setRange(30, 3600)
        self.sleep_timeout_spin.setSuffix(" s")
        self.sleep_timeout_spin.setValue(ui.get("sleep_timeout_seconds", 300))
        self.sleep_timeout_spin.setToolTip(
            self.i18n.t("dialogs.settings.tip_sleep_timeout_spin")
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.sleep_timeout"),
                      self.sleep_timeout_spin)

    def _build_behavior_modes(self, layout):
        self.behavior_focus_cb = QCheckBox(self.i18n.t("dialogs.settings.behavior_focus_mode"))
        engine = getattr(self, "proactive_engine", None)
        if engine and hasattr(engine, "policy"):
            self.behavior_focus_cb.setChecked(
                getattr(engine.policy, "_focus_mode", False)
            )
        layout.addWidget(self.behavior_focus_cb)

        self.behavior_dnd_cb = QCheckBox(self.i18n.t("dialogs.settings.behavior_dnd_mode"))
        if engine and hasattr(engine, "policy"):
            self.behavior_dnd_cb.setChecked(
                getattr(engine.policy, "_dnd_mode", False)
            )
        layout.addWidget(self.behavior_dnd_cb)

    def _build_behavior_privacy(self, layout):
        privacy = self.config.setdefault("privacy", {})
        self.privacy_monitor_cb = QCheckBox(self.i18n.t("dialogs.settings.privacy_monitoring"))
        self.privacy_monitor_cb.setChecked(privacy.get("monitor_active_window", True))
        layout.addWidget(self.privacy_monitor_cb)
        if not self._platform_capabilities().window_enumeration:
            self.privacy_monitor_cb.setEnabled(False)
            self.privacy_monitor_cb.setToolTip(
                self.i18n.t("dialogs.settings.disabled_platform")
            )

    # ── 5. Avanzado ──────────────────────────────────────────────────────────

    def _build_advanced_page(self, layout):
        self._add_group(layout, "dialogs.settings.advanced_platform",
                        self._build_advanced_platform)
        self._add_group(layout, "dialogs.settings.advanced_sitting", self._build_advanced_sitting)
        self._add_group(layout, "dialogs.settings.advanced_database", self._build_advanced_database)
        self._add_group(layout, "dialogs.settings.advanced_logs", self._build_advanced_logs)
        self._add_group(layout, "dialogs.settings.advanced_about", self._build_advanced_about)
        layout.addStretch()

    def _platform_capabilities(self) -> PlatformCapabilities:
        """Capabilities of the current platform adapter, cached per dialog."""
        caps = getattr(self, "_platform_caps", None)
        if caps is None:
            caps = get_platform().capabilities
            self._platform_caps = caps
        return caps

    def _build_advanced_platform(self, layout):
        caps = self._platform_capabilities()
        missing_keys = []
        if not caps.window_enumeration:
            missing_keys.append("dialogs.settings.cap_window_enumeration")
        if not caps.idle_time:
            missing_keys.append("dialogs.settings.cap_idle_time")
        if not caps.taskbar_detection or not caps.taskbar_entry:
            missing_keys.append("dialogs.settings.cap_taskbar")
        if not caps.open_path:
            missing_keys.append("dialogs.settings.cap_open_path")
        if missing_keys:
            missing = ", ".join(self.i18n.t(key) for key in missing_keys)
            text = self.i18n.t(
                "dialogs.settings.advanced_platform_body", missing=missing
            )
        else:
            text = self.i18n.t("dialogs.settings.advanced_platform_full")
        body = QLabel(text)
        body.setWordWrap(True)
        self.adv_platform_body = body
        layout.addWidget(body)

    @staticmethod
    def _select_combo_data(combo, value):
        """Select the item whose userData matches value (legacy-aware)."""
        index = combo.findData(value)
        if index < 0 and value == "desktop":
            index = combo.findData("fixed_spot")
        if index >= 0:
            combo.setCurrentIndex(index)

    def _build_advanced_sitting(self, layout):
        ws = self.config.get("window_sitting", {})

        self.ws_enabled = QCheckBox(self.i18n.t("dialogs.settings.ws_enabled"))
        self.ws_enabled.setChecked(ws.get("enabled", True))
        layout.addWidget(self.ws_enabled)

        target_labels = {
            "active_window": "ws_target_active",
            "mouse_window": "ws_target_mouse",
            "closest_window": "ws_target_closest",
            "fixed_spot": "ws_target_fixed",
        }
        self.ws_target = QComboBox()
        for mode in TARGET_MODES:
            self.ws_target.addItem(
                self.i18n.t(f"dialogs.settings.{target_labels[mode]}"), mode
            )
        self._select_combo_data(self.ws_target, ws.get("target", "active_window"))
        self._add_row(layout, self.i18n.t("dialogs.settings.ws_target"), self.ws_target)

        self.ws_transition = self._labeled_slider(
            layout, self.i18n.t("dialogs.settings.ws_transition_speed"),
            0, 40, int(ws.get("transition_speed", 0.5) * 20),
        )
        self.ws_transition.setToolTip(
            self.i18n.t("dialogs.settings.tip_ws_transition")
        )

        self.ws_fallback = QComboBox()
        for position in FALLBACK_POSITIONS:
            key = "ws_fallback_" + position.replace("-", "_")
            self.ws_fallback.addItem(
                self.i18n.t(f"dialogs.settings.{key}"), position
            )
        self._select_combo_data(
            self.ws_fallback, ws.get("fallback_position", "bottom-right")
        )
        self._add_row(layout, self.i18n.t("dialogs.settings.ws_fallback_position"),
                      self.ws_fallback)

        self.ws_maximized = QComboBox()
        self.ws_minimized = QComboBox()
        for combo in (self.ws_maximized, self.ws_minimized):
            combo.addItem(self.i18n.t("dialogs.settings.ws_behavior_ignore"), 0)
            combo.addItem(self.i18n.t("dialogs.settings.ws_behavior_adjust"), 1)
        self._select_combo_data(self.ws_maximized, ws.get("maximized_behavior", 1))
        self._select_combo_data(self.ws_minimized, ws.get("minimized_behavior", 0))
        self._add_row(layout, self.i18n.t("dialogs.settings.ws_maximized_behavior"),
                      self.ws_maximized)
        self._add_row(layout, self.i18n.t("dialogs.settings.ws_minimized_behavior"),
                      self.ws_minimized)

        if not self._platform_capabilities().window_enumeration:
            for widget in (self.ws_target, self.ws_fallback,
                           self.ws_maximized, self.ws_minimized):
                widget.setEnabled(False)
                widget.setToolTip(self.i18n.t("dialogs.settings.disabled_platform"))

    def _build_advanced_database(self, layout):
        db = self.config.get("database", {})

        self.db_path = QLineEdit(db.get("sqlite_path", "./data/tomodesk.db"))
        self.db_path.setReadOnly(True)
        self._add_row(layout, self.i18n.t("dialogs.settings.database_path"), self.db_path)

        btn_row = QHBoxLayout()
        compact_btn = QPushButton(self.i18n.t("dialogs.settings.db_compact"))
        compact_btn.setObjectName("flat")
        compact_btn.clicked.connect(self._on_compact_db)
        btn_row.addWidget(compact_btn)

        export_btn = QPushButton(self.i18n.t("dialogs.settings.db_export"))
        export_btn.setObjectName("flat")
        export_btn.clicked.connect(self._on_export_memories)
        btn_row.addWidget(export_btn)

        import_btn = QPushButton(self.i18n.t("dialogs.settings.db_import"))
        import_btn.setObjectName("flat")
        import_btn.clicked.connect(self._on_import_memories)
        btn_row.addWidget(import_btn)

        layout.addLayout(btn_row)

    def _build_advanced_logs(self, layout):
        self.log_level = QComboBox()
        self.log_level.addItems(["DEBUG", "INFO", "WARNING", "ERROR"])
        level = self.config.get("logs", {}).get("level", "INFO")
        self.log_level.setCurrentText(level)
        self._add_row(layout, self.i18n.t("dialogs.settings.log_level"), self.log_level)

        self.debug_prompts = QCheckBox(self.i18n.t("dialogs.settings.debug_prompts"))
        self.debug_prompts.setChecked(
            bool(self.config.get("logs", {}).get("debug_prompts", False))
        )
        layout.addWidget(self.debug_prompts)

        open_log_btn = QPushButton(self.i18n.t("dialogs.settings.log_open_folder"))
        open_log_btn.setObjectName("flat")
        open_log_btn.clicked.connect(self._on_open_logs_folder)
        layout.addWidget(open_log_btn)

    def _build_advanced_about(self, layout):
        from src import __version__
        info = self._active_provider_info()
        about_text = QLabel(
            self.i18n.t("app.about_text",
                        name=self.config["personality"]["name"],
                        model=info.model or self.config.get("llm", {}).get("model", ""),
                        version=__version__)
        )
        about_text.setWordWrap(True)
        layout.addWidget(about_text)

        tutorial_btn = QPushButton(self.i18n.t("dialogs.settings.tutorial_play"))
        tutorial_btn.setObjectName("flat")
        tutorial_btn.clicked.connect(self._on_play_tutorial)
        layout.addWidget(tutorial_btn)

    # ── sprite helpers ───────────────────────────────────────────────────────

    def _preview_theme(self) -> str:
        """Tema con el que se pinta el marco del preview de sprites.

        Se toma del combo de tema (la pagina de Apariencia se construye
        antes que la de Packs) y se cae en la configuracion si todavia no
        existe, para no depender del orden de construccion.
        """
        combo = getattr(self, "ui_theme", None)
        if combo is not None:
            theme = combo.currentData()
            if theme:
                return str(theme)
        return str(self.config.get("ui", {}).get("theme", "light"))

    def _on_sprite_selected(self, name: str):
        if name:
            self._update_preview(name)
            self.ui_sprite_custom.setChecked(False)
            self.ui_sprite_path.setEnabled(False)

    def _on_sprite_item_changed(self, current, previous):
        self.sprite_delete_btn.setEnabled(
            current is not None and current.text() != "default"
        )

    def _update_preview(self, name: str):
        pix = self._sprite_loader.get_preview(name)
        if pix and not pix.isNull():
            scaled = pix.scaled(140, 140,
                                Qt.KeepAspectRatio,
                                Qt.SmoothTransformation)
            self.sprite_preview.setPixmap(scaled)
        else:
            self.sprite_preview.clear()

    def _on_delete_sprite(self):
        item = self.sprite_list.currentItem()
        if not item:
            return
        name = item.text()
        reply = QMessageBox.question(
            self,
            self.i18n.t("dialogs.settings.confirm_title"),
            self.i18n.t("dialogs.settings.sprite_delete_confirm", name=name),
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        sprite_dir = self._sprite_loader.base_path / name
        if is_frozen():
            QMessageBox.warning(
                self,
                self.i18n.t("dialogs.settings.confirm_title"),
                self.i18n.t(
                    "dialogs.settings.sprite_delete_bundled",
                    default="Bundled sprites cannot be deleted.",
                ),
            )
            return
        try:
            if sprite_dir.is_dir():
                shutil.rmtree(sprite_dir)
            logger.info(f"Deleted sprite: {name}")
            self._refresh_sprite_list()
            self.sprite_preview.clear()
        except Exception as e:
            logger.error(f"Failed to delete sprite '{name}': {e}")
            QMessageBox.warning(
                self,
                self.i18n.t("dialogs.settings.confirm_title"),
                str(e),
            )

    def _refresh_sprite_list(self):
        self.sprite_list.currentItemChanged.disconnect(self._on_sprite_item_changed)
        self.sprite_list.clear()
        for name in self._sprite_loader.list_available_sprites():
            self.sprite_list.addItem(name)
        self.sprite_list.currentItemChanged.connect(self._on_sprite_item_changed)
        self.sprite_delete_btn.setEnabled(False)

    # ── action helpers ───────────────────────────────────────────────────────

    def _on_clear_memories(self):
        reply = QMessageBox.question(
            self,
            self.i18n.t("dialogs.settings.confirm_title"),
            self.i18n.t("dialogs.settings.confirm_clear_memories"),
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply == QMessageBox.Yes:
            mm = getattr(self.parent(), "memory_manager", None)
            if mm:
                try:
                    mm.clear_all_memories()
                    logger.info("All memories cleared via settings")
                    QMessageBox.information(
                        self, self.i18n.t("dialogs.settings.confirm_title"),
                        self.i18n.t("dialogs.settings.memories_cleared"),
                    )
                except Exception as e:
                    logger.error(f"Clear memories failed: {e}")
                    QMessageBox.warning(
                        self, self.i18n.t("dialogs.settings.confirm_title"),
                        self.i18n.t("dialogs.settings.memory_clear_failed", error=str(e)),
                    )

    def _on_compact_db(self):
        from src.memory.database import DatabaseManager
        db_config = self.config.get("database", {}).get("sqlite_path", "./data/tomodesk.db")
        db_path = str(user_resolve(db_config))
        try:
            db = DatabaseManager(db_path)
            db.initialize()
            db.vacuum()
            db.close()
            logger.info(f"Database compacted: {db_path}")
            QMessageBox.information(
                self, self.i18n.t("dialogs.settings.confirm_title"),
                self.i18n.t("dialogs.settings.db_compact_done"),
            )
        except Exception as e:
            logger.error(f"Failed to compact database: {e}")
            QMessageBox.warning(
                self, self.i18n.t("dialogs.settings.confirm_title"),
                self.i18n.t("dialogs.settings.db_compact_failed", error=str(e)),
            )

    def _on_export_memories(self):
        path, _ = QFileDialog.getSaveFileName(
            self, self.i18n.t("dialogs.settings.db_export"),
            str(Path.home() / "tomodesk_memories.json"),
            "JSON (*.json)",
        )
        if path:
            from src.memory.memory import MemoryManager
            mm = getattr(self.parent(), "memory_manager", None)
            if mm:
                try:
                    memories = mm.list_episodic_log()
                    import json as j
                    with open(path, "w", encoding="utf-8") as f:
                        j.dump(memories, f, indent=2, ensure_ascii=False)
                    logger.info(f"Exported {len(memories)} memories to {path}")
                except Exception as e:
                    logger.error(f"Export failed: {e}")

    def _on_import_memories(self):
        path, _ = QFileDialog.getOpenFileName(
            self, self.i18n.t("dialogs.settings.db_import"),
            str(Path.home()), "JSON (*.json)",
        )
        if path:
            import json as j
            try:
                with open(path, encoding="utf-8") as f:
                    memories = j.load(f)
                from src.memory.memory import MemoryManager
                mm = getattr(self.parent(), "memory_manager", None)
                if mm and isinstance(memories, list):
                    imported = 0
                    skipped = 0
                    for m in memories:
                        if not isinstance(m, dict):
                            skipped += 1
                            continue
                        summary = (m.get("summary") or "").strip()
                        if not summary:
                            skipped += 1
                            continue
                        importance = m.get("importance_score", 0.5)
                        if isinstance(importance, bool) or not isinstance(importance, (int, float)):
                            importance = 0.5
                        else:
                            importance = max(0.0, min(1.0, importance))
                        source = m.get("source", "import")
                        if not isinstance(source, str):
                            source = "import"
                        mm.add_episodic_memory(
                            summary=summary,
                            importance_score=importance,
                            source=source,
                        )
                        imported += 1
                    logger.info(f"Imported {imported}, skipped {skipped}")
            except Exception as e:
                logger.error(f"Import failed: {e}")

    def _on_open_logs_folder(self):
        dir_path = log_dir()
        dir_path.mkdir(parents=True, exist_ok=True)
        if not get_platform().open_path(dir_path):
            logger.warning(f"Failed to open logs folder: {dir_path}")

    def _on_reset_hints(self):
        hint_manager = self._hint_manager()
        if hint_manager is not None:
            hint_manager.reset_hints()
            logger.info("All hints reset")
            QMessageBox.information(
                self, self.i18n.t("dialogs.settings.confirm_title"),
                self.i18n.t("dialogs.settings.hints_reset_done"),
            )
            return
        # No live owner yet: fall back to clearing the persisted preference
        # so the hints replay on the next start.
        try:
            mm = getattr(self.parent(), "memory_manager", None)
            if mm:
                mm.set_preference("shown_hints", "[]")
        except Exception:
            logger.warning("Failed to reset hints", exc_info=True)

    def _on_browse_pack_dir(self):
        path = QFileDialog.getExistingDirectory(
            self, self.i18n.t("dialogs.settings.pack_directory"),
            str(user_resolve(self.pack_directory.text())),
        )
        if path:
            self.pack_directory.setText(str(packs_root(Path(path))))
            self._on_reload_packs()

    def _on_reload_packs(self):
        self._populate_pack_list(user_resolve(self.pack_directory.text()))

    def _on_delete_pack(self):
        name = self.pack_active.currentText()
        if not name:
            return
        reply = QMessageBox.question(
            self,
            self.i18n.t("dialogs.settings.confirm_title"),
            self.i18n.t("dialogs.settings.pack_delete_confirm", name=name),
            QMessageBox.Yes | QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return
        engine = getattr(self, "proactive_engine", None)
        if not engine or not hasattr(engine, "pack_manager"):
            logger.warning("No pack manager available")
            return
        pm = engine.pack_manager
        key = pm.resolve_pack(name)
        pack = pm._packs.get(key or name)
        if not pack:
            logger.warning(f"Pack '{name}' not found in manager")
            return
        pack_path = pack["path"]
        try:
            if isinstance(pack_path, Path) and pack_path.suffix == ".zip":
                pack_path.unlink()
            elif pack_path.is_dir():
                shutil.rmtree(pack_path)
            else:
                logger.warning(f"Unknown pack path type: {pack_path}")
                return
            logger.info(f"Deleted pack: {name}")
            if pm._active_pack and key and pm._active_pack == key:
                pm.set_active_pack(None)
            packs = self.config.setdefault("personality_packs", {})
            if packs.get("active_pack") in (name, key):
                packs["active_pack"] = None
            pm.scan_packs()
            self._populate_pack_list(user_resolve(self.pack_directory.text()))
            self.pack_active.setCurrentIndex(-1)
            self.pack_delete_btn.setEnabled(False)
            self._sync_pack_name_field()
        except Exception as e:
            logger.error(f"Failed to delete pack '{name}': {e}")
            QMessageBox.warning(
                self,
                self.i18n.t("dialogs.settings.confirm_title"),
                str(e),
            )

    def _on_browse_chroma_path(self):
        path = QFileDialog.getExistingDirectory(
            self, self.i18n.t("dialogs.settings.chroma_path"),
            str(user_resolve(self.mem_chroma_path.text())),
        )
        if path:
            self.mem_chroma_path.setText(path)

    def _hint_manager(self):
        """Live HintManager owned by the overlay, if any."""
        overlay = getattr(self.parent(), "overlay", None)
        if overlay is not None:
            return getattr(overlay, "hint_manager", None)
        return None

    def _on_reindex_notes(self):
        from src.memory.memory import MemoryManager
        mm = getattr(self.parent(), "memory_manager", None)
        if not mm:
            return
        try:
            count = mm.reindex_notes()
            logger.info("Notes reindexed (%d)", count)
            QMessageBox.information(
                self, self.i18n.t("dialogs.settings.confirm_title"),
                self.i18n.t("dialogs.settings.memory_reindex_done"),
            )
        except Exception as e:
            logger.error(f"Reindex failed: {e}")

    def _on_play_tutorial(self):
        parent = self.parent()
        if parent is not None and hasattr(parent, "play_tutorial"):
            parent.play_tutorial()
        else:  # pragma: no cover - settings is always owned by MainWindow
            logger.warning("Tutorial requested but the owner has no play_tutorial()")

    # ── setup ────────────────────────────────────────────────────────────────

    def _setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 12, 12, 12)

        self._search_field = QLineEdit()
        self._search_field.setObjectName("search_field")
        self._search_field.setPlaceholderText(self.i18n.t("dialogs.settings.search_placeholder"))
        self._search_field.textChanged.connect(self._apply_search)
        layout.addWidget(self._search_field)

        self._no_results_label = QLabel(self.i18n.t("dialogs.settings.no_results"))
        self._no_results_label.setObjectName("no_results")
        self._no_results_label.hide()
        layout.addWidget(self._no_results_label)

        split = QHBoxLayout()

        sidebar = QWidget()
        sidebar.setObjectName("settings_sidebar")
        nav_layout = QVBoxLayout(sidebar)
        nav_layout.setContentsMargins(4, 4, 4, 4)
        self._nav = QListWidget()
        self._nav.setObjectName("settings_nav")
        self._nav.setFocusPolicy(Qt.NoFocus)
        nav_layout.addWidget(self._nav)
        split.addWidget(sidebar, 0)

        self._stack = QStackedWidget()
        split.addWidget(self._stack, 1)
        layout.addLayout(split, 1)

        self._pages = []
        self._add_nav_page("dialogs.settings.tab_appearance", self._build_appearance_page)
        self._add_nav_page("dialogs.settings.tab_packs", self._build_packs_page)
        self._add_nav_page("dialogs.settings.tab_character", self._build_character_page)
        self._add_nav_page("dialogs.settings.tab_behavior", self._build_behavior_page)
        self._add_nav_page("dialogs.settings.tab_mind", self._build_mind_page)
        self._add_nav_page("dialogs.settings.tab_advanced", self._build_advanced_page)

        self._nav.currentRowChanged.connect(self._stack.setCurrentIndex)
        self._nav.setCurrentRow(0)

        self._nav.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._nav.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._nav.setMinimumWidth(
            min(300, max(120, self._nav.sizeHintForColumn(0) + 36))
        )

        btn_layout = QHBoxLayout()
        save_btn = QPushButton(self.i18n.t("dialogs.settings.save"))
        # Primario: sin objectName (Design.md §2.1).
        save_btn.clicked.connect(self._save_settings)
        btn_layout.addWidget(save_btn)

        self._close_btn = QPushButton(self.i18n.t("dialogs.settings.close"))
        self._close_btn.setObjectName("secondary")
        self._close_btn.clicked.connect(self.close)
        btn_layout.addWidget(self._close_btn)

        layout.addLayout(btn_layout)

    def _add_nav_page(self, nav_key, builder):
        page, body_layout = self._make_page(nav_key)
        builder(body_layout)
        self._pages.append(page)
        self._stack.addWidget(page)
        self._nav.addItem(self.i18n.t(nav_key))

    def _apply_search(self, text):
        query = text.strip().lower()
        current_row = self._nav.currentRow()
        any_visible = False
        for idx, page in enumerate(self._pages):
            page_text = page.property("_search_text") or ""
            page_match = bool(query) and query in page_text
            groups = page.findChildren(QGroupBox)
            group_visible = 0
            for group in groups:
                group_text = group.property("_search_text") or ""
                matches = (
                    (not query)
                    or page_match
                    or query in group_text
                    or query in _group_row_labels(group)
                )
                group.setVisible(matches)
                if matches:
                    group_visible += 1
            visible = (not query) or page_match or group_visible > 0
            item = self._nav.item(idx)
            item.setHidden(not visible)
            if visible:
                any_visible = True
        self._no_results_label.setVisible(bool(query) and not any_visible)
        if current_row >= 0:
            current = self._nav.item(current_row)
            if current.isHidden():
                for idx in range(self._nav.count()):
                    if not self._nav.item(idx).isHidden():
                        self._nav.setCurrentRow(idx)
                        break

    # ── dirty tracking ──────────────────────────────────────────────────────

    def _mark_dirty(self):
        if not self._dirty:
            self._dirty = True

    def _connect_dirty_tracking(self):
        widget_types = [QComboBox, QCheckBox, QSpinBox, QDoubleSpinBox, QSlider, QLineEdit, QTextEdit]
        widgets = []
        for t in widget_types:
            widgets.extend(self.findChildren(t))
        for widget in widgets:
            # El buscador filtra la vista, no es un ajuste: escribir en él no
            # debe volver "sucio" el diálogo ni disparar la confirmación al cerrar.
            if widget is self._search_field or widget.objectName() == "search_field":
                continue
            if isinstance(widget, QComboBox):
                widget.currentIndexChanged.connect(self._mark_dirty)
            elif isinstance(widget, QCheckBox):
                widget.toggled.connect(self._mark_dirty)
            elif isinstance(widget, (QSpinBox, QDoubleSpinBox, QSlider)):
                widget.valueChanged.connect(self._mark_dirty)
            elif isinstance(widget, (QLineEdit, QTextEdit)):
                widget.textChanged.connect(self._mark_dirty)

    # ── save ─────────────────────────────────────────────────────────────────

    def _active_provider_info(self):
        if self.provider_runtime is not None:
            try:
                return self.provider_runtime.describe()
            except Exception:
                logger.debug("No se pudo describir el proveedor activo", exc_info=True)
        widget = getattr(self, "provider_widget", None)
        if widget is not None:
            try:
                return widget._initial_active_info()
            except Exception:
                pass
        return build_provider_info(self.config)

    @staticmethod
    def _restore_config_in_place(target: dict, snapshot: dict) -> None:
        target.clear()
        target.update(snapshot)

    def _safe_get_secret(self):
        try:
            return _creds.get_secret("llm_api_key")
        except Exception:
            return None

    def _safe_restore_secret(self, value):
        try:
            if value:
                _creds.set_secret("llm_api_key", value)
            else:
                _creds.delete_secret("llm_api_key")
        except Exception:
            logger.debug("No se pudo restaurar la credencial LLM", exc_info=True)

    def _runtime_api_key(self):
        provider = self.config.get("llm", {}).get("provider")
        if provider == PROVIDER_OPENAI_COMPATIBLE:
            return self.provider_widget.api_key()
        return None

    def _save_settings(self):
        # Se valida ANTES de mutar nada: si el endpoint del LLM es inválido
        # la configuración debe quedarse exactamente como estaba.
        if not self._validate_mind():
            return

        old_config = copy.deepcopy(self.config)
        old_llm = copy.deepcopy(self.config.get("llm", {}))
        runtime = self.provider_runtime
        old_api_key = self._safe_get_secret() if runtime is not None else None

        new_lang = self.ui_lang.currentData()
        if not new_lang:
            new_lang = "auto"
        old_lang = self.i18n.get_current_language()

        self._save_appearance()
        self._save_character()
        if not self._save_mind():
            self._restore_config_in_place(self.config, old_config)
            return
        self._save_behavior()
        self._save_advanced()
        self._save_context()

        swapped = False
        new_llm = self.config.get("llm", {})
        new_api_key = self._runtime_api_key() if runtime is not None else None
        key_changed = (
            runtime is not None
            and new_llm.get("provider") == PROVIDER_OPENAI_COMPATIBLE
            and new_api_key != old_api_key
        )
        try:
            if runtime is not None and (old_llm != new_llm or key_changed):
                runtime.swap(self.config, api_key=new_api_key)
                swapped = True
            save_config(self.config, get_config_path())
        except Exception as exc:
            logger.exception("No se pudo aplicar o guardar el proveedor LLM")
            self._restore_config_in_place(self.config, old_config)
            if swapped:
                try:
                    runtime.swap(self.config, api_key=old_api_key)
                except Exception:
                    logger.exception("No se pudo restaurar el proveedor anterior")
            if runtime is not None:
                self._safe_restore_secret(old_api_key)
            QMessageBox.warning(
                self,
                self.i18n.t("dialogs.settings.title"),
                self.i18n.t("dialogs.settings.provider_apply_error", error=str(exc)),
            )
            return

        from src.config.logging_config import apply_log_level
        apply_log_level(self.config.get("logs", {}).get("level", "INFO"))

        if runtime is not None:
            info = runtime.describe()
            self.provider_widget.set_active_info(info)
        else:
            info = build_provider_info(self.config)
            self.provider_widget.refresh_active_info()

        # Guardado correcto: ya no hay nada que confirmar al cerrar.
        self._dirty = False
        self.provider_changed.emit(info)
        self._apply_language_change(new_lang, old_lang)
        self._apply_theme()
        self.close()

    def _apply_language_change(self, new_lang: str, old_lang: str) -> None:
        """Cambia el idioma en vivo, pero solo cuando el guardado ya es un hecho."""
        resolved = self.i18n.detect_language(new_lang)
        if resolved != old_lang:
            self.i18n.set_language(resolved)
            self.language_changed.emit()

    def _save_appearance(self):
        ui = self.config.setdefault("ui", {})
        new_lang = self.ui_lang.currentData() or "auto"
        ui["language"] = new_lang
        ui["language_set"] = new_lang != "auto"
        ui["theme"] = self.ui_theme.currentData() or "light"
        ui["character_size"] = self.ui_char_size.value()
        ui["overlay_enabled"] = self.ui_overlay.isChecked()
        ui["overlay_default_position"] = (
            self.ui_overlay_default.currentData() or "bottom-right"
        )
        ui["overlay_opacity"] = self.ui_overlay_opacity.value() / 100.0
        ui["bubble_style"] = self.ui_bubble_style.currentData() or "comic"
        ui["bubble_max_lines"] = self.ui_bubble_lines.value()
        ui["bubble_typewriter_interval_ms"] = self.ui_bubble_type.value()
        fade_val = self.ui_bubble_fade.value()
        ui["bubble_fade_delay_ms"] = fade_val * 1000 if fade_val > 0 else 0
        ui["status_icons"] = self.ui_status_icons.isChecked()

        hints = ui.setdefault("hints", {})
        hints["enabled"] = self.ui_hints_enabled.isChecked()
        hints["delay_ms"] = self.ui_hints_delay.value()

        self._push_overlay_config(ui)
        self._push_status_icons(ui)

    def _push_status_icons(self, ui):
        """Aplica el ajuste de iconos a la barra de estado en caliente.

        Mismo patron que ``_push_overlay_config``: si la ventana dueña no
        expone el metodo (tests, diálogos sueltos) no pasa nada.
        """
        setter = getattr(self.parent(), "set_status_icons_enabled", None)
        if callable(setter):
            setter(bool(ui.get("status_icons", False)))

    def _push_overlay_config(self, ui):
        """Empuja los ajustes de apariencia (burbuja + opacidad) al overlay vivo.

        Sin esto los ajustes de burbuja y opacidad solo se notarían tras
        reiniciar la aplicación.
        """
        overlay = getattr(self.parent(), "overlay", None)
        if overlay is None:
            return
        if hasattr(overlay, "apply_bubble_config"):
            overlay.apply_bubble_config(ui)
        if hasattr(overlay, "apply_overlay_opacity"):
            overlay.apply_overlay_opacity(ui.get("overlay_opacity", 1.0))

    def _save_character(self):
        ui = self.config.setdefault("ui", {})
        sprite = ui.setdefault("sprite", {})
        sprite["use_custom"] = self.ui_sprite_custom.isChecked()
        sprite["custom_path"] = self.ui_sprite_path.text()
        sprite["show_frame_labels"] = self.ui_sprite_labels.isChecked()
        selected = self.sprite_list.currentItem()
        if selected and not sprite["use_custom"]:
            sprite["active"] = selected.text()
            sprite["custom_path"] = ""
        elif selected and sprite["use_custom"]:
            sprite["active"] = "custom"
        sprite_name = sprite.get("active", "default")
        self.sprite_changed.emit(sprite_name)

        pers = self.config.setdefault("personality", {})
        pers["traits"] = self.pers_traits.text()
        pers["initial_happiness"] = self.pers_initial_happiness.value() / 100.0
        pers["initial_energy"] = self.pers_initial_energy.value() / 100.0
        pers["initial_curiosity"] = self.pers_initial_curiosity.value() / 100.0
        pers["initial_closeness"] = self.pers_initial_closeness.value() / 100.0
        pers["initial_connection"] = self.pers_initial_connection.value() / 100.0

        packs = self.config.setdefault("personality_packs", {})
        packs["enabled"] = self.pack_enabled.isChecked()
        packs["directory"] = self.pack_directory.text()

        pm = self._pack_manager()
        pack_ref = (self.pack_active.currentText() or "").strip()
        key = self._resolve_active_pack_key(pack_ref) if pm else None
        packs["active_pack"] = key if (packs["enabled"] and key) else None

        if pm and packs["enabled"] and key:
            new_name = pm.get_character_name(key)
        else:
            new_name = self.pers_name.text().strip() or self._manual_name
            self.pers_name.setText(new_name)

        self._sync_pack_name_field()
        old_name = pers.get("name", "Tomo")
        pers["name"] = new_name
        if new_name != old_name:
            self.character_changed.emit(new_name)

        engine = getattr(self, "proactive_engine", None)
        if engine and hasattr(engine, "pack_manager"):
            engine.pack_manager.scan_packs()
            if packs["enabled"] and packs["active_pack"]:
                engine.pack_manager.set_active_pack(packs["active_pack"])
            else:
                engine.pack_manager.set_active_pack(None)

    def _validate_mind(self) -> bool:
        """Comprueba el borrador del LLM sin escribir nada en la config."""
        widget = getattr(self, "provider_widget", None)
        error = widget.validate_syntax() if widget is not None else None
        if error:
            logger.warning("Invalid LLM configuration: %s", error)
            QMessageBox.warning(
                self,
                self.i18n.t("dialogs.settings.title"),
                error,
            )
            return False
        return True

    def _save_mind(self):
        if not self._validate_mind():
            return False

        llm = self.config.setdefault("llm", {})
        new_llm = self.provider_widget.build_llm_config(llm)
        llm.clear()
        llm.update(new_llm)

        provider_id = llm.get("provider")
        if provider_id == PROVIDER_OPENAI_COMPATIBLE:
            api_key_value = self.provider_widget.api_key()
            if api_key_value:
                _creds.set_secret("llm_api_key", api_key_value)
            else:
                _creds.delete_secret("llm_api_key")

        if "api_key" in llm:
            del llm["api_key"]

        mem = self.config.setdefault("memory", {})
        mem["short_term_enabled"] = self.mem_short_term_enabled.isChecked()
        mem["medium_term_enabled"] = self.mem_medium_term_enabled.isChecked()
        mem["long_term_enabled"] = self.mem_long_term_enabled.isChecked()
        mem["context_rules_enabled"] = self.mem_context_rules_enabled.isChecked()
        mem["max_short_term_messages"] = self.mem_short_term.value()
        mem["include_notes"] = self.mem_include_notes.isChecked()
        mem["chroma_persist_path"] = self.mem_chroma_path.text()
        mem["embedding_model"] = self.mem_embed_model.currentText()
        mem["episodic_message_threshold"] = self.mem_episodic_msg.value()
        mem["episodic_auto_threshold"] = self.mem_episodic_threshold.value() / 100.0
        mem["auto_session_summary"] = self.mem_auto_summary.isChecked()

        return True

    def _save_behavior(self):
        modes = self.config.setdefault("modes", {})
        modes["proactive_comments"] = self.proactive_cb.isChecked()
        modes["proactive_cooldown_seconds"] = self.cooldown_spin.value()
        modes["max_comments_per_hour"] = self.max_spin.value()
        modes["comment_probability"] = self.prob_spin.value() / 100.0
        modes["proactive_idle_minutes"] = self.idle_spin.value()
        modes["proactive_quiet_minutes"] = self.quiet_spin.value()

        ui = self.config.setdefault("ui", {})
        ui["sleep_low_energy_enabled"] = self.sleep_low_energy_cb.isChecked()
        ui["sleep_timeout_seconds"] = self.sleep_timeout_spin.value()

        engine = getattr(self, "proactive_engine", None)
        if engine and hasattr(engine, "policy"):
            engine.policy.set_focus_mode(self.behavior_focus_cb.isChecked())
            engine.policy.set_dnd_mode(self.behavior_dnd_cb.isChecked())
        self._sync_parent_sitting()

        privacy = self.config.setdefault("privacy", {})
        privacy["monitor_active_window"] = self.privacy_monitor_cb.isChecked()

    def _sync_parent_sitting(self):
        """Ask the parent window to re-evaluate focus/DND sitting suspension."""
        sync = getattr(self.parent(), "_sync_sitting_suppression", None)
        if callable(sync):
            sync()

    def _save_advanced(self):
        ws = self.config.setdefault("window_sitting", {})
        ws["enabled"] = self.ws_enabled.isChecked()
        ws["target"] = self.ws_target.currentData()
        ws["transition_speed"] = self.ws_transition.value() / 20.0
        ws["fallback_position"] = self.ws_fallback.currentData()
        ws["maximized_behavior"] = int(self.ws_maximized.currentData())
        ws["minimized_behavior"] = int(self.ws_minimized.currentData())
        self._push_sitting_config(ws)

        logs = self.config.setdefault("logs", {})
        logs["level"] = self.log_level.currentText()
        logs["debug_prompts"] = self.debug_prompts.isChecked()

    def _push_sitting_config(self, ws):
        """Apply window_sitting changes to the live controller immediately."""
        overlay = getattr(self.parent(), "overlay", None)
        if overlay is not None and hasattr(overlay, "apply_sitting_config"):
            overlay.apply_sitting_config(ws)

    def _save_context(self):
        context = self.config.setdefault("context", {})
        directory = self.ctx_directory.text().strip() or "data/context_packs"
        context["directory"] = directory
        self.context_manager.packs_dir = user_resolve(directory)
        self.context_manager.scan_packs()
        self.context_manager.set_active_packs(self._checked_context_ids())

    # ── theme / reload ───────────────────────────────────────────────────────

    def _apply_theme(self):
        ui = self.config.setdefault("ui", {})
        new_theme = ui.get("theme", "light")
        styles = get_style_set(new_theme)
        self.setStyleSheet(styles["dialog"])

        new_size = self.config.get("ui", {}).get("character_size", 150)

        parent = self.parent()
        if parent and hasattr(parent, "apply_theme"):
            parent.apply_theme(new_theme, character_size=new_size)

        # El marco del preview se pinta con el token de borde del tema.
        if hasattr(self, "sprite_preview"):
            self.sprite_preview.setStyleSheet(sprite_preview_qss(new_theme))

        sprite_cfg = ui.get("sprite", {})
        if sprite_cfg.get("use_custom"):
            sprite_name = Path(sprite_cfg.get("custom_path", "")).name
        else:
            sprite_name = sprite_cfg.get("active", "default")
        if parent and hasattr(parent, "reload_sprite"):
            parent.reload_sprite(sprite_name)

    def showEvent(self, event):
        super().showEvent(event)
        if self.parent():
            p = self.parent().geometry()
            self.move(
                p.x() + (p.width() - self.width()) // 2,
                p.y() + (p.height() - self.height()) // 2,
            )
