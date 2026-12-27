"""Gestor de perfiles locales: identidad, preferencias y relación."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
)

from src.core.profiles import DEFAULT_PROFILE_ID, PREFERENCE_LIMITS
from src.gui.styles.styles import get_style_set
from src.gui.utils import confirm, force_taskbar_entry


class ProfilesDialog(QDialog):
    def __init__(self, profile_manager, parent=None, i18n=None, styles=None):
        super().__init__(parent)
        self.profile_manager = profile_manager
        self.i18n = i18n
        if styles is None:
            styles = get_style_set("light")
        self._creating = False
        self._selected_id = None
        self.switched = False
        self.setWindowTitle(self.i18n.t("dialogs.profiles.title"))
        self.setMinimumSize(560, 520)
        self.resize(660, 580)
        self.setStyleSheet(styles["dialog"])
        self._setup_ui()
        self._load_profiles()
        force_taskbar_entry(self)

    def _setup_ui(self):
        root = QVBoxLayout(self)
        root.addWidget(QLabel(self.i18n.t("dialogs.profiles.description")))

        body = QHBoxLayout()
        self.profile_list = QListWidget()
        self.profile_list.setMinimumWidth(200)
        self.profile_list.currentItemChanged.connect(self._on_selected)
        body.addWidget(self.profile_list, stretch=1)

        panel = QVBoxLayout()
        form = QFormLayout()
        self.name_edit = QLineEdit()
        self.preferred_edit = QLineEdit()
        self.language_combo = QComboBox()
        self.language_combo.addItem(
            self.i18n.t("dialogs.profiles.language_es"), "es"
        )
        self.language_combo.addItem(
            self.i18n.t("dialogs.profiles.language_en"), "en"
        )
        self.style_combo = QComboBox()
        for value in ("concise", "balanced", "detailed"):
            self.style_combo.addItem(
                self.i18n.t(f"dialogs.profiles.style_{value}"), value
            )
        self.about_edit = QLineEdit()
        self.about_edit.setMaxLength(PREFERENCE_LIMITS["about"])
        self.about_edit.setToolTip(self.i18n.t("dialogs.profiles.about_tip"))
        self.interests_edit = QLineEdit()
        self.interests_edit.setMaxLength(PREFERENCE_LIMITS["interests"])
        self.interests_edit.setToolTip(self.i18n.t("dialogs.profiles.interests_tip"))
        self.communication_edit = QLineEdit()
        self.communication_edit.setMaxLength(PREFERENCE_LIMITS["communication"])
        self.communication_edit.setToolTip(
            self.i18n.t("dialogs.profiles.communication_tip")
        )
        form.addRow(self.i18n.t("dialogs.profiles.name"), self.name_edit)
        form.addRow(self.i18n.t("dialogs.profiles.preferred_name"), self.preferred_edit)
        form.addRow(self.i18n.t("dialogs.profiles.language"), self.language_combo)
        form.addRow(self.i18n.t("dialogs.profiles.style"), self.style_combo)
        form.addRow(self.i18n.t("dialogs.profiles.about"), self.about_edit)
        form.addRow(self.i18n.t("dialogs.profiles.interests"), self.interests_edit)
        form.addRow(
            self.i18n.t("dialogs.profiles.communication"), self.communication_edit
        )
        panel.addLayout(form)

        self.relationship_label = QLabel("")
        self.relationship_label.setWordWrap(True)
        self.relationship_label.setObjectName("muted")
        panel.addWidget(self.relationship_label)
        panel.addStretch()

        self.save_btn = QPushButton(self.i18n.t("dialogs.profiles.save"))
        self.save_btn.clicked.connect(self._save)
        panel.addWidget(self.save_btn)

        actions = QHBoxLayout()
        self.new_btn = QPushButton(self.i18n.t("dialogs.profiles.new"))
        self.new_btn.setObjectName("flat")
        self.new_btn.clicked.connect(self._start_create)
        actions.addWidget(self.new_btn)

        self.use_btn = QPushButton(self.i18n.t("dialogs.profiles.use"))
        self.use_btn.setObjectName("secondary")
        self.use_btn.clicked.connect(self._use_profile)
        actions.addWidget(self.use_btn)
        actions.addStretch()
        panel.addLayout(actions)

        self.delete_btn = QPushButton(self.i18n.t("dialogs.profiles.delete"))
        self.delete_btn.setObjectName("danger")
        self.delete_btn.clicked.connect(self._delete_profile)
        panel.addWidget(self.delete_btn)

        body.addLayout(panel, stretch=2)
        root.addLayout(body, stretch=1)

        close_btn = QPushButton(self.i18n.t("dialogs.profiles.close"))
        close_btn.setObjectName("secondary")
        close_btn.clicked.connect(self.accept)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(close_btn)
        root.addLayout(row)

    def _load_profiles(self, select_id=None):
        active_id = self.profile_manager.get_active_user_id()
        self.profile_list.blockSignals(True)
        self.profile_list.clear()
        target_item = None
        for profile in self.profile_manager.list_profiles():
            label = profile["display_name"]
            if profile["id"] == active_id:
                label += f" ({self.i18n.t('dialogs.profiles.active')})"
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, profile["id"])
            self.profile_list.addItem(item)
            if select_id == profile["id"]:
                target_item = item
        self.profile_list.blockSignals(False)
        if target_item is not None:
            self.profile_list.setCurrentItem(target_item)
            self._on_selected(target_item)
        elif self.profile_list.count():
            self.profile_list.setCurrentRow(0)
            self._on_selected(self.profile_list.currentItem())

    def _on_selected(self, current, previous=None):
        if current is None:
            return
        self._creating = False
        self._selected_id = current.data(Qt.ItemDataRole.UserRole)
        profile = self.profile_manager.get_profile(self._selected_id)
        if profile is None:
            return
        self.name_edit.setText(profile.get("display_name") or "")
        self.preferred_edit.setText(profile.get("preferred_name") or "")
        preferences = profile.get("preferences") or {}
        self.about_edit.setText(preferences.get("about") or "")
        self.interests_edit.setText(preferences.get("interests") or "")
        self.communication_edit.setText(preferences.get("communication") or "")
        self._set_combo(self.language_combo, profile.get("language") or "es")
        self._set_combo(self.style_combo, profile.get("response_style") or "balanced")
        self._show_relationship(profile)
        active_id = self.profile_manager.get_active_user_id()
        is_active = self._selected_id == active_id
        self.use_btn.setEnabled(not is_active)
        self.delete_btn.setEnabled(
            not is_active and self._selected_id != DEFAULT_PROFILE_ID
        )

    @staticmethod
    def _set_combo(combo, value):
        index = combo.findData(value)
        if index >= 0:
            combo.setCurrentIndex(index)

    def _show_relationship(self, profile):
        rel = profile.get("relationship", {})
        stage = self.i18n.t(f"dialogs.profiles.stage_{rel.get('stage', 'new')}")
        summary = self.i18n.t(
            "dialogs.profiles.relationship_summary",
            stage=stage,
            closeness=int(round(rel.get("closeness", 0.0) * 100)),
            connection=int(round(rel.get("connection", 0.0) * 100)),
            count=rel.get("interaction_count", 0),
        )
        next_stage = rel.get("next_stage")
        if next_stage:
            progress_text = self.i18n.t(
                "dialogs.profiles.relationship_progress",
                next_stage=self.i18n.t(f"dialogs.profiles.stage_{next_stage}"),
                progress=int(round(rel.get("stage_progress", 0.0) * 100)),
            )
        else:
            progress_text = self.i18n.t("dialogs.profiles.relationship_top_stage")
        self.relationship_label.setText(f"{summary}\n{progress_text}")

    def _start_create(self):
        self._creating = True
        self.profile_list.clearSelection()
        self.profile_list.setCurrentItem(None)
        self.name_edit.clear()
        self.preferred_edit.clear()
        self.about_edit.clear()
        self.interests_edit.clear()
        self.communication_edit.clear()
        self._set_combo(self.language_combo, "es")
        self._set_combo(self.style_combo, "balanced")
        self.relationship_label.setText("")
        self.use_btn.setEnabled(False)
        self.delete_btn.setEnabled(False)
        self.name_edit.setFocus()

    def _save(self):
        name = self.name_edit.text().strip()
        if not name:
            self.name_edit.setFocus()
            return
        preferred = self.preferred_edit.text().strip()
        language = self.language_combo.currentData()
        style = self.style_combo.currentData()
        preferences = {
            "about": self.about_edit.text(),
            "interests": self.interests_edit.text(),
            "communication": self.communication_edit.text(),
        }
        try:
            if self._creating:
                profile = self.profile_manager.create_profile(
                    name, preferred, language, style
                )
                self.profile_manager.update_preferences(
                    profile["id"], **preferences
                )
                self._creating = False
                self._load_profiles(select_id=profile["id"])
            else:
                self.profile_manager.update_profile(
                    self._selected_id,
                    display_name=name,
                    preferred_name=preferred,
                    language=language,
                    response_style=style,
                )
                self.profile_manager.update_preferences(
                    self._selected_id, **preferences
                )
                self._load_profiles(select_id=self._selected_id)
        except ValueError:
            self.name_edit.setFocus()

    def _use_profile(self):
        if self._selected_id and self.profile_manager.switch_profile(self._selected_id):
            self.switched = True
            self._load_profiles(select_id=self._selected_id)

    def _delete_profile(self):
        if not self._selected_id:
            return
        active_id = self.profile_manager.get_active_user_id()
        if self._selected_id in (DEFAULT_PROFILE_ID, active_id):
            return
        if not confirm(
            self,
            self.i18n,
            title_key="dialogs.profiles.delete_confirm_title",
            body_key="dialogs.profiles.delete_confirm_body",
        ):
            return
        if self.profile_manager.delete_profile(self._selected_id):
            self._selected_id = None
            self._load_profiles()
