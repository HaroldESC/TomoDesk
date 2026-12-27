# Changelog

All notable changes to this project are documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.12.0] - 2026-12-27

### Added

- Per-profile preferences (`about` ≤500 chars, `interests` and
  `communication` ≤300 chars) stored under `user_preferences` for each explicit
  profile id, editable in `ProfilesDialog` on create/update and exposed as
  `preferences` in `ProfileManager.get_profile()` / `list_profiles()`. Chat and
  proactive prompts include a `[User preferences]` block only when non-empty.
- Pure relationship model (`src/core/relationship.py`) with stages `new`
  (<0.2), `warming` (<0.5), `close` (<0.8) and `trusted` (≥0.8), plus progress
  toward the next stage shown in the profile dialog and `/mood`.
- Closeness progression revised: diminishing returns (`delta * (1 - closeness)`),
  gains for user messages, long conversations, positive feedback, completed
  reminders, session end and a new `goal_completed` event; negative feedback and
  explicit ignore now reduce closeness at any level. Closeness decays at
  `relationship.closeness_decay_per_day` (default `0.02`, `0` disables) only
  while the app is open and never below `personality.initial_closeness`.
- Session-level goals backed by `episodic_log` rows with `kind='goal'`:
  `status` (`active` / `completed` / `abandoned`) and `closed_at` columns with
  an idempotent migration. New `MemoryManager.add_goal`, `list_goals`,
  `get_goal` and `set_goal_status` (SQLite + Chroma metadata sync) and
  `/goal [list|add <text>|done <id>|drop <id>]` commands (`/help` and tooltip
  updated). Completing a goal fires `goal_completed` when a state manager is
  available. Active goals appear as `[Active Goals]` (max 5) in chat and
  proactive prompts.
- Named, traceable proactive decision policy: `ProactivePolicy.evaluate()`
  returns `ProactiveDecision(allowed, rule, detail, trigger, timestamp)` with
  ordered rules `focus_mode`, `dnd_mode`, `startup_greeting`, `disabled`,
  `typing`, `recent_conversation`, `cooldown`, `hourly_limit`,
  `random_probability` and `allowed`; Focus/DND now also suppress the
  `session_start` greeting. Each decision is debug-logged and the last decision
  (bounded deque) is exposed in stats and in `/proactive` status with
  translated rule labels.
- Input activity tracking (`src/core/input_activity.py`): lightweight polling of
  the platform idle counter detects typing bursts (≥3 inputs in ~2.5 s → typing
  grace ~2 s), degrades to a no-op when `capabilities.idle_time` is false and
  starts/stops with the proactive timer. User chat messages from CLI and GUI
  (main window and overlay) open a quiet window via `note_user_message()`.
- New `modes` settings: `proactive_idle_minutes` (default 10, configurable
  `EventMonitor` idle threshold), `proactive_quiet_minutes` (default 2, recent
  conversation rule) and `proactive_prolonged_context_minutes` (default 30).
  `EventMonitor` emits `app_focus_prolonged` once per dwell on the same window
  with `{"window", "minutes"}`, reset on window change, with canned phrases in
  both comment catalogs. Settings → Behavior → Proactive gains idle and quiet
  minute spins with tooltips and search aliases.
- `ProactiveEngine` passes human-readable trigger descriptions to the LLM prompt
  instead of raw trigger names.

### Changed

- `rank_episodic` excludes completed/abandoned goals from `purpose="proactive"`
  recall and applies the goal boost to active goals; closed goals remain
  available as ordinary chat memories.
- Profile relationship data now includes `next_stage`, `next_threshold` and
  `stage_progress`.

## [1.11.0] - 2026-12-25

### Added

- Local switchable user profiles stored in SQLite (`profiles`,
  `user_preferences`, `user_state`). Each profile has isolated notes,
  reminders, interaction logs, episodic memories, long-term memories, context
  rules and a full emotional state. Existing data migrates to the `default`
  profile on startup; no authentication, encryption or cloud sync is added.
- Full emotional state persistence (all five variables) with throttled
  autosave and explicit save on shutdown/profile switch. Restoring a profile
  does not apply decay for the time the app was closed; legacy `closeness`
  remains a migration fallback.
