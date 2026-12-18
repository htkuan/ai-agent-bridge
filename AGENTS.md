# Agent Bridge — Developer Guide

## What is this project?

A modular bridge service connecting **chat platforms** (e.g. Slack) to **AI agents** (e.g. Claude Code). The architecture enforces a strict three-layer separation:

```
Platform Adapter  ←→  Bridge  ←→  Agent Controller
(session owner)       (router)    (purely invoked)
```

Each layer has one job and knows nothing about the others' internals.

## Architecture

### Three-layer design

| Layer | Responsibility | Example |
|-------|---------------|---------|
| **Platform Adapter** (`platforms/`) | Defines session semantics, manages per-session locking, renders agent events into platform-native messages | `SlackAdapter` — thread = session |
| **Bridge** (`bridge/`) | Pure routing: resolves session keys → session IDs, enforces global concurrency, forwards events. Also owns the shared contract (`events.py`, `protocols.py`) both other layers implement against | No platform or agent knowledge |
| **Agent Controller** (`agents/`) | Receives `(session_id, prompt, is_new, context)`, executes, yields `BridgeEvent`s | `ClaudeController` — spawns `claude -p` subprocess |

### Event model

All agent output flows through a generic event system. Platforms only consume these types:

| Event | Purpose |
|-------|---------|
| `Processing` | Slot acquired, agent starting |
| `TextDelta` | Incremental text chunk |
| `StatusUpdate` | Agent performing an action (tool use, etc.) |
| `UserQuestion` | Agent asking the user for input |
| `Completion` | Agent finished (includes cost, duration, error) |

Events are defined in `src/agent_bridge/bridge/events.py`. Agent-internal events (thinking, tool results) are translated within each agent module — never exposed to platforms.

### Protocols

