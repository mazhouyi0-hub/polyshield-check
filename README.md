# PolyShield Check — Free Local Polymarket LP Risk, Silent Assassin & `$1/Day` Forfeiture Checker (Zero Wallet Connect · Zero Private Keys · Zero Dependencies)

> **100% Local · Zero Wallet Connect · Zero Private API Keys · Zero `pip install` (Python 3.10+ Stdlib Only) · MIT Open Source**
>
> **完全本地运行 · 不连钱包 · 不调私有 API · 零第三方依赖（仅用 Python 3.10+ 标准库）· 永久免费 MIT 开源**
>
> **Listed in [awesome-polymarket (General Analytics)](https://github.com/arnaudknobloch/awesome-polymarket#general-analytics)**

A lightweight, auditable, single-file CLI that runs strictly **read-only public GET requests** against Polymarket's public CLOB (`/rewards/markets/multi`, `/book`, `/prices-history`) and Gamma (`/markets`, `/events`) endpoints to expose the three silent profit killers in Polymarket Liquidity Mining (LP):

1. **The Midnight UTC `<$1.00/Day` Forfeiture Cliff (`FORFEITED_LT_1USD`)**: Polymarket does **not** pay daily LP rewards below `$1.00` — accrued rewards of `$0.29/day` or `$0.85/day` silently reset to **`$0.00` at 00:00 UTC**.
2. **The `rewardsMinSize -> scoring=false` Silent Assassin Trap (`FAIL_MIN_SIZE` / `MIN_SIZE_HIKE`)**: Pools can silently hike `rewardsMinSize` (e.g. `20 -> 50` or `50 -> 100` or `1000` shares). Existing smaller resting bids remain live on the book taking adverse-selection risk while silently dropping to **`scoring=false` (`$0.00` payout)**.
3. **Adverse-Selection Volatility (`[ANTI-007] 72h_range <= 3.0c`)**: Headline APR looks huge on pools swinging `10c–26c` over 72 hours, where a single news candle wipes out weeks of LP yield.

---

## Live Hosted Tools & Alerts / 在线工具与自动预警

| Tool / Service | What You Get | Link |
|---|---|---|
| **Live Web Terminal (Free)** | Zero-key browser bankroll calculator, full Silent Assassin leaderboard & UMA wording trap board | https://polyshield-radar.mazhouyi0.workers.dev |
| **Free Daily Telegram Channel** | Daily Polymarket LP risk digest & `$1/day` cliff updates | https://t.me/PolyShieldRadar |
| **15-Min Auto Pro Alerts Bot** | Automated 15-minute `minSize` hike, `>=30%` reward cut & `-100%` halt alerts | https://t.me/PolyShieldRadarAlertBot?start=pro |

---

## Quickstart / 快速上手

**Requirements:** Python `3.10+` only. Zero `pip install` needed.

```bash
# 1. Scan live top Polymarket LP reward pools for your bankroll (default: $500, --limit 60)
python polyshield_check.py --bankroll 250 --limit 60

# Machine-readable JSON output for scripts or spreadsheets
python polyshield_check.py --bankroll 500 --limit 20 --json

# 2. Instant deep audit of any single Polymarket market or event slug (or pasted URL)
python polyshield_check.py --check-slug h100-average-rental-price-in-march-2027 --bankroll 500

# 3. Local Silent Assassin detector (save a baseline, then diff anytime)
python polyshield_check.py --save-baseline baseline-prev.json
python polyshield_check.py --diff-baseline baseline-prev.json --save-baseline baseline-curr.json
```

> **Network / Proxy note:** `polyshield_check.py` automatically honors standard `HTTP_PROXY` / `HTTPS_PROXY` environment variables, or you can pass `--proxy <url>` explicitly.

---

## Real Live Output (`2026-12-06` UTC) / 真实实测输出

### 1. Live Bankroll Scan (`python polyshield_check.py --bankroll 500 --limit 10`)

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

Notice how a `$500` LP gets **two completely different `$0.00` traps** even inside the top 10 pools:
- `will-the-fed-increase-interest-rate...`: Meets `rewardsMinSize=200` (`404` shares quoted), **but book competition pushes estimated daily yield to `$0.29/day` -> forfeited to `$0.00` at 00:00 UTC** (needs `$1,707.26` bankroll to cross `$1.00/day`).
- `epl-new-sun-2026-12-06-btts`: `$1,200/day` pool, **but `rewardsMinSize=1000` > `408` quoted shares -> `scoring=false` (`$0.00` payout)** (needs `$1,225.00` bankroll).

### 2. Single-Market / Event Deep Audit (`--check-slug h100-average-rental-price-in-march-2027 --bankroll 500 --limit 5`)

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

---

## How the Math Works / 核心微观结构数学

### 1. Polymarket Quadratic LP Score (`S(v, s)`)
Every resting order inside the reward spread band `v = rewardsMaxSpread / 100` earns a quadratic spread multiplier:

$$S(v, s) = \left(\frac{v - s}{v}\right)^2, \quad 0 \le s < v$$

where `s = |mid - order_price|`. Polymarket aggregates both sides of the book (`Q_one`, `Q_two`) and applies the two-sided minimum rule:

$$Q_{\min} = \begin{cases} \max(\min(Q_1, Q_2),\; Q_1 / 3,\; Q_2 / 3), & 0.10 \le \text{mid} \le 0.90 \\ \min(Q_1, Q_2), & \text{otherwise} \end{cases}$$

Your estimated daily reward share is:

$$\text{EstDailyUSD} = \text{PoolPerDay} \times \frac{Q_{\text{ours}}}{Q_{\text{ours}} + Q_{\text{book}}}$$

### 2. Why `$0.99/day` Pays `$0.00` (00:00 UTC Forfeiture Cliff)
- If `quote_shares < max(rewardsMinSize, min_order_size)` -> **`scoring=false`**, effective payout is **`$0.00`**.
- If `scoring=true` **and** `EstDailyUSD < $1.00` -> Polymarket forfeits payouts below `$1.00` at midnight UTC (`00:00 UTC`), so effective payout is **`$0.00`**.
- `polyshield_check.py` solves directly for **`MINBK$1`**: the exact minimum USD bankroll needed to clear **both** `rewardsMinSize` and `$1.00/day` on the live book.

### 3. Local Silent Assassin Detection (`--diff-baseline`)
Between any two saved snapshots (`--save-baseline` -> `--diff-baseline`), the tool flags:
- `MIN_SIZE_HIKE`: `rewardsMinSize` increased (smaller resting bids silently drop to `scoring=false`).
- `POOL_HALTED`: Daily reward pool dropped to `$0.00` (`-100%`), verified via `/rewards/markets/<condition_id>?sponsored=true`.
- `POOL_CUT_30PCT`: Daily reward pool cut by `>= 30%`.
- `MAX_SPREAD_TIGHTENED`: `rewardsMaxSpread` narrowed by `>= 0.05c` (outer resting orders fall to zero score).

---

## 中文简要说明

### 为什么需要 PolyShield Check？
很多 Polymarket LP 流动性做市玩家明明把双边限价单挂在盘口里，却在第二天发现到账奖励是 **`$0.00`**。常见原因不是“系统延迟”，而是三个可验证的微观结构陷阱：

1. **UTC 00:00 `<$1.00/天` 奖励清零悬崖 (`FORFEITED_LT_1USD`)**：Polymarket 每日单笔/汇总低于 `$1.00` 的 LP 奖励不予发放，次日 UTC 00:00 直接归零。小资金在拥挤大池里算出来 `$0.29/天`，实际到手是 `$0.00`。
2. **`rewardsMinSize` 暗调陷阱 (`FAIL_MIN_SIZE` / `MIN_SIZE_HIKE`)**：池子把最小计分股数从 `20 -> 50` 或 `50 -> 100` 甚至 `1000` 股后，原有的小挂单依然留在盘口承担逆向选择（被新闻打穿）风险，但计分状态已静默变成 **`scoring=false`**（收益 `$0.00`）。
3. **72 小时剧烈波动 (`[ANTI-007] 72h_range <= 3.0c`)**：表面日池很高、72 小时振幅却达到 `10c–26c` 的新闻/体育池，一次单边扫单就能吃掉数周做市收益。

### 常用命令（完全本地、无需钱包、无需私钥、零依赖）

```bash
# 扫描当前热门 LP 奖池（按 $250 本金检查是否触发 <$1/天清零、minSize 不达标、72h 波动超标）
python polyshield_check.py --bankroll 250 --limit 60

# 深度体检单个 Polymarket 市场或事件 slug（支持直接粘贴 Polymarket 网址）
python polyshield_check.py --check-slug h100-average-rental-price-in-march-2027 --bankroll 500

# 本地“静默刺客”对比：先存基线，过几小时/隔天再 diff，抓出 minSize 上调、奖池削减 >=30% 和停发 -100%
python polyshield_check.py --save-baseline baseline-prev.json
python polyshield_check.py --diff-baseline baseline-prev.json --save-baseline baseline-curr.json
```

### 在线工具与自动监控
- **免费网页计算器 & 静默刺客榜单**：https://polyshield-radar.mazhouyi0.workers.dev
- **免费 Telegram 每日频道**：https://t.me/PolyShieldRadar
- **15 分钟全自动 Pro 预警机器人**：https://t.me/PolyShieldRadarAlertBot?start=pro

---

## Running Offline Unit Tests / 运行离线单元测试

The test suite uses 100% mocked HTTP (zero network requests):

```bash
pytest -v tests/test_polyshield_check.py
```

## Security & Privacy Model / 安全与隐私边界
- Strictly public **HTTP GET** requests to `clob.polymarket.com` and `gamma-api.polymarket.com`.
- Never reads wallet addresses, private keys, browser extensions, `.env` files, or API secrets.
- Never signs transactions or submits orders.
- Single-file Python 3.10+ stdlib source (`polyshield_check.py`) — easy to inspect line-by-line before running.

## Custom Engineering & Integration / 定制开发与风控接入
Need a custom Polymarket LP risk monitor, Silent Assassin parameter-drift pipeline, UMA resolution-rule auditor, non-custodial execution guardrail, or MCP integration for your desk or trading bot?

- **Email**: `mazhouyi0@gmail.com`
- **X**: [@mzhuy71431](https://x.com/mzhuy71431)
- **Scope**: Strictly non-custodial analytics, monitoring, and tooling (zero wallet custody / zero private-key handling).

## Disclaimer / 免责声明
Informational market-microstructure analytics only. Not financial advice. Polymarket LP parameters and live orderbook depth change continuously.

## License
MIT License — see [LICENSE](LICENSE).