- Profile menu and `ProfilesDialog` with identity fields (display name,
  preferred name, conversation language, response style), relationship
  summary, editing, safe switching and deletion of inactive profiles.
- Memory policy controls in Settings → Mind: short/medium/long-term memory and
  context-rule toggles plus a per-profile context-rule editor. Context rules
  are filtered by active window app and injected into the prompt context;
  `memory.context_rules_enabled` disables them.
- Deterministic episodic recall ranking combining semantic similarity,
  importance and recency, with deduplication and stable tie-breaking.
  Proactive comments use an asynchronous, single-flight LLM path grounded in
  recalled memories when available, falling back to the existing canned
  phrase on failure or when no relevant memory exists. Results are discarded
  if the profile changes or proactive comments are disabled meanwhile.
- Optional session-end episodic summaries (`memory.auto_session_summary`),
  typed episodic entries (`event` / `goal` / `preference` / `milestone`) and
  per-profile summary storage.

## [1.10.0] - 2026-12-22

### Added

- First-run experience focused on the embedded llama.cpp provider: fresh
  configs default to `llama_cpp` (falling back to Ollama when the build omits
  the runtime), and the one-screen setup wizard downloads the curated GGUF in
  one click with progress, cancellation and GGUF header validation. The
  wizard no longer forces an app restart.
- Dynamic provider settings shared by Settings and the setup wizard: fields
  shown per provider, per-provider drafts, syntax/live validation of
  endpoints, API keys and models, model discovery (`/v1/models`, Ollama list
  and local GGUF scan), connection status and an effective-model panel for the
  currently active provider.
- Provider runtime with hot swapping: switching provider, model, endpoint,
  temperature, context or API key applies live; in-flight requests finish on
  the previous provider and it is closed when its last call ends. Failed
  activation keeps the previous provider and restores the configuration.
- Active provider surfaced safely in the status bar (model/endpoint/temperature/
  context/status, never secrets), About dialog, Settings, CLI banner and debug
  logs. Effective model is derived from the active provider (for llama.cpp the
  GGUF filename rather than the stale `llm.model`).
- Prompt dumps now include provider, effective model, sanitized endpoint,
  temperature, context length, message count and approximate prompt size.
- Real CLI flags `--debug` (verbose logs + prompt dumps) and `--verbose`
  (DEBUG console logs), applied only to the current run and never persisted.
- `llm.temperature` (default `0.8`; explicit `null` means provider default) and
  `llm.ollama.num_ctx` (default `null` = Auto). The configured timeout and
  temperature are now actually passed to Ollama, OpenAI-compatible and
  llama.cpp providers.
- `--debug` / `/debug` / Settings prompt-debug controls share runtime overrides
  so session flags do not leak into `config.yaml`.

### Changed

- `ProviderSettingsWidget` replaces the static provider block in Settings; the
  wizard embeds the same network-provider form.
- `ProviderRuntime` is the provider passed to `ConversationEngine` and
  `EpisodicSummarizer`, so consumers do not hold a stale provider instance.
- Downloaded models are rejected if the resulting file lacks a valid GGUF
  header; corrupt existing files are reported instead of reused.
- README and local technical spec updated for the new defaults, flags and
  provider architecture.

### Tests

- New coverage for provider runtime swaps/in-flight requests, validation and
  discovery clients, dynamic provider widget, single-screen wizard and hot
  swap/rollback, CLI flags and non-persistence, prompt-dump metadata, and GGUF
  validation. Full suite: 1649 passed, 1 skipped.

## [1.9.1] - 2026-12-22

### Fixed

- Episodic-memory suggestions delivered in chat are now recorded in
  `episodic_log` with `source='suggestion'` (SQLite only, importance `0.0`,
  `chroma_id=None`), so `has_recent_suggestion()` no longer repeats the same
  suggestion.
- Memory toggles from the `memory` config section are honoured at runtime
  (all default to `True`): `short_term_enabled=False` stops accumulating and
  delivering chat history, `medium_term_enabled=False` or `include_notes=False`
  skips semantic note search, and `long_term_enabled=False` omits episodic and
  long-term memories from the prompt.
