# COCKPIT — ADDENDUM 2026-11-05 (the bar is stored with each decision; one cockpit screen with its own control channel)

Written as a separate file so the frozen texts (`ARCHITECTURE.md`, `EVENT_SCHEMA.md`) and their registry hashes stay untouched.
**Status: written, NOT yet declared in the registry.** Declaring is permanent (the table is append-only), so it waits for the user's yes:
`.venv/bin/python -c "from aise.registry import Registry; from aise.paths import DECLARATIONS; print(Registry().declare('COCKPIT_ADDENDUM_2026-11-05.md', DECLARATIONS / 'COCKPIT_ADDENDUM_2026-11-05.md'))"`

## What changes
1. **Decision records carry the bar they were made on.** `EventEngine._decide_close` adds `context.bar = {o, h, l, v}` (the close is already `context.price`).
   Description only: it is written after the action is decided and nothing reads it back, so it cannot change a decision. The schema's required decision keys are unchanged;
   the auditor, the mood code and the tests read `context` by key. Runs logged before this change have no `context.bar`; the cockpit shows their closing prices as a line.
2. **A cockpit page replaces Smallville as the main screen** (`src/aise/viewer/cockpit.py`, `server.py`, `control.py`, `cockpit/`; plan in `COCKPIT_PLAN.md`).
   It is served by a small local server on 127.0.0.1:8770, not by Streamlit.
   - *Read side* (`GET /api/*`): built from the run logs by tested Python. The page does no money arithmetic. The page draws only array entries at or before its
     viewer clock, so no future bar, fill or outcome is shown (UI-P2). Chart lines come only from values logged with each decision (no user-tunable indicators, UI §6).
   - *Control side* (`POST /control/*`): the only write path. Every command goes through `Console.command`, so it is an operator record in the console's hash-chained log
     (UI-OP1, UI-OP4). Guards: bound to 127.0.0.1, per-start token, same-origin and Host checks, JSON only, whitelisted commands and rule ids.
     It can launch the sandbox runner only with `--dry-run`. It has no buy or sell command (UI-B9 stands).

## What this revises in earlier written decisions
- `notes/UI_REQUIREMENTS.md` §7b said the operator console is a control panel separate from the viewer. The **channel** is still separate (own code path, own permissions,
  every action logged); the **buttons** now sit on the cockpit screen, at the user's request (2026-11-05). The Streamlit Operator Console page remains as a fallback.
- §9 expected React for a smooth replay chart. The cockpit uses plain JavaScript modules and TradingView Lightweight Charts 5.2.1 (Apache-2.0, vendored), with no build step.

## What does not change
Paper only. Only the operator's Start begins sandbox trading (R17.11). Rules, costs, fills, session rules, breakers, the order guard, the auditor, K accounting and the
sealed-sample gatekeeper are untouched. No new trial was run for this work.
