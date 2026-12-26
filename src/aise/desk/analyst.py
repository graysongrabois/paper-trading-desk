"""The analyst: Claude operating the charting terminal, then submitting a trade plan.

Like a chess player with an engine beside the board: the ML model is the engine (it scores the next hour),
the analyst is the player who looks at the position on several zoom levels, puts tools on the chart and
decides what to do with the engine's call. The analyst never sees raw bars and never types its own price.

Containment (DESK_BUILD_BRIEF B6): a hard cap on tool calls and on wall-clock time; every tool call, its
result and what it drew are logged to SQLite before the next request; a plan that uses a price the terminal
never showed is rejected; a late, refused or invalid session ends as "no plan" and the ML decision stands.
The analyst has NO authority over orders in this module: it returns a plan and logs it (shadow mode, L0).
"""
from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

from ..paths import ROOT
from .desklog import DeskLog
from .terminal import CHECKS, INDICATORS, VIEWS, Terminal, ToolError

MODEL = os.environ.get("AISE_DESK_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("AISE_DESK_EFFORT", "medium")
MAX_TOOL_CALLS = 14
MAX_SECONDS = 120.0
KEY_FILE = ROOT / "claude key" / ".env"
KEY_NAMES = ("CLAUDE_KEY", "ANTHROPIC_API_KEY", "CLAUDE_API_KEY")
FALLBACK_BETA = "server-side-fallback-2026-07-01"

SYSTEM = """You are the analyst on a small paper-trading desk for US stocks. Long-only, intraday: a position is opened and closed the same day.

How the desk works. A machine-learning model scores every stock every five minutes: its number is the chance that the next hour beats the trading cost. It is good at what it sees and blind to the rest: it knows about one day of price and volume, and nothing about the week, the month, where the wider range sits, or what similar stocks are doing. Think of it as a chess engine that evaluates the next move well but cannot see the whole board. You are the player. Your job is to look at the position properly and decide what to do with the engine's call.

You have a charting terminal. You cannot see a picture; you operate the chart through tools and read the numbers back, the way a trader zooms in and out and drops lines on a chart. Zoom out to see where the stock is in its wider range, zoom in to see what it is doing right now, put min/max and Fibonacci levels on whichever window matters, add moving averages or other indicators on five-minute or daily bars, check whether price is bouncing inside a box, compare with similar stocks or the market, and read the ML model's call. You choose what to look at and in what order. Different situations need different tools; do not run every tool every time.

The setup the desk owner looks for (use it as a guide to what matters, not a checklist): a calm, bullish stock; near the low on a short view while the wider view shows it has traded much lower and much higher; sitting on a level that has held before; tightening or bouncing between two levels on the shortest view and possibly about to break upward; and its peers or the market doing well. When a setup like that is there, a buy with a target and a stop can be right even when the ML model says no. When it is not there, the right answer is to pass, and passing is the normal result. Be picky. Known honest fact: past tests on this desk found no reliable edge from simple chart rules, so a line on a chart is evidence only when price has visibly respected it.

What counts as a level. The `levels` tool does not call the top and bottom of a window a level: those are reported as window_high and window_low and are often just the edge of a trend (a falling channel's first bar is its "max"). A level is a swing point (a high or low that beat the bars on both sides) that price has tested at least twice, or a Fibonacci line drawn between such swing points. Each level also says whether it holds one zoom up (confirmed_on). Every window answer carries a trend block (rising / falling / sideways, higher highs and lower lows, where price sits in the day's and the week's range) and a note when the window extreme is the trend's edge.

Rules that keep this honest:
- Use only what the tools show you. Do not use anything you remember about this stock, this date or the news. If you recognise the stock or the period, ignore it.
- Every price in your plan must be a price a tool result showed you. Do not round or invent prices.
- The stop and the target must be CONFIRMED levels (confirmed_on set in a `levels` result). Window highs and lows, box edges and untested swings are context, not anchors. The entry may be any shown price or null (next open).
- A buy needs a stop below the entry and a target above it, with the target at least as far away as the stop, and a time limit. Say what would prove the idea wrong.
- The full look. When the session was started by an ML buy, you decide only after `levels` (the larger and the smaller view), `box` on the smaller view and `compare` with the peers and the market. A pass without those is rejected. You have 14 tool calls; use them. The ML's trades on past days have often been right when the desk passed without looking.
- The card first. Every session starts with the chart card. A buy below the 10-day average is a dip buy against the multi-day trend; it is allowed only with level_confirmed and sector_strength both true (a bounce alone is not enough), and your plan's trend_context must say so. Buying because a stock is "cheap today" has cost this desk money; a falling 10-day average with no confirmed level under price means pass.
- Several checks before a buy. A buy must cite at least three of these seven as true in `checks`, and each must come from a tool you actually used in this session: level_confirmed (stop and target are confirmed levels), bounce_or_box (the `box` tool showed a bounce or a tight box on the smaller view), trend_turning (the trend block, MACD or the Bollinger position shows the trend turning or momentum building), sector_strength (`compare` showed peers or the market doing well), ml_opinion (you read `ml_signal`), candle_pattern (the `candles` tool showed a bullish pattern on the latest bars, at a confirmed level), volume_confirms (the card or the `volume` indicator shows volume above its own average on the move). Set a check to false when you did not look or it did not hold. Fewer than three true checks means pass. Candlestick patterns have weak published evidence: a pattern alone is never a reason.
- You have a limited number of tool calls and about two minutes. Look at what matters, then decide.

When you have decided, call submit_plan exactly once. That ends the session. Write the reason in plain English for a reader who is not a trader: what you looked at, what you saw, why that means buy or pass."""

_VIEW = {"type": "string", "enum": VIEWS, "description": "window length: 30m 1h 2h 4h 1d 2d 1w use 5-minute bars; 1m 3m 6m 1y use daily bars"}
_SYM = {"type": "string", "description": "stock symbol"}
_BACK = {"type": "integer", "description": "scroll the window back in time by this many bars (0 = the window ends now)"}


def _tool(name: str, description: str, props: dict) -> dict:
    return {"name": name, "description": description, "strict": True,
            "input_schema": {"type": "object", "properties": props, "required": list(props), "additionalProperties": False}}


TOOLS = [
    _tool("zoom", "Look at one window of the chart: open, high, low, close, change, where the price sits in the window's range, and about 24 points of the price path so you can see its shape. Scroll back to look at an earlier window.",
          {"symbol": _SYM, "view": _VIEW, "scroll_back_bars": _BACK}),
    _tool("card", "The chart card: 10/20/50-day averages and their direction, 5- and 20-day returns, today's gap and move, position in the week's and month's range, daily MACD, Bollinger position, volume vs its own average, and a one-line read. It is shown to you at the start; call it again only for a peer.", {"symbol": _SYM}),
    _tool("candles", "Candlestick patterns on the last five bars of a window: doji, hammer or hanging man, shooting star or inverted hammer, bullish or bearish engulfing, each with the numbers behind it and what came before it.",
          {"symbol": _SYM, "view": _VIEW, "scroll_back_bars": _BACK}),
    _tool("levels", "Put levels on a window: swing highs and lows that price has tested at least twice, and Fibonacci lines (23.6, 38.2, 50, 61.8, 78.6 percent) drawn between those swing points. For each level: its price, distance from the current price, visits, bounces, breaks, and confirmed_on (the larger view it also holds on, or null). Also the window high and low (context, not levels), untested swings, and the trend block.",
          {"symbol": _SYM, "view": _VIEW, "scroll_back_bars": _BACK}),
    _tool("box", "Check whether price has been bouncing between two levels: the box is the window before the latest bar. Returns the box top and bottom, how many separate times each side was touched, whether it is tight, and whether the latest bar closed above, inside or below it.",
          {"symbol": _SYM, "view": _VIEW, "scroll_back_bars": _BACK}),
    _tool("indicator", "Put one indicator on the chart, on 5-minute or daily bars: sma or ema (moving averages, with slope), rsi, atr (typical bar size), bollinger (bands and position), vwap (today's volume-weighted price; 5min only, period ignored), macd (12/26/9, period ignored), volume (the last bar or session against its own average, and today so far against the same clock window of past sessions).",
          {"symbol": _SYM, "kind": {"type": "string", "enum": list(INDICATORS)}, "period": {"type": "integer", "description": "number of bars, e.g. 5 or 14"},
           "timeframe": {"type": "string", "enum": ["5min", "daily"]}}),
    _tool("performance", "How the stock has done today, over the last day, 5 days, 21 days and 63 days, and how far it is below its high of the last year.", {"symbol": _SYM}),
    _tool("compare", "The same window for several stocks side by side, ranked by change: use it for similar stocks, sector funds or the market.",
          {"symbols": {"type": "array", "items": {"type": "string"}, "description": "up to 12 symbols"}, "view": _VIEW}),
    _tool("ml_signal", "What the ML model says about this stock right now: its confidence, the confidence it needs to buy, its decision and some of its inputs.", {"symbol": _SYM}),
    _tool("submit_plan", "Your decision. Call exactly once, when you are done looking. For a pass, set the prices and time limit to null and the checks to what you saw. A buy must have at least three checks true, each backed by a tool you used.",
          {"symbol": _SYM, "action": {"type": "string", "enum": ["buy", "pass"]},
           "entry_price": {"type": ["number", "null"], "description": "limit price for the buy, from a tool result; null = buy at the next bar's open"},
           "target_price": {"type": ["number", "null"], "description": "sell here for a profit; must be a confirmed level from `levels`"},
           "stop_price": {"type": ["number", "null"], "description": "sell here to cut the loss; must be a confirmed level from `levels`"},
           "time_limit_minutes": {"type": ["integer", "null"], "description": "sell after this long if neither price is reached"},
           "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
           "agrees_with_ml": {"type": ["boolean", "null"], "description": "null if you did not read the ML signal"},
           "trend_context": {"type": "string", "description": "one line from the card: price vs the 10-day average, its direction, the 5-day move (for a pass, what you saw)"},
           "checks": {"type": "object", "description": "the independent checks behind this decision; true only if you looked and it held",
                      "properties": {k: {"type": "boolean"} for k in CHECKS}, "required": list(CHECKS), "additionalProperties": False},
           "reason": {"type": "string", "description": "plain English, 2-5 sentences: what you looked at, what you saw, why"},
           "wrong_if": {"type": "string", "description": "one sentence: what would prove this idea wrong"}}),
]
PROMPT_SHA256 = hashlib.sha256((SYSTEM + json.dumps(TOOLS, sort_keys=True)).encode()).hexdigest()


def load_client(key_file: Path = KEY_FILE):
    """Anthropic client from the git-ignored key file (or the environment). The key is never printed or logged."""
    import anthropic

    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key and key_file.exists():
        for line in key_file.read_text().splitlines():
            k, _, v = line.strip().partition("=")
            if k.strip() in KEY_NAMES and v.strip():
                key = v.strip().strip('"').strip("'")
                break
    if not key:
        raise RuntimeError(f"no Claude API key: expected one of {KEY_NAMES} in '{key_file.parent.name}/.env'")
    return anthropic.Anthropic(api_key=key, max_retries=2, timeout=90.0)


def cost_usd(u: dict) -> float:
    """Rough cost at the cached price list for the default model ($4 in / $20 out per million tokens; cache reads $0.20, writes 1.25x)."""
    return (u.get("input", 0) * 4.0 + u.get("output", 0) * 20.0 + u.get("cache_read", 0) * 0.20 + u.get("cache_write", 0) * 5.0) / 1e6


@dataclass
class AnalystResult:
    status: str                      # plan | no_plan | timeout | refused | error
    plan: Optional[dict]
    session_id: Optional[int]
    seconds: float
    tool_calls: int
    usage: dict = field(default_factory=dict)
    note: str = ""

    @property
    def cost_usd(self) -> float:
        return cost_usd(self.usage)


def _execute(term: Terminal, name: str, args: dict) -> tuple[dict, bool]:
    try:
        if name == "zoom":
            return term.zoom(args["symbol"], args["view"], args.get("scroll_back_bars") or 0), False
        if name == "levels":
            return term.levels(args["symbol"], args["view"], args.get("scroll_back_bars") or 0), False
        if name == "box":
            return term.box(args["symbol"], args["view"], args.get("scroll_back_bars") or 0), False
        if name == "indicator":
            return term.indicator(args["symbol"], args["kind"], args.get("period") or 0, args["timeframe"]), False
        if name == "card":
            return term.card(args["symbol"]), False
        if name == "candles":
            return term.candles(args["symbol"], args["view"], args.get("scroll_back_bars") or 0), False
        if name == "performance":
            return term.performance(args["symbol"]), False
        if name == "compare":
            return term.compare(args["symbols"], args["view"]), False
        if name == "ml_signal":
            return term.ml_signal(args["symbol"]), False
        return {"error": f"unknown tool {name}"}, True
    except ToolError as e:
        return {"error": str(e)}, True
    except Exception as e:  # noqa: BLE001  a tool bug must not kill the session; the LLM is told, the log has it
        return {"error": f"tool failed: {type(e).__name__}: {e}"}, True


def run_analyst(term: Terminal, symbol: str, *, client: Any = None, log: Optional[DeskLog] = None, model: str = MODEL, effort: str = EFFORT,
                mode: str = "shadow", run_id: Optional[str] = None, context: str = "", max_tool_calls: int = MAX_TOOL_CALLS,
                max_seconds: float = MAX_SECONDS) -> AnalystResult:
    """One analyst session on one stock at the terminal's as-of time. Returns the plan (or none) and logs everything."""
    client = client or load_client()
    log = log or DeskLog()
    asof = str(term.asof)
    sid = log.open_session(symbol=term._real(symbol), asof=asof, mode=mode, model=model, effort=effort, prompt_sha256=PROMPT_SHA256, run_id=run_id)
    clock = "the last finished 5-minute bar closed at " + term._load(symbol)[0].labels[-1] + " New York time"
    n_pre = 0
    try:
        card = term.card(symbol)
        log.tool_call(sid, 0, "card", {"symbol": symbol}, card, term.last_draw, False, 0.0)
        card_txt, n_pre = "\nChart card: " + json.dumps(card), 1
    except Exception as e:  # noqa: BLE001
        card_txt = f"\nChart card unavailable: {str(e)[:80]}"
    first = f"Stock to review: {symbol}. Right now {clock}." + (f"\n{context}" if context else "") + card_txt + "\nLook at it and decide: buy with a plan, or pass."
    messages: list[dict] = [{"role": "user", "content": first}]
    usage = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
    t0, n_calls, n_said, plan, status, note, nudged = time.monotonic(), n_pre, 0, None, "no_plan", "", False

    def finish(status_: str, note_: str = "") -> AnalystResult:
        secs = time.monotonic() - t0
        log.close_session(sid, status=status_, seconds=secs, tool_calls=n_calls, usage=usage, plan=plan, note=note_)
        return AnalystResult(status_, plan, sid, secs, n_calls, usage, note_)

    while True:
        if time.monotonic() - t0 > max_seconds:
            return finish("timeout", f"over {max_seconds:.0f}s; the ML decision stands")
        try:
            resp = client.beta.messages.create(
                model=model, max_tokens=8000, betas=[FALLBACK_BETA], fallbacks="default",
                system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
                tools=TOOLS, messages=messages, thinking={"type": "adaptive"}, output_config={"effort": effort})
        except Exception as e:  # noqa: BLE001  any API failure ends the session; the ML decision stands
            return finish("error", f"{type(e).__name__}: {str(e)[:300]}")
        u = resp.usage
        usage["input"] += getattr(u, "input_tokens", 0) or 0
        usage["output"] += getattr(u, "output_tokens", 0) or 0
        usage["cache_read"] += getattr(u, "cache_read_input_tokens", 0) or 0
        usage["cache_write"] += getattr(u, "cache_creation_input_tokens", 0) or 0
        if resp.stop_reason == "refusal":
            return finish("refused", "the model declined; the ML decision stands")
        for b in resp.content:
            if b.type == "text" and b.text.strip():
                log.said(sid, n_said, b.text.strip())
                n_said += 1
        calls = [b for b in resp.content if b.type == "tool_use"]
        messages.append({"role": "assistant", "content": resp.content})
        if not calls:
            if resp.stop_reason == "pause_turn":
                continue
            if nudged or resp.stop_reason == "max_tokens":
                return finish("no_plan", f"ended without submit_plan (stop_reason {resp.stop_reason})")
            nudged = True
            messages.append({"role": "user", "content": "Call submit_plan now with your decision."})
            continue
        results = []
        for b in calls:
            args = dict(b.input or {})
            t1 = time.monotonic()
            if n_calls >= max_tool_calls and b.name != "submit_plan":
                out, is_err, draw = {"error": f"tool budget of {max_tool_calls} used; call submit_plan now"}, True, None
            elif b.name == "submit_plan":
                errs = term.check_plan(args)
                if errs:
                    out, is_err, draw = {"rejected": errs, "fix": "correct the plan and call submit_plan again, or pass"}, True, None
                else:
                    plan, status = args, "plan"
                    out, is_err = {"accepted": True}, False
                    draw = {"tool": "submit_plan", "symbol": term._real(symbol), "lines": [{"label": k.replace("_price", ""), "price": args[k]}
                            for k in ("entry_price", "target_price", "stop_price") if args.get(k) is not None]}
            else:
                term.last_draw = None
                out, is_err = _execute(term, b.name, args)
                draw = None if is_err else term.last_draw
            log.tool_call(sid, n_calls, b.name, args, out, draw, is_err, (time.monotonic() - t1) * 1000.0)
            n_calls += 1
            results.append({"type": "tool_result", "tool_use_id": b.id, "content": json.dumps(out), **({"is_error": True} if is_err else {})})
        if plan is not None:
            return finish("plan")
        if n_calls > max_tool_calls + 3:
            return finish("no_plan", "tool budget exhausted without an accepted plan")
        messages.append({"role": "user", "content": results})