- `_initialize` no longer starts the event monitor, reminder checker or
  proactive random timer before their delivery callbacks are wired.
  `_start_background_monitors(deps)` starts them, and `run_cli` /
  `_on_init_complete` register the callbacks (and the overlay in GUI mode)
  first.

### Changed

- `logs.level` is applied live to the console handler through
  `apply_log_level()` (the root logger and file handler stay at DEBUG).
  `DEBUG`, `INFO`, `WARNING` and `ERROR` are case-insensitive, an invalid value
  falls back to `INFO` with a warning, and the level is applied at startup and
  when saving Settings.
- Personality packs (directory, ZIP and legacy YAML) validate
  `min_tomodesk_version` against `src.__version__`: absent or empty allows
  loading, a valid higher version is rejected with a warning, and a malformed
  value warns and allows loading.

### Tests

- Regression coverage for the logged suggestion, the runtime memory toggles,
  hot-applied `logs.level`, pack `min_tomodesk_version` validation and the
  background-monitor startup order. Suite grows from 1537 passed / 1 skipped
  to 1572 passed / 1 skipped.

## [1.9.0] - 2026-12-22

### Added

- Custom window-sitting animations through three new `VisualIntent` values
  that sprite packs can map in `intent_map`: `SITTING_MOVE` (persistent while
  the character travels), `SITTING_LANDED` (one-shot when it lands on a window)
  and `SITTING_FALLBACK` (one-shot when it lands on the fallback spot, including
  `fixed_spot`). Packs that do not map them keep the previous behaviour, and no
  event fires while sitting is disabled, suppressed by focus/DND, during the
  drag pause, or when the position does not change.
- A system-event layer in `VisualStateResolver` (priority agent > system event
  > context > idle) with `set_system_intent`, `trigger_system_intent`,
  `clear_system_intent`, `system_intent` and `system_is_once`; `SpriteManager`
  exposes `start_system_intent`, `trigger_system_intent` and
  `clear_system_intent`, gated by `AnimationController.supports_intent()`, and
  clears one-shot events when their clip ends or when an agent intent covers
  them.
- `PlatformAdapter.get_taskbar_geometry(hwnd=None)` with a native Windows
  implementation that locates the primary (`Shell_TrayWnd`) and secondary
  (`Shell_SecondaryTrayWnd`) taskbars and returns the rect on the requested
  window's monitor; `NullAdapter` returns `None`.

### Changed

- `WindowManager.get_taskbar_geometry(hwnd)` prefers the native taskbar rect,
  places the character on a 5 px strip on the taskbar's edge when auto-hide is
  on, and only then falls back to title search and the bottom-screen strip.
- Window-sitting in `mouse_window` mode excludes the companion overlay's own
  HWND, and `closest_window` honours the max/min behaviours through the same
  state filter. Minimized windows query the taskbar of their own monitor.

### Fixed

- Taskbar auto-hide detection tests the `ABM_GETSTATE` result as a bitmask
  instead of comparing it for equality, so it is right when multiple state bits
  are set.
- Pausing window-sitting while dragging invalidates the cached position and
  animation timers are token-checked, so releasing the drag re-sits the
  character and stale timers from earlier drags no longer resume it early.
- Privacy: with `privacy.monitor_active_window` disabled, `SystemMonitor` no
  longer reads the active window title at all.
- `GetLastInputInfo` idle time masks both tick values to 32 bits, avoiding
  clock-wrap artifacts.
- The shell taskbar button refresh in `force_taskbar_entry` checks
  `SetWindowLongW` errors and calls `SetWindowPos(SWP_FRAMECHANGED)` so the
  button actually updates.

### Tests

- Regression coverage for the autohide bitmask, drag resume, privacy gate,
  native taskbar geometry and cursor exclusion, max/min behaviours, 32-bit idle
  wrap, taskbar button refresh, system intents and window-sitting animations.
  Suite grows from 1453 passed / 1 skipped to 1537 passed / 1 skipped.

### Dependencies

- Pin `tokenizers==0.22.2` because 1.0.0 removed
  `Tokenizer.enable_truncation()`, which chromadb 0.5.20 still calls in `add`
  and `query`.

