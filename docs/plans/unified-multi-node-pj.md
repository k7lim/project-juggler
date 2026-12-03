# Plan: Unified Multi-Node & Hermes Context Search in `pj`

## Empirical Findings (Verified 2026-12-03)

1. **Hermes uses SQLite WAL (`~/.hermes/state.db`), not per-session JSONL** (superseding the older `docs/plans/fs-store-design.md` draft):
   - `sessions` stores discrete sessions even for Telegram/Discord DMs (`id`, `source` in `cli|telegram|discord|email|signal|subagent|oneshot|local|cron`, `model`, `title`, `cwd`, `chat_id`, `chat_type`, `thread_id`, `started_at`, `ended_at`, `last_activity_at`, `transcript_revision`, plus token/cost columns).
   - `messages` stores `id`, `session_id`, `role` (`user`, `assistant`, `tool`, `system`, and `session_meta` which is skipped), `content`, `tool_name`, `tool_calls`, `timestamp`, `message_uid`.
2. **Verified live on `janine` via `pj-janine` (`k7lim@100.120.168.100`, Tailscale OpenSSH 9.7)**:
   - `~/.hermes/state.db` is **1.4 GB** (+ 12 MB WAL, schema v31), dominated by **10,615 `cron` sessions** (156.9 MB text + FTS/index overhead).
   - All non-cron sessions combined (`cli`, `discord`, `telegram`, `email`, `signal`, `subagent`, `oneshot`, `local`) total **344 sessions / 24.4 MB** of message text.
   - `janine` also has `~/.claude`, `~/.codex`, and `~/.pi`.
   - **Implication for sync**: Never raw-`rsync` a live 1.4 GB WAL database. Export/sync only `source != 'cron'` (~24 MB once, KB per incremental sync) into `~/.local/share/pj/mirrors/janine/hermes/state.db`.
3. **Tailscale topology**:
   - `claudia` (`100.86.33.50`, macOS) — primary hub (`Kevins-MacBook-Pro`).
   - `janine` (`100.120.168.100`, macOS) — on-desk MBA (`pj-janine` agent SSH key installed & verified).
   - `lex` (`100.86.235.100`, Linux) — Linux node (installed agents & SSH access not yet audited).

---

## Locked-In Architectural Decisions

| Decision | Chosen Direction | Rationale |
|---|---|---|
| **Topology** | Hub-and-spoke (`claudia` = single index + query server; `janine`/`lex` = mirrored sources) | Zero distributed query mesh, graceful degradation when a laptop sleeps, single privacy enforcement point |
| **DM-to-project linkage** | Query-time FTS only (optional query-time project-name lookup in `pj show`) | Zero schema bloat or false-positive join noise; 0.5s FTS5 is already fast enough |
| **`janine` → `main` delegation** | Keep `pj` a pure read-only context bus; human triggers `main` using mirrored transcripts | Zero credential/ToS risk, zero job-runner complexity; an async bead runner can sit *above* `pj` later if needed |
| **DM chunking & citations** | 1-session = 1-row (`files.path UNIQUE`) + message-window reads (`--around <idx>`) | Preserves `pj` invariants, stable citations as threads grow, works across all agents |

---

## Phased Slices

### Slice 1 (`pj-7iy` — Done in `5c0c10a`)
- `pj/parsers/hermes.py` (read-only `state.db` parser, skips `cron` by default, `last_activity_at` recency, per-session `stat_session` dirty signatures).
- Schema v8 (`files.node`, `files.channel`), `agent:channel` grouping excluded from `pj next`, `model`/`node`/`channel` surfaced in `pj search`.

### Slice 2 (`pj-9zm` — Open): Token-Budgeted Retrieval (`--around`, `--compact`, `--max-chars`)
- Include matched `msg_idx` in `pj search` content hits.
- Add `pj chat <session_id> --around <idx> [--window N]` for bounded message-window reads across all agents.
- Add `--compact` and `--max-chars <N>` to `pj search` and `pj chat` (tight plain-text/markdown output, zero JSON envelope bloat, `--compact` on `chat` defaults to `--no-tools --roles user,assistant`).
- Update the `project-juggler` skill (via skillmonger) to teach `--compact` and `--around`.

### Slice 3 (`pj-ty4` — Open): Multi-Node Mirrors (`janine`, `lex`) + Freshness + DM Privacy Scope
- **Gate first**: In `yolobox-pj-query-server`, exclude non-CLI DM channels (`telegram`, `discord`, `signal`, `email`) from sandboxed agents by default unless explicitly granted — do this *before* pulling `janine`'s DMs into `claudia`.
- Auto-discover `~/.local/share/pj/mirrors/<node>/<agent>/...` in `fs_store._configured_roots()`, tagging sessions with `node=<node>`.
- Filtered non-cron SQLite sync from `pj-janine` (~24 MB once, KB incremental) + `rsync` pull of `janine`'s `~/.claude`, `~/.codex`, `~/.pi`, touching `.last_sync`.
- Surface per-node `last_sync` freshness in `pj index status` and `pj search` `meta.nodes`.
- Update `pj resume` for foreign-node sessions (`ssh <node> ...` hint instead of broken local command).
- Audit `lex` (`100.86.235.100`) and add its mirror pull.

### Slice 4 (`pj-261` — Open): Reverse Read Path (`janine` → `claudia` over Tailscale)
- Bind the existing host query server on `claudia`'s Tailscale IP (`100.86.33.50`) with bearer token auth + `PJ_REMOTE_URL` client path (`docs/plans/pj-sandbox-agent-access.md`).
- Expose `--compact` and `--around` through the query endpoint so `janine`'s Hermes delegates query unified context on cheap API models without mirroring 8 GB+ locally.
