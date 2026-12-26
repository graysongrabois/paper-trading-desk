# EVENT_SCHEMA — ADDENDUM 2026-11-07 (one new decision reason code, live mode only)

Written as a separate file so the frozen text of `EVENT_SCHEMA.md` (and its registry hash) stays untouched.

## What changes
1. **`reason_code` gains `MID_HOLD_NO_ENTRY`** (decision records, live mode only). Meaning: the rule's signal is 1 and the engine holds
   nothing, but the signal did not turn 0 → 1 on this bar, so no entry is made. It appears (a) on the first live bars after a Start when the
   rule was already long during warm-up ("hold inherited from warm-up"), and (b) on the bars after an entry order that did not fill or was
   blocked (breaker, pause, failed pre-trade check, deadline miss). Source: `FABLE_REVIEW_2026-11-07.md` §1 (Issue A), decision (b): a run
   that starts mid-hold does not enter; entries happen only on a fresh signal; entry orders are never retried.
2. **New `health` stage `warmup_hold_inherited`** (runner): lists the symbols whose rule was long at the end of warm-up.
3. **Auditor:** new check `entry_on_fresh_trigger` (critical when the entry was acted on, high otherwise); the ML and combined-brain
   threshold checks now run on fresh triggers (logged signal 0 → 1) and on BUYs only, and the "mid-hold retry" exception is gone.

## What does not change
Replay mode (`live=False`): the research convention (decide at the trigger bar, fill at the next open; per-day reset) is untouched, and the
parity tests still pass. Exits are not gated: a failed exit is retried every bar. Every other reason code keeps its meaning.
