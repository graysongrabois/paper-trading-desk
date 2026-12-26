"""The Scout (MASTER_PLAN §3, §7): before the open it ranks a universe of stocks by four plain facts and writes a watchlist.

Shadow role. It has no order authority: it writes files that the rehearsal driver reads (`rehearse_many.py --scout`) and that the
owner, or `scripts/run_scout.py --set-console`, may copy into the console's watchlist. It never imports the runner, the broker or
the console (tests/test_scout.py checks the imports). Its picks are scored later against the names it did not pick, under the same
rule, paired by day (`scout/score.py`); the scoreboard says "not enough data" until there are enough paired days.
"""