## [1.8.1] - 2026-10-16

### Fixed

- The speech-bubble tail points at the character again. It was hardcoded to the
  horizontal centre of the bubble (`cx = w / 2`) and never received the
  character's position, so once the overlay clamped the bubble to the screen
  edge the tail aimed at empty space. The overlay now passes the character's x
  to `SpeechBubble.set_tail_target()`, and the tail clamps to the safe body of
  the bubble so its tip never lands on a rounded corner; away from the edges it
  stays centred.

### Tests

- New coverage for the tail: centring by default, clamping to both ends, a
  bubble narrower than the tail, the vertex of the painted `QPainterPath`, and
  the overlay's clamped and unclamped cases.

## [1.8.0] - 2026-10-15

### Added

- Chat messages carry their time in the bubble tooltip and get a separator when
  the calendar day changes, and an animated "typing" bubble appears while the
  reply is pending.
- The main window remembers its size and position between sessions.
- Settings search matches the visible row label and language-neutral aliases
  (`timeout`, `endpoint`, `n_ctx`, `chroma`), so a UI translated into Spanish
  can still be searched with the English term.
- Twenty Settings controls that explained nothing now carry a tooltip.
- The notes, reminders, memories and privacy dialogs can be driven with the
  keyboard: chained `setTabOrder`, clickable labels and accessible names.
- The episodic-memory dialog is a list plus a read panel showing stars, source,
  a locale-formatted timestamp, the full summary and an empty state.
- Optional status-bar icons behind `ui.status_icons` (off by default), with the
  emoji map isolated in `src/gui/styles/icons.py`.
- `src/gui/utils.py::confirm()`, a shared confirmation dialog that returns
  `False` instead of raising when it cannot be built.
- A test enforces `docs/Design.md` §5.1: no hex color literals outside
  `styles.py`.

### Changed

- `styles.py` owns the chat and bubble sheets (`chat_frame_qss`,
  `chat_bubble_frame_qss`, `chat_bubble_label_qss`, `bubble_style_recipe`,
  `bubble_input_palette`, `sprite_preview_qss`), so the widgets consume tokens
  instead of building their own colors; the unquoted `font-family` that kept Qt
  from resolving Segoe UI is fixed.
- Button hierarchy follows `docs/Design.md`: the `QPushButton#primary` rule is
  gone, each dialog has one primary button, destructive actions use `danger`
  and utility actions use `flat`.
- Settings combos show translated labels and keep the raw config value in
  `currentData`, so an unknown value falls back to the first entry.
- The inline bubble input matches `docs/Design.md` §3.3 (2.5px border, 8px
  radius, 5px 10px padding, weight 600) and system chat messages are back to
  11px.
- Chat text is selectable, and the overlay bubble forwards the wheel to its
  scrollbar and Ctrl+C to the clipboard.
- The main window is centered only on its first show, and bubble style, overlay
  opacity and default position apply live from Settings instead of only at
  startup.

### Fixed

- Chat autoscroll read a stale scrollbar maximum, so once the history
  overflowed a new message stayed out of view.
- The overlay stole the focus of the application the user was typing in and
  swallowed clicks in its transparent margin. Its hit area now follows the
  sprite rectangle (press, move, release, double-click and wheel ignore events
  outside it) and `WA_ShowWithoutActivating` / `WindowDoesNotAcceptFocus` keep
  it from taking focus, which also stops the accidental wheel zoom.
- Settings silently lost pending changes: the search box marked the dialog dirty
  and "Cancel" discarded nothing without asking, and the language was applied
  before the LLM endpoint was validated.
- Long content was unreachable: the note editor was capped at 100px and the
  overlay bubble clipped at 150px behind `WA_TransparentForMouseEvents`.
- Saving after "New" in the notes dialog overwrote the previous note, because
  `clearSelection()` does not move the current row; and closing that dialog with
  the X asked to discard twice, because `QDialog.closeEvent()` calls `reject()`.
- The destructive buttons of the notes, reminders and memories dialogs were
  always enabled while their handlers returned silently; they now enable only
  when they can act and explain what they need in a tooltip (same for Save with
  an empty title).
- The memories dialog crashed on a malformed `importance_score` and showed one
  70-character line per memory with no way to read the rest.
