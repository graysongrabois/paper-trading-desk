# M5b TEST orders (paper, pre-authorized by R17.11; excluded from every evaluation)

run_id: `test_orders_20261103T205358Z` · symbol: BAC · orders placed: 6 (cap 10) · flat at end: True
breaker trip: max_orders_per_symbol_per_min → cancelled 2 open orders and flattened
modeled half-spread for this price/time bucket: 3.00 bp · quoted at pick: 1.01 bp

| step                      | side   |   qty | status      |   bid |   ask |   limit |    fill |   realized_half_spread_bp |   slippage_vs_mid_bp |   modeled_half_spread_bp |
|:--------------------------|:-------|------:|:------------|------:|------:|--------:|--------:|--------------------------:|---------------------:|-------------------------:|
| marketable_limit_buy      | buy    | 1     | filled      | 49.53 | 49.54 |   49.59 |  49.54  |                     1.009 |                1.009 |                        3 |
| marketable_limit_sell     | sell   | 1     | filled      | 49.52 | 49.53 |   49.47 |  49.52  |                     1.01  |                1.01  |                        3 |
| fractional_notional_buy   | buy    | 0.404 | filled      | 49.52 | 49.53 |  nan    |  49.528 |                     1.01  |                0.606 |                        3 |
| fractional_close_position | sell   | 0.404 | filled      | 49.52 | 49.53 |  nan    |  49.522 |                     1.01  |                0.606 |                        3 |
| bracket_buy               | buy    | 1     | filled      | 49.52 | 49.53 |   49.58 |  49.53  |                     1.01  |                1.01  |                        3 |
| resting_limit_buy         | buy    | 0     | pending_new | 49.52 | 49.53 |   39.62 | nan     |                     1.01  |              nan     |                        3 |

Reading: slippage is fill vs quote mid at submission (bp); paper fills model no latency, queue or impact, so these are a lower bound on real cost (R17.8).
Fractional orders are market orders at Alpaca (limit not allowed); bracket legs rest as open orders and were cancelled by the breaker test.