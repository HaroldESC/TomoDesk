# Roadmap

TomoDesk follows [Semantic Versioning](https://semver.org/). This document
tracks what has shipped and what is planned. Shipped details live in
[`CHANGELOG.md`](CHANGELOG.md).

The `Planned` section is organized by theme; every item carries an orientative
target tier, not a hard commitment:

| Tier | Meaning |
|---|---|
| **Next** | Targeted for the next minor releases (`v1.12.x`). |
| **Later** | `v1.13.x` onward, after the next tier lands. |
| **Major** | `v2.0.0`-class architectural or breaking work. |
| **Backlog** | Unscheduled; valuable but needs scoping. |
| **Ongoing** | Continuous work, no target version. |

## Released

### v1.12.0

- Per-profile preferences (`about`, `interests`, `communication`) editable in
  the profile dialog, stored per explicit profile id and injected into chat and
  proactive prompts as `[User preferences]` only when non-empty.
- Revised relationship model: stages (`new` / `warming` / `close` / `trusted`),
  diminishing closeness gains, negative feedback and explicit ignore reduce
  closeness at any level, configurable decay (0.02/day while the app is open)
  floored at `personality.initial_closeness`, `goal_completed` state event, and
  stage progress shown in the profile dialog and `/mood`.
- Session goals via `/goal list|add|done|drop` on episodic entries with
  `status` / `closed_at` migration and Chroma metadata sync; active goals are
  injected as `[Active Goals]`, closed goals are excluded from proactive recall
  and only active goals receive the proactive boost.
- Traceable proactive policy: named decisions and debug traces, Focus/DND
  precedence over `session_start`, typing detection (`InputActivityTracker`),
  recent-conversation quiet window, configurable idle and prolonged-context
  thresholds, `app_focus_prolonged` trigger with canned phrases, human-readable
  trigger descriptions for the LLM and `/proactive` status with the last
  decision.

### v1.11.0

- Local switchable user profiles in SQLite with isolated notes, reminders,
  interaction logs, episodic and long-term memories, context rules and full
  emotional state; existing data migrates to the `default` profile. Profile
  menu/dialog with identity fields, relationship summary, safe switching and
  deletion of inactive profiles.
- Full five-variable emotional state persistence with throttled autosave and
  explicit save on shutdown/profile switch; restoring a profile applies no
  decay for the time the app was closed.
- Memory policy controls in Settings (short/medium/long-term toggles, notes and
  context-rule toggles, thresholds, optional session summaries) plus a
  per-profile context-rule editor whose rules are filtered by active window app
  and injected into the prompt context.
- Deterministic episodic recall ranking (semantic similarity, importance and
  recency, with deduplication and stable tie-breaking). Proactive comments use
  an asynchronous single-flight LLM path grounded in recalled memories, with
  canned fallback and stale results discarded after a profile switch or
  disabling.
- Optional session-end episodic summaries and typed episodic entries (`event`,
  `goal`, `preference`, `milestone`) stored per profile.

### v1.10.0

- Embedded llama.cpp is the default on fresh installs; the one-screen first-run
  wizard downloads the curated GGUF in one click without restarting.
- Setup wizard mode options are clickable cards with a Recommended pill and a
  collapsible Advanced options section; external providers start on
  OpenAI-compatible.
- Dynamic provider settings with endpoint/model validation, model discovery,
  effective-model display and per-provider drafts.
- Active provider shown safely in UI/CLI/debug; provider changes apply live
  through `ProviderRuntime` with rollback on failure.
- Prompt dumps include provider, temperature, context length and prompt size;
  real `--debug` and `--verbose` session flags added.
- Explicit `llm.temperature` default (`0.8`, with `null` for provider default),
  real timeout plumbing and optional Ollama `num_ctx`.

### v1.9.1

- Episodic suggestions delivered in chat are logged as `source='suggestion'` so
  they are not repeated by `has_recent_suggestion()`.
- Runtime memory toggles (`short_term_enabled`, `medium_term_enabled`,
  `include_notes`, `long_term_enabled`) are honoured.
- `logs.level` is applied live to the console handler and from Settings.
- Personality packs validate `min_tomodesk_version` against the app version.
- Background monitors and the proactive timer start only after their callbacks
  (and the GUI overlay) are wired.

### v1.9.0

- Custom window-sitting animations: sprite packs can map `SITTING_MOVE`,
  `SITTING_LANDED` and `SITTING_FALLBACK` in `intent_map`, routed through a
  system-event layer in `VisualStateResolver` (below agent intents) with a
  one-shot lifecycle managed by `SpriteManager`.
- Native taskbar geometry in the platform adapter (primary and secondary
  taskbars, on the target window's monitor, any edge) and auto-hide strips on
  the taskbar's actual edge.
- Window-sitting fixes: the overlay is excluded from `mouse_window` targeting,
  `closest_window` honours max/min behaviours, drags re-sit the character and
  stale timers are ignored.
- Fixed taskbar auto-hide detection (bitmask), active-window title reads when
  privacy monitoring is disabled, 32-bit idle-time wrap and shell taskbar
  button refresh.
- Pinned `tokenizers==0.22.2` to keep chromadb 0.5.20 compatible.

### v1.8.1

- The speech-bubble tail points at the character. It was hardcoded to the
  horizontal centre of the bubble and never received the character's position,
  so near a screen edge the overlay's clamp left the tail aiming at empty
  space; the overlay now passes the character's x and the tip clamps to the
  safe body of the bubble.

### v1.8.0

- UI overhaul of the four small dialogs, the chat, the overlay and Settings.
  The episodic-memory dialog became a list plus read panel, the note editor lost
  its 100px cap and its silent data loss (Save after "New" overwrote the previous
  note), and the destructive buttons of all three dialogs enable only when they
  can act and explain why in a tooltip.
- Chat: message time in the bubble tooltip, day separators, an animated typing
  bubble, selectable text and a fixed follow-to-bottom autoscroll.
- The overlay no longer steals focus or swallows clicks in its transparent
  margin (its hit area follows the sprite), and the main window remembers its
  geometry between sessions.
- Visual layer aligned with `docs/Design.md`: the chat and bubble sheets moved
  into `styles.py`, an explicit button hierarchy (`danger`, `flat`, one primary
  per dialog), the §3.3 inline-input geometry, optional status-bar icons
  (`ui.status_icons`, off by default) isolated in `src/gui/styles/icons.py`, and
  a test that fails on any hex literal outside `styles.py`.
- Settings search matches the visible labels and technical aliases, twenty
  controls gained tooltips, and the small dialogs are keyboard-navigable.

### v1.7.1

- Fixed the packaged app icon: the "T" is now drawn geometrically instead of
  with a system font, because the release job runs `generate_icon.py` with
  `QT_QPA_PLATFORM=offscreen`, where Qt loads no fonts and `drawText` painted a
  missing-glyph box on every shortcut, the taskbar and the installer.
- The release build ships the embedded `llama-cpp-python` runtime by default
  and aborts the build if it is missing; `-Standard` / `--standard` build the
  light variant on purpose.
- The first-run wizard and Settings hide the local model when the binary cannot
  run it, and `/model download` explains why instead of fetching ~800 MB.
- Restored the exe's `RT_VERSION` resource and bundled
  `data/comments_{en,es}.yaml`, which the packaged app was missing.

### v1.7.0

- CLI mode without a GUI stack: `src/__init__.py` exports only `__version__`,
  `main.py` builds its init worker through a factory, and heavy dependencies
  (`ollama`, `chromadb`, `psutil`, `yaml`) are imported lazily, so
  `python main.py` runs on a machine without PySide6.
- Screen geometry moved into the `PlatformAdapter` contract
  (`primary_screen_geometry`, `screen_geometry_for_point`), removing the last
  `QGuiApplication` from `WindowManager`.
- Fixed secret redaction: `SensitiveDataFilter` attaches to the file and
  console handlers instead of the root logger, so API keys and tokens emitted
  by child loggers are redacted again.
- Startup path fixed: the proactive monitors start after their callbacks are
  wired (triggers were dropped and due reminders were deactivated unseen),
  initialization errors surface instead of hanging the splash, the configured
  theme applies immediately, and the flat/round bubble styles no longer raise
  at startup.
- Five Settings actions that called missing methods now work (clear all
  memories, vacuum database, reindex notes, play tutorial, reset hints) and
  report their failures.
- Short-term memory is lock-guarded, and `music_detected`, `coding_detected`,
  `late_night` and `system_resources` fire on state transitions with a
  cooldown instead of on every 2 s poll.
- i18n: `t()` honors `default=`, two missing keys were added, the mood tooltip
  and `/mood` are translated, and 42 unused keys were dropped.

### v1.6.0

- Platform abstraction layer `src/platform/`: a `PlatformAdapter` contract with
  a `WindowsAdapter` (pygetwindow + ctypes) and a degraded `NullAdapter` for
  other platforms, selected by a thread-safe factory. `PlatformCapabilities`
  reports which desktop integrations are available.
- Settings → Advanced lists unavailable capabilities and disables window-sitting
  and active-window privacy controls when window enumeration is unsupported.
- `WindowManager` became a Qt-aware facade over the adapter; `SystemMonitor`,
  the shared taskbar-entry helper and restart flags now go through it.
- Fixed opening the logs folder from Settings on non-Windows platforms.

### v1.5.0

- Window-sitting overhaul: four target modes (`active_window`, `mouse_window`,
  `closest_window`, `fixed_spot`), HWND-based own-window exclusion, shell-noise
  filtering, per-screen clamping for offset multi-monitor layouts and fallback
  anchored to the target's screen.
- Window-sitting settings (target, fallback, transition speed, max/min
  behavior) apply live without restarting, with new Settings controls and
  EN/ES strings.
- Focus and Do Not Disturb now suspend window-sitting (inverted DND checkbox
  fixed).
- Single-instance guard so two GUIs cannot share SQLite, logs and config.

### v1.4.1

- Fix `RuntimeError` when closing the setup wizard after a background worker
  finished, and stop logging missing-placeholder errors for wizard
  translations. See `CHANGELOG.md` for details.

### v1.4.0

- First-run setup wizard (`SetupWizard`) to choose between local AI
  (llama.cpp), an external API, or postpone.
- Local option displays the recommended GGUF model, probes its remote size and
  downloads it with progress and cancellation; the external option validates
  the endpoint/model and stores the API key in the OS keyring.
- `-Full` / `--full` build variants that bundle the `llama-cpp-python` runtime
  (now the default; `-Standard` / `--standard` opt out).

### v1.3.0

- Window icon falls back to `build/assets/tomodesk.png` in development mode
  instead of showing a generic square.
- Settings sidebar navigation-width test made stable across platform font
  metrics.
- Debug mode dumps the exact prompt sent to the model (chat and proactive) to
  the log, gated by `logs.debug_prompts` and toggleable with `/debug on|off`
  or from Settings → Advanced → Logs.

### v1.2.0

- Character name is defined by the active personality pack, with a
  `resolve_pack()` helper for legacy/misaligned configs.
- Unified Tomo/TomoDesk identity: default character name is "Tomo" and the
  About dialog reads the real version dynamically.

### v1.1.0

- Packaging and distribution: PyInstaller one-dir builds with Inno Setup
  (Windows) and AppImage (Linux), plus a tag-triggered release job in CI.
- Settings redesigned with sidebar navigation, grouped pages and a search field
  that filters pages and groups.
- Sprite animation engine reworked around visual intents: explicit
  `{from}_to_{to}` transitions, timed overlays (blink, bob) and emotion
  variants conditioned on the emotional state.
- Embedded llama.cpp provider (`llama-cpp-python`, optional) with on-demand
  GGUF model download from HuggingFace.
- SemVer versioning centralized in `src/__init__.py` and a `bump_version.py`
  script.
- Windows build fixes (restart action, tray notifications, console flash) and
  Windows-aware `auto` language detection.

### v1.0.0

- Conversational AI with local LLMs (Ollama / OpenAI-compatible: LM Studio, vLLM, Jan)
- Multi-level memory: short-term, mid-term (SQLite), long-term and episodic (ChromaDB)
- OS event monitoring (active window, idle time, CPU/RAM) and proactive comments
- Emotional state system (happiness, energy, curiosity, closeness, connection)
- Animated 2D character overlay with speech bubbles, sprite animations, and window-sitting
- Personality packs (ZIP/directory) and default character pack
- Notes, reminders, and semantic search
- System tray integration and bilingual UI (EN/ES)
- Interactive tutorial with anchored contextual hints (drag, click,
  double-click, bubble, right-click), replayable from Settings → Advanced

## Planned

### AI providers and first-run experience

- Per-API tips and guidance in the provider page (rate limits, 429 behavior,
  role-play tuning) beyond the current validation and discovery feedback. —
  **Next**
- Keep Ollama as a recommended external local runtime ("bring your own") and
  review free/low-cost APIs (OpenRouter, Groq, Google AI Studio). — **Later**
- Review dual-model (small always-on + large on-demand) and hybrid/multimodal
  models, including image analysis. — **Later**

### Settings and interface

- Redesign Settings to reduce option saturation: progressive disclosure or an
  advanced mode, plus stronger grouping. Sidebar navigation and grouped pages
  shipped in v1.1.0, and v1.8.0 made the search match row labels and technical
  aliases; there is still no advanced toggle. — **Next**
- Add inline help beyond tooltips and a save indicator for automatic summaries.
  v1.8.0 added tooltips to twenty controls and made closing with pending changes
  ask for confirmation, but there is no save indicator and many controls are
  still unexplained. — **Next**
- Standardize the "loading" affordance (splash, setup, thinking bubble). The
  chat gained an animated typing bubble in v1.8.0; the splash and the setup
  wizard still use their own. — **Next**
- Expand Help: keyboard shortcuts, a simple initial tutorial and an optional
  advanced (companion-style) tutorial, plus a documentation link. The initial
  tutorial with anchored hints shipped in v1.0.0 and is replayable from
  Settings; the six existing shortcuts are documented nowhere and the About
  dialog links to no site. — **Later**
- Refactor large GUI modules for maintainability: `settings_dialog.py` (~2150
  lines), `overlay_window.py` (~750), `main_window.py` (~810) and
  `provider_settings.py` (~1300) each mix several unrelated concerns. —
  **Later**
- Improve the terminal/console experience and CLI feature parity. Commands
  (`/note`, `/remind`, `/memories`, `/proactive`, `/debug`, ...) are shared
  with the GUI, but the CLI cannot edit any setting and the REPL is a bare
  `input()` loop without history or completion. — **Later**
- Explore alternative frontends (phone, tablet, book, holographic panel). — **Backlog**

### Character, animation and avatars

- Optional emotion system with mood-driven expression changes tied to the
  response. The engine supports emotion-conditioned clip variants and the
  overlay re-syncs the mood on every visual-state change, but the mood only
  reacts to user keywords and OS events (never to the reply text), the bundled
  `default` pack declares no `variants`, and the system cannot be switched
  off. — **Next**
- Richer animation states/transitions and improved sprite tooling. Clip modes,
  explicit transitions, overlays and emotion variants shipped in v1.1.0, and
  custom window-sitting event intents shipped in v1.9.0; there is no sprite
  authoring or validation tool yet. — **Next**
- Eye/head tracking that follows the cursor, designed with future avatar
  systems in mind. A `LOOKING` intent exists in the catalog but nothing
  produces it and the sprite is painted without offsets. — **Later**
- Plan character movement/roaming across the desktop. Window-sitting is
  reactive (follows a target window); there is no autonomous roaming. — **Later**
- Pluggable avatars: expand 2D formats (Live2D, VRM) and add 3D support. — **Major**
- Create first-party base characters with their own lore/personality and
  matching sprites/models. The bundled `default` pack is a placeholder without
  lore, and personality packs and sprite packs remain independent systems with
  no character-to-sprite link. — **Later**
- Grow the personality-pack catalog. — **Backlog**

### Personality, sprite and context packs

- Redesign the personality, sprite and context pack systems as one documented,
  versioned ecosystem with a consistent manifest and tooling. All three are
  JSON-manifest based but remain three loaders with three validation paths
  (personality packs have no JSON Schema, sprite packs are directory-only) and
  two distribution models. — **Next**
- Expose sounds and emotion variants from inside personality packs. Sounds
  stay reserved: `discover_sounds()` lists the files but has no consumer and the
  project has no audio playback. Emotion variants exist in sprite packs only,
  not in personality packs. — **Later**
- Pack authoring tooling (validator, template, creator utility) and a public
  catalog. — **Later**
- Pack schema versioning and compatibility guarantees across app releases. The
  three formats only compare their `-v1` string for equality. — **Later**

### Memory, emotions and relationship

- Make emotions fully optional, including a no-AI mode for the companion. — **Later**

### Proactivity, triggers and environmental awareness

- Improve application detection and per-app comments by feeding the model a
  narrow, well-defined context (visible/taskbar apps, active window, session
  duration). The prompt already receives time of day, active window, idle
  seconds and CPU/RAM; window enumeration exists in the platform adapter but is
  only used by window-sitting. — **Next**
- Contextual reminders based on activity (long stretches in distracting apps,
  windows opened but unused for a long time) — optional. — **Later**
- Pattern-based proactive suggestions (for example, offering a routine you
  repeat at a given hour) — optional. — **Backlog**
- Daily goal tracking with emotional reactions from the character — optional. — **Backlog**
- Pomodoro-style visual timer where the character changes state per phase. — **Backlog**
- Friendly, non-technical system-resource alerts. The trigger exists with
  hardcoded thresholds (CPU > 80, RAM > 85), but two of the four phrases are
  raw percentages, the thresholds are not configurable and the strings live in
  the comments files instead of the locale catalogs. — **Backlog**

### Agent (harness, tools, permissions)

- Tool/function calling with a permissioned harness: planning, execution loops,
  monitoring, validation, error handling and retries. — **Major**
- Narrow desktop actions: search files by text or voice, open programs, other
  low-intrusion operations. — **Major**
- Feed the harness with conversation and preference memory. — **Major**
- Read/connect to other apps such as notes and calendars. — **Backlog**
- Improve API-based agent usage: model discovery, per-API guidance and a
  harness design inspired by established coding agents. — **Later**
- Plugin/scripting API for custom reactions, commands and desktop automation,
  building on the pack system. — **Later**
- Voice interaction (output, and optional voice cloning). — **Later**

### Integrations (MCP and external services)

- MCP integration as the primary path for external tools and data. — **Later**
- React to calendar events (for example, encouraging the user before a
  meeting). — **Backlog**
- Read and friendly-summarize notifications (for example, email). — **Backlog**

### Platform, packaging and distribution

- Native Linux compatibility: X11 first, document Wayland limitations and
  plan native window APIs later. Linux currently resolves to the degraded
  `NullAdapter`, so window-sitting and active-window features are disabled and
  the Wayland note is a single line in `docs/DISTRIBUTION.md`. — **Next**
- Windows code signing (e.g., Azure Trusted Signing). — **Later**
- Native Linux packaging: Fedora RPM via COPR and Flatpak on Flathub. — **Later**
- Keep CI green on Ubuntu and Windows with tag-driven releases. — **Ongoing**
- Keep the single binary + optional model asset model; keep the base binary
  lean. — **Ongoing**

### Documentation, onboarding and website

- Improve the README, in-app guides and instructions, keeping EN/ES in sync. — **Next**
- Decide the web strategy: a standalone site or a wiki in the repository,
  depending on the intended content. — **Later**
- Document local small/quantized models accurately and update the related
  wording. — **Later**

### Long-term / experimental

- Mini-games and a separate room environment, using billboard sprites as a
  first step. — **Backlog**
- Game integrations (for example, a Minecraft companion, Phase-style). — **Backlog**
- Broader model/renderer ecosystem and community content. — **Backlog**