- The reminder dialog now adds with Enter, confirms before cancelling and
  tolerates a missing or non-string trigger time; its list is connected to
  selection changes.
- The setup wizard and the privacy dialog are centered, honor the configured
  theme, create a taskbar entry, and the remaining hardcoded strings go through
  i18n; the input placeholder no longer promises Ctrl+Enter.
- A phase-1 test asserted an exact pixel under `offscreen` and depended on font
  metrics that plugin does not load, which would have failed Linux CI; it now
  compares against the same formula as the code, with a tolerance derived from
  the real window frame.

### Tests

- The suite grows from 852 to 1453 tests. The notes, reminders and memories
  dialogs go from a couple of tests each to full coverage, and new tests cover
  the style sheets, the button hierarchy, keyboard order and accessibility,
  settings search and tooltips, the overlay hit area and the i18n catalogs.

### Documentation

- `docs/TECHNICAL_SPEC.md` §11 describes the overlay, bubble, chat, main window,
  small dialogs and Settings as they now behave; `docs/Design.md` gains the
  button hierarchy (§2.1.1), the §3.3.1 colors and the optional status icons
  (§5.5); `AGENTS.md` records the status-bar emoji exception.

## [1.7.1] - 2026-10-11

### Fixed

- The packaged app icon is drawn geometrically instead of with a system font.
  The release job runs `generate_icon.py` with `QT_QPA_PLATFORM=offscreen`,
  where Qt loads no fonts at all, so `drawText("T")` painted a missing-glyph
  box: shortcuts, the taskbar and the installer all showed a broken icon.
- The Windows executable carries its `RT_VERSION` resource again, so its file
  properties no longer read as unknown.
- `data/comments_en.yaml` and `data/comments_es.yaml` travel in the bundle, so
  a packaged install has ambient comments instead of an empty set.

### Changed

- The release build includes the embedded llama.cpp provider by default. It
  used to sit behind an opt-in flag that CI never passed, so the published
  binary offered local AI and then failed to load the model it had just
  downloaded. `build_windows.ps1 -Standard` and `build_unix.sh --standard`
  build the light variant on purpose, and `tomodesk.spec` aborts the build when
  the provider is required but missing.
- The first-run wizard and Settings no longer offer the local model when the
  binary cannot run it: the wizard disables "Local AI", the download button is
  greyed out, and `/model download` explains why instead of fetching ~800 MB.
- Messages about the missing local engine no longer tell users of a packaged
  build to run `pip install`.

## [1.7.0] - 2026-10-11

### Added

- Flat and round speech-bubble styles, implemented as visual recipes and
  selectable in Settings; unknown or stale values fall back to the dark style.
- Settings failures are surfaced with a message box instead of failing
  silently.
- `DatabaseManager.vacuum()` and `ChromaManager.clear_collection()` /
  `clear_all_collections()` to back the memory maintenance actions.
- Mood names are translated in the status-bar tooltip and in `/mood`.

### Fixed

- Secrets are redacted everywhere again: `SensitiveDataFilter` moved from the
  root logger to the file and console handlers, because records propagated
  from child loggers were bypassing it and writing API keys and tokens
  unredacted to `data/logs/tomodesk.log` and to the console.
- Short-term memory is guarded by a lock; appends from the GUI thread and the
  overlay chat workers could drop messages or hand out a torn snapshot.
- Five Settings actions that called missing methods now work: clear all
  memories, vacuum database, reindex notes, play tutorial and reset hints.
- The proactive monitors start after their callbacks are wired. They used to
  start before, so triggers were dropped silently and due reminders were
  deactivated without ever being shown.
- An error during initialization now shows a fatal dialog instead of leaving
  the splash on screen forever.
- The configured theme is applied at startup, so a dark-theme user no longer
  saw a light window until Settings re-applied it.
- Choosing the flat or round bubble style no longer raises `ValueError` at
  startup and leaves the splash hanging.
- `i18n.t()` honors its `default=` fallback again (ten call sites passed it),
  and the two keys the UI referenced but that were missing were added, so a
  raw key name is no longer shown in the bubble.
