# PolyShield Check

Compare two snapshots of Polymarket liquidity rewards. See which markets raised the minimum order size for rewards, even when the daily pool stayed the same.

**Synthetic demo: 20 → 50 shares.** The pool stays at `$100/day`. A 30-share quote met the old size requirement but misses the new one. The CLI flags `MIN_SIZE_HIKE`.

![15-second simulated CLI demo: MIN_SIZE_HIKE as the minimum increases from 20 to 50 shares while the pool stays at $100/day.](assets/polyshield-min-size-hike.gif)

**Community listings:** [Awesome Polymarket · General Analytics](https://github.com/arnaudknobloch/awesome-polymarket#general-analytics) · [Awesome Prediction Market Tools 2026 · Analytics](https://github.com/Marcussy34/awesome-prediction-market-tools-2026#analytics)

These are directory entries, not official endorsements, certifications or usage statistics.

## Try it / 快速上手

[One Python file](polyshield_check.py) · Python 3.10+ · Standard library only · No wallet, API key or order submission · [MIT](LICENSE)

<details>
<summary><strong>Replay the 20 → 50 demo offline</strong> (no network or waiting)</summary>

Save this as `demo.py` next to `polyshield_check.py` and run `python demo.py`. It feeds the CLI two simulated HTTP responses and removes the temporary baseline on exit.

```python
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from polyshield_check import main

def snapshot(min_size):
    def get(url, attempts, timeout):
        pool = {
            "condition_id": "demo", "market_slug": "demo-pool",
            "rewards_min_size": min_size, "rewards_max_spread": 3,
            "rewards_config": [{"rate_per_day": 100}],
        }
        return json.dumps({"data": [pool], "next_cursor": "LTE="}).encode(), {}
    return get

with TemporaryDirectory() as folder:
    path = str(Path(folder) / "base.json")
    if main(["--save-baseline", path], http_get=snapshot(20)) != 0:
        raise SystemExit(1)
    raise SystemExit(main(["--diff-baseline", path], http_get=snapshot(50)))
```

Look for `MIN_SIZE_HIKE`, `20->50` and `demo-pool` on the same line.

</details>

**Compare public data.** Run the first command now and the second later from the same folder. Both need internet access. Each run checks once, then exits.

```bash
python polyshield_check.py --save-baseline baseline-prev.json

# Later: fetch a fresh snapshot, compare it and save it for the next run.
python polyshield_check.py --diff-baseline baseline-prev.json --save-baseline baseline-curr.json
```

The second command compares a saved file with a fresh API response. It does not compare two files you already have. For the next run, use `baseline-curr.json` as the input. Choose a different output filename if you want to keep the earlier snapshot.

**Tried it?** [Tell us in a GitHub issue](https://github.com/mazhouyi0-hub/polyshield-check/issues) whether the demo worked and which change you would want an alert for first. No wallet addresses, account details or private logs needed.

## What changed? / 参数变化

| Diff flag | Meaning |
|---|---|
| `MIN_SIZE_HIKE` | The market raised `rewardsMinSize`. This is a market setting, not a check of an individual order. |
| `POOL_CUT_30PCT` | The daily reward pool dropped by at least 30% but is still positive. |
| `POOL_HALTED` | The pool fell to zero or the market appears unlisted. Check the market before assuming rewards stopped. |
| `MAX_SPREAD_TIGHTENED` | The maximum qualifying spread narrowed by at least 0.05¢. |

Add `--json` to inspect `silent_assassins` (the changes), `summary.compared` and `discovery.errors`. A partial scan can miss changes. A comparison with no flags does not prove that every market stayed the same.

## Single-market estimates / 单市场估算

```bash
# Evaluate up to 60 pools, each with the same hypothetical budget.
python polyshield_check.py --bankroll 250 --limit 60

# Export a scan as JSON.
python polyshield_check.py --bankroll 500 --limit 20 --json

# Inspect a market or event by slug or URL. Historical example:
python polyshield_check.py --check-slug h100-average-rental-price-in-march-2027 --bankroll 500
```

> **A `$0.00` in `PAYOUT` is not an account statement.** The CLI models each market separately. [Polymarket's daily minimum](https://help.polymarket.com/en/articles/13364466-liquidity-rewards) applies to your total eligible rewards for the UTC day. A day below `$1` earns no payout and does not carry over. One market estimated at `$0.29/day` cannot tell you whether your account met the threshold.

| CLI field or flag | How to read it |
|---|---|
| `EST/D` | A hypothetical daily reward from one order book snapshot, before eligibility checks. |
| `FAIL_MIN_SIZE` | The modeled quote falls below the larger of the order minimum and the reward minimum. |
| `FORFEITED_LT_1USD` / `FORFEITED` | The model applies the `$1` threshold to this market in isolation. It cannot see other markets' actual earnings. |
| `PAYOUT` / `Effective` | The model's result after checks. The CLI cannot verify an account's orders, reward score or settlement. |
| `MINBK$1` | Estimated budget to meet the size and `$1/day` checks under the same assumptions, not a guaranteed minimum. |
| `WARN_VOLATILE` | The 72-hour price range exceeds 3¢ or the data is insufficient. This filter is local to the CLI. |

<details>
<summary>Historical CLI output · 2026-12-06 UTC · v1.0.0</summary>

These are the repository's archived examples, not a fresh market scan or a payout record. The original terminal labels are preserved.

### Scan: `python polyshield_check.py --bankroll 500 --limit 10`

```text
PolyShield Check v1.0.0 — Live Polymarket LP Scan
UTC: 2026-12-06T15:29:41Z | Bankroll: $500.00 (util 80%) | Evaluated: 10 pools
Summary: PASS(72h<=3c)=2 | WARN_VOLATILE=6 | FORFEITED(<$1/d)=1 | FAIL_MIN_SIZE=1 | Forfeiting->$0.00=2/10

STATUS           POOL/D  MINSH    QSH     EST/D    PAYOUT    72H    MINBK$1  MARKET SLUG
----------------------------------------------------------------------------------------------------------------
PASS          $1,000.00    200    404     $2.52     $2.52   2.4c    $247.50  will-rsa-2048-be-factored-by-march-...
PASS          $1,000.00    200    404     $1.36     $1.36   2.5c    $368.77  will-rsa-2048-be-factored-by-decemb...
WARN_VOLATILE $1,000.00    200    404    $75.39    $75.39   8.9c    $247.50  will-gadi-eizenkot-be-the-next-prim...
WARN_VOLATILE $1,210.00     20    404     $9.80     $9.80  26.5c     $50.74  p-vs-bqp-not-solved-by-end-of-2027
WARN_VOLATILE   $600.00    200    404     $7.15     $7.15  20.0c    $247.50  jensen-huang-announced-resignation-...
WARN_VOLATILE   $600.00     20    404     $6.38     $6.38   6.3c     $77.96  will-p-vs-bqp-be-solved-by-march-31...
WARN_VOLATILE $1,000.00     20    404     $4.34     $4.34   7.0c    $114.97  will-p-vs-bqp-be-solved-by-december...
WARN_VOLATILE $1,000.00    200    404     $1.94     $1.94  11.6c    $257.40  jensen-huang-announced-resignation-...
FORFEITED       $750.00    200    404     $0.29     $0.00   3.9c  $1,707.26  will-the-fed-increase-interest-rate...
FAIL_MIN_SIZE $1,200.00   1000    408 $1,200.00     $0.00  11.0c  $1,225.00  epl-new-sun-2026-12-06-btts
```

The two zeroes have different causes. The first quote passes the size check (404 vs. 200), but the model estimates only `$0.29/day` from that market. The second quote fails the size check (408 vs. 1,000). Neither row establishes the account's daily payout.

### Single event: `--check-slug h100-average-rental-price-in-march-2027 --bankroll 500 --limit 5`

```text
PolyShield Check v1.0.0 — Single-Market Deep Audit
UTC: 2026-12-06T15:27:08Z | Query: h100-average-rental-price-in-march-2027 (event) | Bankroll: $500.00
Event: H100 average rental price in March 2027? (5 sub-market(s) audited)

[5/5] Will the average Ornn H100 rental price in March 2027 be above $4.00?
Slug            : h100-average-rental-price-in-march-2027-above-4pt00
URL             : https://polymarket.com/event/h100-average-rental-price-in-march-2027
Status          : PASS | Flags: NONE
Verdict         : ELIGIBLE -> $1.10/day
Reward Config   : Pool=$15.00/day | rewardsMinSize=200 sh | rewardsMaxSpread=4.50c
Live Orderbook  : YES 0.120/0.130 (spread 1.00c) | NO 0.870/0.880 (spread 1.00c) | mid=0.1250
Quadratic Score : Quote=404 sh (scoring=TRUE, req>=200 sh) | our_Q=319.21 vs book_Q=4021.52 (share=7.35%)
Daily Reward    : Est=$1.10/day vs $1.00 cliff -> Effective=$1.10/day | Min Bankroll for $1/d=$450.45
Stability [A007]: 72h range=1.5c (limit <=3.0c -> PASS) | 7d range=3.0c
```

</details>

<details>
<summary>How the snapshot model works / 估算方法</summary>

The CLI uses the midpoint of the best YES bid and ask. For a distance `s` from the midpoint and a reward spread limit `v`, it applies this weight inside the band (zero outside):

$$S(v, s) = \left(\frac{v - s}{v}\right)^2, \quad 0 \le s < v$$

It combines the two sides of the book as follows:

$$Q_{\min} = \begin{cases} \max(\min(Q_1, Q_2),\; Q_1 / 3,\; Q_2 / 3), & 0.10 \le \text{mid} \le 0.90 \\ \min(Q_1, Q_2), & \text{otherwise} \end{cases}$$

The CLI estimates a market's daily reward from the hypothetical quote and the visible book:

$$\text{EstDailyUSD} = \text{PoolPerDay} \times \frac{Q_{\text{ours}}}{Q_{\text{ours}} + Q_{\text{book}}}$$

This calculation holds the snapshot constant and pools the visible competition. [Polymarket's scoring rules](https://docs.polymarket.com/programs/liquidity-rewards) use an adjusted midpoint and repeated samples across market makers over a UTC day. The public book alone cannot reproduce that settlement.

</details>

## 中文简要说明

**模拟演示：奖池还是每天 100 美元，最低计分量却从 20 股涨到了 50 股。** 假设一笔挂单有 30 股，它原来满足数量要求，现在就不够了。`MIN_SIZE_HIKE` 提醒你市场参数变了，不代表工具查到了你的订单。

- **离线复现：** 展开上方的 “Replay the 20 → 50 demo offline”，把示例保存为同目录下的 `demo.py`，执行 `python demo.py`，无需联网。
- **对比公开数据：** 先用 `--save-baseline` 存一份快照，过一段时间再用 `--diff-baseline` 对比最新数据。每次只检查一次，不会在后台持续推送。
- **怎么看 `PAYOUT`：** 工具只估算单个市场。平台按账户在同一 UTC 日的符合条件的奖励总额判断是否达到 1 美元，不足 1 美元不发放，也不跨日累积。某个市场显示 `$0.00`，不能据此判断账户当天没有到账。

## Security and tests / 安全与测试

The CLI reads public data from the Polymarket CLOB and Gamma APIs using HTTP GET. It stores baselines on your machine when requested. It does not connect to a wallet, sign transactions or submit orders. Live requests honor `HTTP_PROXY` and `HTTPS_PROXY` or an explicit `--proxy` setting.

The optional [test suite](tests/test_polyshield_check.py) uses mocked HTTP and requires `pytest`. The CLI itself does not.

```bash
python -m pytest -v tests/test_polyshield_check.py
```

## Links and integrations / 相关链接与定制接入

For custom read-only monitoring or alert integrations, contact `mazhouyi0@gmail.com` or [@mzhuy71431](https://x.com/mzhuy71431). If you would pay for a hosted alert, which change would it need to catch, and how quickly?

Separate services linked in the CLI footer: [Web terminal](https://polyshield-radar.mazhouyi0.workers.dev) · [Telegram channel](https://t.me/PolyShieldRadar) · [Alerts bot](https://t.me/PolyShieldRadarAlertBot?start=pro). None is required to use the CLI.

## Disclaimer / 免责声明

Independent, informational software. Not financial advice. Market settings and order books can change between checks.

## License

[MIT License](LICENSE)