- `AgentController` — `run(session_id, prompt, is_new, context, system_prompt) → AsyncIterator[BridgeEvent]`, plus `cleanup_session(session_id)` (releases per-session resources — worktrees, id mappings; the app's cleanup loop calls it on every controller for every purged session, so unknown ids must be cheap no-ops). The platform adapter builds `prompt` (already pre-tagged with sender identity if needed) and `system_prompt` (platform-flavored directives); the agent forwards them as-is. The agent must not interpret platform-specific keys out of `context`. `agents/base.py` provides `CliAgentController`, the reusable subprocess engine CLI-driven agents subclass (spawn → stream-parse → teardown, with the exactly-one-`Completion` guarantee).
- `PlatformAdapter` — `start()`, `stop()`, `cleanup()` (periodic housekeeping; returns entries removed — the app's cleanup loop calls it on every adapter). `platforms/base.py` provides `BasePlatformAdapter`, the reusable implementation skeleton adapters subclass
- `MessageRouter` — `handle_message(request: BridgeRequest) → AsyncIterator[BridgeEvent]`. The interface adapters send messages through; `Bridge` is the production implementation. Adapters depend on this protocol, not the concrete class, so tests can substitute fakes. `request.agent` selects a named controller registered with the bridge (`None` = the default: the configured `default_agent` name when set — resolved *before* the session lookup so sessions stick to the actual profile — otherwise the env-built default controller); the platform picks the name, the bridge resolves it — an unknown name is a single error `Completion` (`error_code="unknown_agent"`) before any shared state is touched. `BridgeRequest` lives in `bridge/request.py` (re-exported from `platforms/base.py`).

Defined in `src/agent_bridge/bridge/protocols.py`. New agents/platforms implement these.

### Pipeline and ports

`Bridge` is a thin shell over a **middleware pipeline** (`bridge/pipeline.py` + `bridge/middleware/`): `AgentResolution → Dedupe? → SessionResolution → Usage → Capacity → run_agent` (core). The stage order is **fixed in `Bridge.__init__`** because it encodes invariants (unknown agent touches no shared state; a duplicate mints no session; every failure flowing outward passes DedupeStage's `try/finally` and releases the claim; usage tracks at mint) — never make it configurable. Middleware contract: a short-circuit is exactly one `Completion` without calling `call_next`; forwarding never injects/swallows `Completion`s; cleanup goes in `try/finally` (abandoned streams run `GeneratorExit` through every stage).

What *is* swappable are the async **ports** in `protocols.py`, injected by `app.py`:

| Port | Built-in | Notes |
|------|----------|-------|
| `SessionStore` | `JsonSessionStore` (`bridge/stores.py`) | per-entry `get/put/delete/list_all`; mutations atomic-or-raise (`SessionStoreError`). `SessionManager` keeps all policy (TTL, agent affinity, orphans) and is **async** |
| `DedupeCache` | `PromptDedupeCache` (`bridge/dedupe.py`) | receives raw text, hands out an opaque `claim_token`; canonicalize/SimHash are implementation details |
| `CapacityLimiter` | `SemaphoreCapacityLimiter` (`bridge/capacity.py`) | `try_acquire() → CapacityLease \| None`, never queues; lease release is idempotent |

Each port has a contract suite in `tests/contracts/`; a new implementation joins by adding a fixture param. Full rationale: `docs/design/bridge-pipeline.md`.

### Session management

- Platform defines session key format (e.g. `slack:{channel}:{thread_ts}`)
- `SessionManager` maps session keys → UUIDs with TTL expiry
- Persisted to JSON file, auto-purges expired sessions
- Bridge resolves keys — it doesn't define what a "session" means
- Each resumable session records its `agent` name; a key re-arriving under a
  different agent (channel remapped to another profile) abandons the old session
  (a session created under one work_dir can't be resumed under another) and mints
  a fresh one — the orphaned id is drained via `purge_expired()` for cleanup

### Data flow

```
1. User message arrives at Platform Adapter
2. Adapter constructs session_key, acquires per-session lock
3. Adapter pre-processes its native event into a `BridgeRequest` (`text` pre-tagged with sender identity, `system_prompt` platform directives, `agent` the named profile the platform picked — the agent stays platform-agnostic) and calls `BasePlatformAdapter.process()`
4. process() → Bridge.handle_message(request) → the request travels inward through the pipeline stages:
   → AgentResolution: `request.agent` → controller (None = AGENT_BRIDGE_DEFAULT_AGENT's profile if set, else the env-built default; unknown name = error Completion, nothing touched)
   → Dedupe (when configured): duplicate = short-circuit Completion before any session is minted
   → SessionResolution: `resumable=True` → SessionManager key → (session_id, is_new), persisted via the SessionStore port; `resumable=False` → fresh ephemeral UUID, store untouched
   → Usage: marks the session trackable, decorates outbound Completions
   → Capacity: `limiter.try_acquire()` (reject if full — the reject flows out through Dedupe, releasing its claim)
   → Core: yields `Processing`, then AgentController.run(session_id, prompt, is_new, context, system_prompt)
5. Agent yields BridgeEvents
6. The base dispatches each event to the adapter's `on_*` hook, which renders it as a platform-native message
```

## Project structure

One package per layer. `agents/` and `platforms/` both depend on `bridge/`;
`bridge/` depends on neither — it holds the shared contract they plug into.
`server/` is shared HTTP infrastructure (not a platform) and imports none of
the layers: HTTP-based platforms own an `APIRouter` that `app.py` mounts onto
it. `app.py` is the only module that knows all the pieces.

## Conventions

### Code style

- **Ruff** enforces lint + format (config: `pyproject.toml` `[tool.ruff]`; the CI
  lint job and pre-commit hooks run the same checks). Before committing:
  `make format` (autofix in place); `make lint` is the non-mutating check CI runs
- Complexity is gated at C901 = 10 — no exemptions: the last `# noqa: C901`
  hotspots were refactored away. Decompose instead of suppressing.
- Suppress a rule only with a targeted `# noqa: <code>` plus a one-line reason
  (see the `assert`/S101 narrowing sites) — never blanket-disable in config.
- **Pyright strict** on `src/` (`make typecheck`). slack-bolt is untyped: its
  `Any`-ness is contained at the adapter boundary (params annotated `Any`;
  Unknown-type rules relaxed for the slack package only). Suppress only with
  targeted `# pyright: ignore[<rule>]` plus a reason.
- Dataclass collection fields parametrize the factory —
  `field(default_factory=list[str])`, not `field(default_factory=list)` —
  or pyright infers `list[Unknown]`.
- **No docstrings** on obvious methods. Only add comments where logic is non-obvious.
- **Frozen dataclasses** for config objects (`@dataclass(frozen=True)`)
- **Plain dataclasses** for events and internal state
- **`from __future__ import annotations`** at top of every module
- **Type aliases** use Python 3.12 `type X = ...` syntax
- **Pattern matching** (`match`/`case`) for event dispatch
- **Protocols** over ABC for interface contracts. Template-method base classes
  (e.g. `platforms/base.py`'s `BasePlatformAdapter`) are *implementation reuse*,
  not contracts — the Protocol stays the interface they structurally satisfy

### Naming

- Environment variables: `AGENT_BRIDGE_` prefix for all config
- Session keys: `{platform}:{scope}:{identifier}` (e.g. `slack:{channel}:{thread_ts}`)
- Config classes: `{Component}Config` with `from_env(env)` classmethod + `_validate()`
- Modules: lowercase, no underscores in package names

### Configuration

One component, one config class. Every component takes its config as the first
constructor argument — `Component(config, *collaborators)` — and reads nothing
from the environment itself.

```
AppConfig            (src/agent_bridge/config.py)  ← app.py builds the system from this alone
├── BridgeConfig     .session / .router / .dedupe  → SessionManager / Bridge / PromptDedupeCache
├── ClaudeConfig                                   → ClaudeController (the default agent)
├── claude_profiles  dict[str, ClaudeConfig]       → one named ClaudeController per profile
├── pi_profiles      dict[str, PiConfig]           → one named PiController per profile (no env-built default; names are one global namespace across all agent types)
├── codex_profiles   dict[str, CodexConfig]        → one named CodexController per profile (no env-built default, same namespace)
├── opencode_profiles dict[str, OpencodeConfig]    → one named OpencodeController per profile (no env-built default, same namespace)
├── acp_profiles     dict[str, AcpConfig]         → ACP v1 stdio controllers, one per profile
├── default_agent    str | None                    → where agent=None routes: a profile name, or None for the env-built Claude controller (validated against the registry at boot)
├── SlackConfig     | None                         → SlackAdapter    (None ⇒ not configured)
├── HeartbeatConfig | None                         → HeartbeatAdapter (None ⇒ disabled)
├── WebhookConfig   | None                         → WebhookAdapter  (None ⇒ disabled; requires http)
├── HttpConfig      | None                         → HttpServer      (None ⇒ no HTTP server)
├── log_level
└── cleanup_interval_seconds
```

- **Reading env**: only `src/agent_bridge/env.py` touches `os.environ`, through typed
  readers (`env_str`, `env_bool`, `env_int`, `env_float`, `env_path`, `env_csv`) that
  share one truthy rule, one blank-handling rule and one error-message shape.
  `load_dotenv()` is called exactly once, by `AppConfig.from_env()`.
- **`from_env(env: Env = PROCESS_ENV)`**: every config reads from an injectable mapping.
  Tests pass a plain dict — no `monkeypatch.setenv`, and a developer's local `.env`
  can't leak into them.
- **`from_env_optional()`**: for components that may be absent (Slack, heartbeat).
  Returns `None` for "not configured", raises for "configured wrong".
- **Validation**: `_validate()` is called from `__post_init__`, so *every* construction
  path is checked — including configs built directly in tests. It does value checks only.
- **Prerequisite probes**: checks that touch the filesystem, git or the network go in
  `check_prerequisites()`, which `app.run()` calls once at startup — so the fail-fast
  guarantee holds however the config was built, while parsing and holding a config in
  memory stay cheap and side-effect free.
- **The profiles file**: `AGENT_BRIDGE_PROFILES_PATH` points at a TOML file holding the
  *structured* part of the config — named agent profiles (`[claude.profiles.<name>]`,
  `[pi.profiles.<name>]`, `[codex.profiles.<name>]`, `[opencode.profiles.<name>]`, `[acp.profiles.<name>]`;
  unset fields inherit that agent's env-built base) and the Slack channel→profile map
  (`[slack.channel_profiles]`). Profile names are one global routing namespace across
  agent types — a name defined by two agents fails startup, and channel mappings may
  reference any of them. Env stays the home of flat/global settings and secrets. Read
  once by `AppConfig.from_env` (same rank as the `.env` overlay); unknown
  sections/keys/fields fail fast. See `profiles.example.toml`,
  `docs/agents/claude.md#named-profiles`, `docs/agents/pi.md`, `docs/agents/codex.md`
  and `docs/agents/opencode.md`.
- **No default for a dangerous field**: `ClaudeConfig.work_dir` (and therefore
  `AppConfig.claude`) is required. A config that must be set is better than one that
  silently falls back to the process's cwd.
- **Defaults live in the dataclass**, and `from_env` must pass the same default to its
  reader. A `Config.from_env({}) == Config()` test guards the drift.
- Knobs that aren't user-facing (Slack's render throttle and message ceiling, the app's
  cleanup interval) are config fields with `DEFAULT_*` constants but no env var — tests
  tune them through the config instead of monkeypatching module state.

### Error handling

- Config validation raises `ValueError` at startup — fail fast
- Runtime errors logged, not raised — platform adapters handle gracefully
- Subprocess failures yield error `Completion` events
- Session persistence failures roll back in-memory state

### Async patterns

- `asyncio.Semaphore` for global concurrency gating
- `asyncio.Lock` per session for serialization (owned by platform adapter)
- Background tasks for stderr draining, periodic cleanup
- `AsyncIterator[BridgeEvent]` for streaming (async generators with `yield`)

### Testing

- Run tests: `make test` (unit + integration, coverage gate) — see `## Running`
  for the per-layer targets. Every CI job runs a make target, so `make check`
  is the merge gate.
- Tests drive behaviour by constructing config objects, never by setting env vars.
  Env parsing is covered separately, per config class, in `test_config.py` modules
  that pass explicit dicts to `from_env`.
- The test tree mirrors `src/` (`tests/bridge/`, `tests/agents/claude/`,
  `tests/platforms/slack/`, …). Cross-layer seams are tested through the
  protocols using the typed fakes in `tests/fakes/`; `tests/contracts/`
  runs each real implementation and its fake against the same suite.
  Full design: `docs/testing.md`.
- Async tests run automatically (`asyncio_mode = "auto"`)
- Test naming: `test_{feature}_{scenario}`
- Every test carries a layer marker (`unit` / `integration` / `e2e`) — mostly
  auto-applied; see `docs/testing.md`. CI runs `make test` (`-m "not e2e"`)
  across the version matrix and `make test-e2e` (`-m "e2e and not live"`) in a
  separate 3.12-only job.
- The `live_platform` marker (`tests/e2e/test_live_platforms.py`) drives a
  platform over its **real** transport with `FakeBridge` behind it — no
  bridge, no agent, no tokens. It is what pins our fakes of third-party APIs
  to reality. Webhook's rig needs no credentials (both HTTP edges hosted
  locally on real sockets) and runs in CI; platforms needing credentials skip
  themselves without them. See `docs/testing.md` and
  `docs/design/platform-adapters.md`.
- The `live` marker (`tests/e2e/test_live_controllers.py`,
  `tests/e2e/test_live_claude.py`, `tests/e2e/test_live_webhook.py`) spawns
  the **real** agent CLIs (`claude`, `pi`, `codex`, `opencode`) and spends
  tokens. `test_live_controllers.py` drives every agent's bare
  `CliAgentController` — config in → `BridgeEvent`s out, no bridge and no
  platform — so a failure points at the agent implementation or at the CLI
  version, and nothing else. Gated behind the `--live` flag (declared in
  `tests/conftest.py`, with `--live-cli` / `--live-pi-cli` /
  `--live-codex-cli` / `--live-opencode-cli` / `--live-timeout` /
  `--live-tier` / `--live-model`), never run by CI: `make test-live`. A
  missing CLI skips just that agent's scenarios.
- The controller layer is **declarative**: `tests/e2e/live_matrix.py` holds one
  row set per agent, and `--live-tier` picks how much of it runs — tier 0
  spends nothing (the CLI's version is recorded and its own `--help` must still
  list every flag `build_command` emits, on both the new-session and the resume
  branch), tier 1 is one turn per config knob, tier 2 is behaviour, tier 3 is
  reserved for prompt-shape robustness. An untagged live scenario counts as
  tier 2, so `--live-tier=0` can't quietly start a paid run. After upgrading an
  agent CLI: `make test-live-free` (any tier: `make test-live LIVE_TIER=1`).
  Adding a knob to a config means adding a row, not writing a test function;
  `tests/e2e/test_live_matrix_spec.py` enforces the matrix's own invariants in
  CI (every agent has a flag spec, both command branches are probed, a
  handle-mapping agent pins its degrade path, a missing restriction axis is
  explained in `NO_RESTRICTION_AXIS`) — no CLI needed. Hand-write a live
  scenario only when its assertions can't fit a row (claude's worktree
  isolation) or when it drives a whole platform path
  (`test_live_claude.py`, `test_live_webhook.py`).
- Coverage runs on every pytest invocation (`addopts` in pyproject.toml) and
  gates at `fail_under = 98` — a ratchet floor at the measured baseline, raised
  as coverage improves, never lowered. A partial run (single file, `-k`, `-m`)
  undercounts coverage and trips the gate; add `--no-cov` for those — the
  subset make targets already do.

### Commits

- Follow [Conventional Commits](https://www.conventionalcommits.org/) with **lowercase** types: `feat:`, `fix:`, `docs:`, `refactor:`, `test:`, `chore:`, `ci:`, `perf:`, `style:`, `build:`, `revert:`. (Not `Feat:`/`Fix:`.)
- Optional scope in parens, imperative subject, no trailing period: `fix(slack): release dedupe slot on error`.
- The type drives the automated release: `feat:` → MINOR, `fix:`/`perf:` → PATCH, `feat!:` or a `BREAKING CHANGE:` footer → breaking (MINOR while in 0.x). Other types cut no release.
- The `commitlint` PR check rejects non-conforming commits. Since PRs merge with merge commits, **each commit on a branch** (not just the PR title) must conform.
- Optional local guard: `make hooks` wires a `commit-msg` hook that runs the same commitlint config before each commit (see `docs/releasing.md`).
- Releases are automated from these messages — never hand-edit `[project].version`. See `## Releasing` and `docs/releasing.md`.

### Adding a new platform adapter

1. Create `platforms/{name}/config.py` — config with `from_env(env)` + `_validate()` (called from `__post_init__`), parsing through `agent_bridge/env.py`; add `from_env_optional()` if the platform can be absent, and wire it into `AppConfig`
2. Create `platforms/{name}/adapter.py` — subclass `BasePlatformAdapter[YourRunState]` (`platforms/base.py`). The `PlatformAdapter` protocol stays the contract; the base is the shared flow. `YourRunState` is whatever per-turn state your hooks need (a render state, a session key, …)
3. **Pre-process**: in your platform callback, build a `BridgeRequest` and call `await self.process(request, state)`:
   - `session_key` via `make_session_key("{platform}", scope, identifier)` (e.g. `discord:{guild}:{channel}`)
   - `text` — pre-tag with sender identity if your platform has one (e.g. `[name]: text`); don't if it doesn't (proactive triggers)
   - `system_prompt` — platform-flavored directives (chat framing, scheduled-invocation framing, webhook-trigger framing, etc.). The agent forwards it as-is
   - `resumable` — `True` (default) if the same `session_key` should be able to resume the same session later (e.g. chat threads); `False` for one-shot triggers where every call must be a fresh, untracked session (e.g. heartbeat ticks)
4. **Post-process**: override the `on_*` hooks you render — `on_processing` / `on_text_delta` / `on_status_update` / `on_user_question` / `on_completion`, plus `on_stream_end` (safety net when the stream ends without a `Completion`) — or just `on_event` to treat every event uniformly
5. Own per-session locking if your platform is conversational (see Slack's `_SessionState`); one-shot platforms don't need it. Errors from `process()` propagate — keep your own error envelope around it
6. Override `cleanup()` if the adapter keeps per-session state that can go stale — `app.py`'s periodic loop calls it on every adapter
7. Implement `start()` / `stop()` for your platform's lifecycle (connect/disconnect, task spawn/cancel). HTTP-based platforms don't own a socket: expose an `APIRouter` (own prefix, e.g. `/platforms/{name}`) that `app.py` mounts on the shared `HttpServer` (`server/`), and keep `start()`/`stop()` for auxiliary resources only (see the webhook adapter)
8. Wire up in `app.py`
9. Add `tests/platforms/{name}/harness.py` implementing the shared `PlatformHarness`
   shape (`adapter` / `deliver()` / `requests()` / `output()`, declared in
   `tests/platforms/harness.py`) — never a router double local to a test module;
   `FakeBridge` already covers scripted streams, rejections, `gate` and `raises`.
   Add your adapter to `tests/contracts/test_platform_adapter.py` if its lifecycle
   is cheap to run in-process, and — for self-connected or host-mounted platforms —
   a rig in `tests/e2e/test_live_platforms.py` (real transport, `FakeBridge` behind it)
10. Add documentation in `docs/platforms/{name}.md`

### Adding a new agent

For ACP v1 agents, add an `[acp.profiles.<name>]` table with explicit
`command` and `work_dir` (see `docs/agents/acp.md`). The bidirectional
`AcpController` implements `AgentController` directly. Controllers that need
immediate cleanup for non-resumable requests may implement `EphemeralCleanup`.
The pipeline runs this hook in a finally block after invocation.

For a custom CLI integration:

1. Create `agents/{name}/config.py` — config with `from_env(env)` + `_validate()` (called from `__post_init__`), parsing through `agent_bridge/env.py`; put any filesystem/git probes in `check_prerequisites()` and call it from `app.run()`
2. Create `agents/{name}/controller.py` — subclass `CliAgentController[YourRunState]` (`agents/base.py`). The `AgentController` protocol stays the contract; the base is the shared subprocess engine. Implement `build_command()` (the CLI invocation), `new_run_state()`, and `parse_line()` (stdout line → `BridgeEvent`s, setting `state.terminal` on the stream's terminal event so the engine stops reading instead of waiting for EOF). CLIs without a terminal event override `on_stream_end()` to synthesize the final `Completion` from the accumulated state at EOF. Override `cleanup_session()` if the agent keeps per-session resources (worktrees, session files, id mappings) — the app's cleanup loop calls it for every purged session
3. Create `agents/{name}/events.py` — parse agent output → `BridgeEvent`s
4. `run()` yields only generic `BridgeEvent`s — agent-internal events stay internal
5. Treat `system_prompt` and `prompt` as opaque strings built by the platform — do not parse `context` for platform-specific keys
6. Wire up in `app.py`
7. Add your controller to `tests/contracts/test_agent_controller.py`
8. Add documentation in `docs/agents/{name}.md`

### Documentation maintenance

When modifying any component, update the corresponding documentation:
- Platform adapter changes → update `docs/platforms/{name}.md`
- Agent changes → update `docs/agents/{name}.md`
- Core bridge/event/session changes → update this file and `README.md`
- New env vars → update `.env.example` and the relevant docs

## Running

The `Makefile` is the single entry point for every command, local and in CI —
each CI step runs a make target, so `make check` reproduces the merge gate
exactly. `make help` lists everything; the targets that matter:

```bash
make install        # uv sync --locked (fails on a stale uv.lock)
make run            # start the bridge (run-debug for DEBUG logging)

make check          # the merge gate: lint + typecheck + test + test-e2e
make lint           # ruff check + ruff format --check (non-mutating)
make format         # ruff autofix + format in place
make typecheck      # pyright, strict

make test           # -m "not e2e", the coverage gate applies
make test-unit      # / test-integration / test-e2e / test-all
make test-live      # opt-in: real agent CLIs, spends tokens (LIVE_TIER=n)
make test-live-free # tier 0: real CLIs, zero tokens

make audit          # pip-audit over the locked dependency set
make secrets        # gitleaks over commit history (pre-commit covers the staged diff)
make check-all      # check + audit + secrets
```

Every target goes through `uv run`; pass extra pytest flags with
`PYTEST_ARGS`, e.g. `make test-unit PYTEST_ARGS="-k session -x"`. Rules the
targets encode so you don't have to remember them: subset runs carry
`--no-cov` (a narrowed run undercounts coverage and trips `fail_under`), and
`lint` annotates the PR diff only when `GITHUB_ACTIONS` is set.

Adding a command? Add it as a make target and have CI call the target — never
inline the command in a workflow step.

## Releasing

Versioning is automated — **do not hand-edit `[project].version`**. On push to `main`,
python-semantic-release reads the [Conventional Commits](https://www.conventionalcommits.org/)
since the last tag (see `### Commits` for the format), bumps the version, tags `vX.Y.Z`,
writes `CHANGELOG.md`, and publishes to PyPI via OIDC. While in 0.x, breaking changes
bump the minor (not 1.0.0). Full process + one-time setup: `docs/releasing.md`.

## Environment variables

All config loads from `.env` via python-dotenv — once, in `AppConfig.from_env()`, which
walks each layer's `{Component}Config.from_env(env)`. `src/agent_bridge/env.py` is the only
module that reads `os.environ`. Booleans accept `true`/`1`/`yes`/`on` and
`false`/`0`/`no`/`off` (case-insensitive); anything else is rejected at startup, as are
unparseable numbers. See `.env.example` for the full list of variables, defaults, and
per-variable notes.
