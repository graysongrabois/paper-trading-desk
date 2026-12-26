# Paper Trading Desk

A stock trading system that uses pretend money, and was built to catch me fooling myself.

![A replayed trading day](docs/cockpit.png)

## Why it's built this way
Almost any trading idea looks good if you test it enough times. So most of this project is the part that says no.

## The part I like most
A model scores each stock every five minutes, but it only sees about a day of prices. So I added an analyst: an AI that works the chart the way a person would. It zooms from 30 minutes out to a year, marks levels, checks indicators, and then has to commit to a plan. It gets 14 moves and two minutes. If it uses a price the chart never showed it, the plan is thrown out.

It can disagree with the model, but it can't place an order.

![The analyst explaining why it passed](docs/analyst.png)

## How it did
It didn't find a winning strategy, and it was honest about that.

- 29 simple daily rules all "made money" from 2016 to 2024. None of them beat just holding the same stocks.
- A swing strategy did worse than 100 out of 100 random ones.

Write-ups are in [`declarations/results`](declarations/results). I wrote down what would count as success before running each test.

## The parts worth reading
- [`src/aise/desk/analyst.py`](src/aise/desk/analyst.py): the AI analyst and its limits
- [`src/aise/auditor.py`](src/aise/auditor.py): a second program that rechecks every decision and order from scratch
- [`src/aise/live/guard.py`](src/aise/live/guard.py): the checks before any order goes out

## Run it
Needs Python 3.12 and a free Alpaca **paper** account.

```
python3.12 -m venv .venv
.venv/bin/pip install -e .
.venv/bin/python -m pytest -q -p no:warnings tests/test_auditor.py
./scripts/start_cockpit.sh
```

The screen is empty until you've recorded a session.

## What it can't do
- It's paper only. The code refuses a real-money account.
- It uses a free data feed that misses part of the market.

## What's left out
Price data, trained models, logs and my research notes. Some tests need the price data.

## How I built it
With Claude Code. I chose what to test, what counted as passing, and how the screen should explain itself.

This is a research project, not investment advice.