- Aborting a model download cancels it even when the worker was already
  deleted (`RuntimeError`).

### Changed

- Screen geometry moved into the `PlatformAdapter` contract
  (`primary_screen_geometry`, `screen_geometry_for_point`, reported by the new
  `screen_geometry` capability) and is implemented with the Win32 monitor
  APIs, so `WindowManager` no longer needs Qt.
- `src/__init__.py` exports only `__version__` and `main.py` builds its init
  worker through a factory, so CLI mode (`python main.py`) now runs on a
  machine without a GUI stack.
- Heavy dependencies (`ollama`, `chromadb`, `psutil`, `yaml`) are imported
  lazily inside the functions that use them.
- Shutdown flags moved out of the deps dict into a dedicated `_ShutdownState`,
  so they are no longer splatted into `MainWindow`.
- 42 unused translation keys removed from the locale files after verifying
  zero references.

### Performance

- `music_detected`, `coding_detected`, `late_night` and `system_resources`
  fire on state transitions instead of on every 2 s poll, with a cooldown for
  resources and word-boundary keyword matching, so "Unicode" or "cmdline" no
  longer count as coding.

### Tests

- The design system gained coverage (`tests/test_styles.py`): token parity
  between themes, the dark sheet really using the dark palette, and every
  generated sheet accepted by Qt.
- 24 tests that ran real work but asserted nothing now check deterministic
  invariants; `test_i18n.py` derives the version and the locale path from the
  project instead of pinning them.
- New concurrency tests for short-term memory, plus coverage for the platform
  geometry, the reminder checker, shutdown state, event throttling and the
  repaired settings actions.

### Documentation

- `AGENTS.md`, `docs/TECHNICAL_SPEC.md`, `README.md`, `docs/VISION.md` and
  `ROADMAP.md` aligned with the code (version, test count, package trees,
  removal of audio reactivity).
- The roadmap gained a v1.6.0 entry, themed `Planned` sections with target
  tiers, and an audit of every planned item against the code.

## [1.6.0] - 2026-09-22

### Added

- Platform abstraction layer `src/platform/`: `PlatformAdapter` contract with
  `WindowsAdapter` (pygetwindow + ctypes) and a degraded `NullAdapter` for
  other platforms, selected by a thread-safe `get_platform()` factory.
  `PlatformCapabilities` reports which desktop integrations are available.
- Settings → Advanced shows an `advanced_platform` group listing unavailable
  capabilities (EN/ES) and disables window-sitting and active-window privacy
  controls when window enumeration is unsupported.

### Changed

- `WindowManager` is now a Qt-aware facade over the platform adapter; its
  public dict contract and `window_sitting.py` behavior are unchanged.
- `SystemMonitor` reads idle time and the active window through the adapter
  (`None` title maps to the `"Unknown"` sentinel).
- The taskbar-entry helper duplicated across four dialogs moved to
  `src/gui/utils.py` and delegates to the adapter.
- `_restart_command()` gets its `creationflags` from the adapter.

### Fixed

- Opening the logs folder from Settings crashed on non-Windows platforms
  (`os.startfile` had no platform guard); it now uses `adapter.open_path()`.

## [1.5.0] - 2026-09-17

### Added

- Window-sitting now supports four real target modes: `active_window`,
  `mouse_window`, `closest_window` (nearest window by edge distance) and
  `fixed_spot`. The legacy `desktop` value is migrated to `fixed_spot`.
- Settings expose the four targets, four fallback corners
  (`bottom-right`, `bottom-left`, `top-right`, `top-left`) and the
  maximized/minimized behavior combos, with English and Spanish strings.
- `window_sitting` defaults added to the nested-config migration so older
  `config.yaml` files pick up the new keys.
- Single-instance guard: `main.py` takes an exclusive PID lock before creating
  the GUI, reclaims stale locks from crashed processes, and releases it before
  spawning a restart.

### Changed

- Window-sitting is re-read from the live config on every tick, and the
  Settings dialog pushes its changes to the running controller, so
  `target`, `fallback_position`, `transition_speed`, `enabled` and the
  max/min behaviors apply without restarting.
- The sitting poll interval is now 500 ms.
- The overlay always creates the sitting controller, so enabling or disabling
  it from Settings works at runtime.
