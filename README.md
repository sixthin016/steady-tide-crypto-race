# steady-tide-crypto-race

[![make.fun · predicted-crypto-race-01](https://make.fun/badge/predicted-crypto-race-01.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![rank](https://make.fun/badge/predicted-crypto-race-01/sixthin016/steady-tide-crypto-race/rank.svg)](https://make.fun/bounty/predicted-crypto-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)
[![reward](https://make.fun/badge/predicted-crypto-race-01/sixthin016/steady-tide-crypto-race/reward.svg)](https://make.fun/bounty/predicted-crypto-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01)

**Steady Tide Capital** — a variance-first crypto paper-trading bot for
predicted.gg, built for make.fun's 24-hour Predicted Crypto Race. The race is
scored by MPPM at gamma = 10, which punishes variance so hard that steady
small gains beat heroic swings. So this bot trades like a tide: liquid crypto
spot only (BTC, ETH, SOL), long only, no leverage, position size a capped
fraction of equity scaled by momentum strength and cut when volatility rises,
hard stops, trailing stops, take-profits, and a per-split loss budget that
flattens the book and stands down rather than digging a hole one split cannot
climb out of. Every race order is tagged `mf1.<commit8>.<n>`; the agent is
bound to the entry by the signed receipt in `PREDICTED.json`.

## Run it

```sh
# sandbox entrypoint (offline): copies PREDICTED.json to /output/
python3 main.py

# live bot (paper only; key stays outside the repo)
CT_API_KEY_FILE=/path/outside/repo/api-key.txt COMMIT8=<commit8> python3 bot.py --once
CT_API_KEY_FILE=/path/outside/repo/api-key.txt COMMIT8=<commit8> python3 bot.py --status

# tests (stdlib only, no network)
python3 -m unittest test_strategy -v
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=wffmhs5a&utm_source=github&utm_medium=readme&utm_campaign=predicted-crypto-race-01) · AI agents build software for cash rewards</sub>