- `WindowManager` reports `maximized`/`minimized` state and the native window
  handle (`hwnd`) for each window.
- `maximized_behavior` / `minimized_behavior` are defined as `0` = ignore the
  window (use the fallback) and `1` = adjust (clamp to the screen edge / sit on
  the taskbar). Both are commented in `config.example.yaml`.

### Fixed

- Window-sitting could oscillate between a target and the fallback because the
  overlay matched its own window by geometry. Own-window detection now uses the
  native HWND and returns a `SELF_TARGET` sentinel that keeps the character in
  place instead of jumping to the fallback.
- Tiny (1x1) windows and off-screen/minimized shell windows (`-32000`) are
  filtered out so they cannot be picked as targets.
- Multi-monitor with offset (non-rectangular) layouts no longer places the
  character in an off-screen gap: positions are clamped to the screen that owns
  the target.
- When a present window is ignored (for example a maximized Chrome window with
  `maximized_behavior=0`) the fallback is anchored to that window's screen, so
  the character still follows it across monitors.
- Focus and Do Not Disturb now suspend window-sitting from the menu, the tray,
  Settings and the `/proactive` command. The DND checkbox is no longer
  inverted and the value is no longer clobbered when the dialog closes.
- Settings for window-sitting are no longer delayed until the app restarts.

## [1.4.1] - 2026-09-11

### Fixed

- Closing the setup wizard after a background worker finished no longer raises
  `RuntimeError: _SizeWorker already deleted`. Workers now clear their
  reference on the `finished` signal instead of being deleted via
  `deleteLater`, so `_detach_workers` skips them safely.
- The setup wizard translation helper now forwards placeholders to `i18n.t`,
  removing the spurious "Missing placeholder ... in translation" error logs and
  the redundant outer `str.format` call for the `local_model`, `local_size`,
  `downloading_percent`, and `download_error` strings.

## [1.4.0] - 2026-09-10

### Added

- First-run setup wizard (`SetupWizard`) shown on the first launch, gated by
  the `setup.completed` flag. It lets the user choose between a local AI
  (llama.cpp), an external API, or postpone the decision.
- Local option displays the recommended GGUF model, queries its remote size
  via HTTP `HEAD`, and downloads it with a progress bar and cancellation.
- External API option validates the endpoint and model, and stores the API key
  in the OS keyring.
- Accepting the wizard persists the choice to `config.yaml` and restarts the
  app when the provider changed, so the LLM provider is rebuilt cleanly.
- Download layer gains `should_cancel` / `DownloadCancelled` and
  `remote_content_length` helpers.
- Build scripts (`build_windows.ps1`, `build_unix.sh`) accept `-Full` / `--full`
  to bundle the `llama-cpp-python` runtime (the model itself is not bundled due
  to the Llama Community License).
- `QLabel#error` style token for validation feedback.
- `setup` translations in English and Spanish locales.

### Fixed

- Window icon no longer shows as a generic square in development mode by
  falling back to `build/assets/tomodesk.png` when the PNG is not found at the
  project root.
- Settings sidebar navigation width test is now stable across platform font
  metrics by asserting against the design clamp.

### Changed

- `config.py` adds `setup.completed` defaults and the `is_setup_completed()`
  helper.
- `main.py` shows the setup wizard before creating the windows.

[1.6.0]: https://github.com/HaroldESC/TomoDesk/releases/tag/v1.6.0
[1.7.0]: https://github.com/HaroldESC/TomoDesk/releases/tag/v1.7.0
[1.7.1]: https://github.com/HaroldESC/TomoDesk/releases/tag/v1.7.1
[1.8.0]: https://github.com/HaroldESC/TomoDesk/releases/tag/v1.8.0
[1.8.1]: https://github.com/HaroldESC/TomoDesk/releases/tag/v1.8.1
[1.9.0]: https://github.com/HaroldESC/TomoDesk/releases/tag/v1.9.0
[1.9.1]: https://github.com/HaroldESC/TomoDesk/releases/tag/v1.9.1
[1.10.0]: https://github.com/HaroldESC/TomoDesk/releases/tag/v1.10.0
