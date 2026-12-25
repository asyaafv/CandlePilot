# CandlePilot

A local paper-trading agent built for Asya's Windows + LM Studio workflow. Includes a browser dashboard, deterministic strategies, replay, a strategy comparison lab, a local-model research assistant, and an official-SDK Webull sandbox adapter.

**This is a research prototype. It has no real-money mode. Neither the strategies nor model analysis have demonstrated a trading edge.** No account or deposit is required to use the built-in simulation.

## Bitcoin is outside the agent's authority

The user prohibits Bitcoin trading under all circumstances. `safety.py` now
validates every submitted order at the broker boundary. BTC/XBT aliases,
wrapped Bitcoin, nested Bitcoin underlyings, and Bitcoin quote/settlement
currencies are blocked. A fixed positive allowlist (currently SPY, QQQ, IWM)
also rejects unrecognized products, including Bitcoin-linked funds whose
tickers do not contain BTC. Dashboard settings and model output cannot disable
this policy. A mixed batch containing any prohibited order is rejected before
any broker submission.

Existing Bitcoin must never be sold, converted, transferred, pledged, or used
to finance the agent, including during a stop or liquidation. It is excluded
from the intended $1,000 agent allocation and performance/trailing-loss inputs.
The `agent_owned_positions` helper rejects any attempted assignment of Bitcoin
to the agent's managed inventory; ownership must come from reconciled fills.
The current worker still supports only a dedicated ETF sandbox account and
does not access or manage your crypto holdings. Live crypto execution and
agent-owned accounting are not implemented by this update.

This protection applies to **codex-agent**. Independent Qwen code or another
application is not controlled by this guard. Apply the same explicit Bitcoin
prohibition to that version before allowing it to access your accounts.

## Start on Windows

1. Install Python from https://www.python.org/downloads/windows/ if needed. Python 3.12 is recommended for the optional SDK dependencies; the simulator requires 3.11 or newer. Enable the Python launcher / PATH option during installation.
2. Extract the entire ZIP into a folder you own. Do not run from inside the ZIP.
3. Double-click **START.bat**. Keep the terminal window open. Your browser opens at http://127.0.0.1:8765.
4. Click **Start agent** to watch a historical replay. One candle advances each second. The starting dataset is **synthetic**, deliberately labeled throughout the app.
5. Pause, open **Strategy lab**, and click **Run comparison**. Inspect the evaluation results, not only development returns.

No packages are needed for the dashboard, simulation, CSV import, backtesting, or LM Studio connection. On macOS/Linux: `python3 app.py`. Use `python app.py --no-browser --port 8766` for another port.

## Connect LM Studio / Qwen

1. Load your model and start LM Studio's local server in the Developer tab.
2. In CandlePilot, open **Connections & limits → Test model connection**.
3. Optional: copy `.env.example` to `.env` and set `LM_STUDIO_MODEL` to your exact loaded model identifier. If you enabled LM Studio authentication, set `LM_STUDIO_TOKEN` too. Restart CandlePilot after any `.env` changes.
4. Use **Model research** to analyze the three strategy hypotheses and comparison results. Optionally paste a source excerpt and URL.
5. To add the model to trading decisions, pause the agent, enable **Require LM Studio review before each entry**, save, and restart the agent.

Each request is independent, uses a short system prompt, and allows up to 450 output tokens. Entry review includes only 12 candles. There is no growing LM Studio chat. If the model does not support structured JSON, is unavailable, times out, or returns invalid data, entries are blocked. The model never sizes orders or blocks exits.

**Research scope:** the model can explain rules, analyze experiment summaries, and propose further tests. This version does not give it a search engine, web browser, arbitrary code execution, or automatic strategy deployment. Source excerpts are user supplied; the app does not verify their provenance. Research output cannot modify the trading engine. This prevents a plausible model narrative from silently becoming executable trading code.

## Connect Webull PAPER trading

### Have a production key already? Verify it locally first

On the `codex-agent` branch, run `install-webull.bat`, then double-click
`CHECK_WEBULL_LIVE.bat`. Enter your production App Key and App Secret at the
hidden prompts. They are not saved by the script. Approve a device/2FA request
in Webull if requested. The SDK can cache an authentication token in ignored
`conf/live/`; keep that directory private too.

The check uses Webull's production endpoint only to list accessible account
types. Account IDs are masked. It cannot place orders or transfer funds.
Success establishes account-list access, not trading permissions or access to
market data. Do not send keys or full account IDs in chat.

For optional local persistence, copy `.env.live.example` to `.env.live` and
fill its `WEBULL_LIVE_APP_KEY` and `WEBULL_LIVE_APP_SECRET` fields locally.
The file is ignored by Git. Keep production credentials out of the original
`.env`: that file is for the existing sandbox worker. CLI equivalent:

```text
python preflight.py --environment live --prompt
```

The agreed live requirement is $1,000 starting agent capital and a persistent
$300 trailing loss trigger measured across the agent's assigned funds, after
fees and marked open positions. Example: peak $1,100 -> trigger $800. This is
an implementation requirement, not an active feature or guaranteed loss cap.
Live execution remains disabled pending the live adapter and risk controls.
My changes stay on `codex-agent`; Qwen's version should use a different branch.

### Sandbox setup

The optional adapter uses `webull-openapi-python-sdk==3.1.3` and hard-codes `api.sandbox.webull.com`. Do not enter live credentials. Use a dedicated **Individual Cash** sandbox account containing no unrelated positions or orders.

1. Double-click **install-webull.bat** to install the official SDK and timezone data into a virtual environment. Internet access is needed. Close/restart CandlePilot afterward.
2. In Webull's website, open your avatar → **Developer Console**. Switch the console to **paperTrade** and verify the paperTrade banner.
3. Apply for **OpenAPI for PaperTrade**, register an application with Market Data and Trading permissions, and generate a sandbox App Key and App Secret.
4. Copy `.env.example` to `.env`. Enter the sandbox App Key and App Secret locally. **Do not send them in chat.** Leave `WEBULL_ACCOUNT_ID` empty initially. Windows may hide filename extensions; make sure the file is `.env`, not `.env.txt`.
5. Restart CandlePilot. Pause the agent. Open Connections & limits → **Check sandbox connection**. The result lists your sandbox account IDs.
6. Copy the ID whose type is `CASH` and class is `INDIVIDUAL_CASH` to `WEBULL_ACCOUNT_ID` in `.env`. Restart again.
7. Click **Check sandbox connection** and **Import sandbox candles**. Historical and real-time API data may require a separate subscription. A subscription used in the Webull app is not necessarily sufficient for non-display API use. Sandbox prices can also be delayed or synthetic.
8. Save **Webull sandbox automation** as the mode. Choose SPY, QQQ, or IWM. The configured initial balance also acts as the maximum capital budget; the agent does not simply use the sandbox's large default balance.
9. Click **Start agent**. The worker checks about every 15 seconds, uses completed one-minute regular-session bars, and processes each candle at most once. Its window is weekdays 09:35–15:50 Eastern; fresh-data checks and broker regular-session order restrictions provide additional gates. This is not a complete exchange calendar/halts implementation.

Only whole-share, long ETF trades are supported. Orders are DAY limit orders in the core session. Accepted orders are **not** assumed to be filled. Working orders, including partial fills, block overlapping submissions. Manage stale working orders in Webull; this prototype does not automatically cancel/replace them. Positions can remain overnight.

**Stop behavior:** Pause immediately requests that future submissions stop. A request already sent to Webull may still execute. Pause does not cancel existing orders, liquidate positions, or continue automatic position monitoring; inspect and manage those in Webull. Closing your PC or the terminal also ends monitoring. There are no exchange-hosted protective stops in this version. Threshold exits are evaluated on completed candles, use limits, can remain unfilled, and cannot guarantee a maximum loss.

## Strategy rules

| Strategy | Entry | Exit |
|---|---|---|
| Trend follower | SMA(10) > SMA(30), no current position | SMA(10) ≤ SMA(30) |
| Channel breakout | Close above the preceding 20 candle highs | Close below the preceding 10 candle lows |
| Bullish engulfing | Previous candle bearish; current bullish body fully contains it; close > SMA(20) | After five holding bars or close < SMA(20) |

The model can veto a rule-based entry if enabled; it does not choose arbitrary symbols or invent executable strategies. The lab compares all three; it never selects a winner automatically.

These are **hypotheses**. Parameters are fixed, not advertised as optimized. The stop threshold and account limits apply in addition to strategy exits.

## Data and backtests

Import a single-symbol CSV through Strategy lab. Required headers:

```csv
time,open,high,low,close,volume
2025-01-02T14:30:00Z,100,101,99,100.5,12000
2025-01-02T14:31:00Z,100.5,101.5,100,101,15000
```

At least 61 rows, oldest first, unique timezone-aware timestamps, positive finite prices, coherent highs/lows. Use a consistent candle interval; supply data with known split/dividend treatment and trading sessions. The app validates candle structure and chronology but cannot establish provenance, detect all missing intervals, or resolve corporate actions for you. The synthetic sample is included as `data/synthetic_sample.csv`.

- Signals use completed candles. Replay fills occur at the **next candle open**, never earlier in the signal candle. No trade is made on the final candle's pending signal.
- A one-way aggregate cost assumption (default 10 bps) is added to buys and subtracted from sells. This is a simplified assumption, not measured liquidity. Try larger costs.
- Replay stops use the worse of the open or stop price when a candle crosses the stop; aggregate costs are also applied. This does not simulate an order book or all intrabar paths.
- Entry allocation defaults to 10% of equity, with no pyramiding, borrowing, or shorting. Only one symbol/position is active in a run.
- A 70/30 chronological split starts each segment with fresh cash; earlier prices can supply indicator warm-up, but positions do not cross the split. This is a fixed holdout comparison, not walk-forward optimization.
- The benchmark uses whole-share buy-and-hold at 100% exposure with entry and hypothetical closing costs. The strategy is allocation capped, so exposure differs. Dividends are not added separately. Open strategy positions remain marked at the last close without a hypothetical liquidation cost.
- Maximum drawdown includes marked open positions. A daily-loss threshold blocks entries for that session and triggers a next-open exit in replay. A drawdown threshold latches entry blocking for that replay. Losses can exceed thresholds due to gaps and execution delays.
- Results below 30 completed trades are flagged as insufficient evidence; 30 trades still do not establish an edge. Every comparison is recorded. Repeatedly tuning on the displayed evaluation period invalidates its use as an untouched test.
- LM Studio reviews are **not** included in historical backtests. Evaluate their effect separately with forward paper trading. Training-data knowledge can contaminate historical LLM evaluations.

## Persistence and recovery

`data/agent.sqlite3` stores replay state, settings, research, experiment summaries, decision events, and order intents. Replay resumes from its saved candle when started again. The application always launches **paused**.

Before any Webull submission, the intended client order ID is committed to SQLite. IDs are deterministic by account/symbol/candle/side. A timeout or unknown acknowledgement is marked uncertain. The next run queries the order by that ID; it never blindly retries. If Webull cannot confirm the outcome, the agent remains blocked. Inspect the account in Webull before any manual intervention. Never delete the database to evade an unresolved order.

Risk peaks and drawdown halts are keyed by sandbox account ID and persist across configuration changes. Reset replay does not reset broker risk history or order intents. Resetting Webull sandbox funds generates new account IDs; update `.env`. This is a dedicated-account prototype: external trades, deposits, splits, or withdrawals can invalidate assumptions and should be investigated before restarting.

Logs do not contain environment variables, API secrets, or raw SDK exceptions. Broker SDK logging is suppressed. Never commit `.env`, the database, logs, or token-cache files. The dashboard binds to loopback, checks Host/Origin, and requires a per-launch CSRF token for changes. It is not designed for remote hosting or access by untrusted local users.

## Tests and verification

From the extracted folder:

```text
python -m unittest discover -s tests -v
```

Tests cover look-ahead timing, deterministic signals, cost assumptions, gaps/stops, risk limits, input validation, persistent deduplication, ambiguous submissions, broker parsing, and HTTP request protection. Broker operations are mocked. Actual authenticated Webull calls and your LM Studio model require local verification on your PC; no sandbox fill or strategy profitability is claimed by those tests.

## Official references checked while building

- https://developer.webull.com/apis/docs/getting-started/
- https://developer.webull.com/apis/docs/authentication/IndividualApplicationAPI/
- https://developer.webull.com/apis/docs/trade-api/getting-started/
- https://developer.webull.com/apis/docs/market-data-api/getting-started/
- https://developer.webull.com/apis/docs/reference/account-balance.md
- https://developer.webull.com/apis/docs/reference/account-position.md
- https://developer.webull.com/apis/docs/reference/order-open.md
- https://developer.webull.com/apis/docs/reference/order-detail.md
- https://developer.webull.com/apis/docs/reference/historical-bars.md
- https://developer.webull.com/apis/docs/reference/common-order-place.md
- https://github.com/webull-inc/webull-openapi-python-sdk
- https://lmstudio.ai/docs/developer/openai-compat/structured-output

## What remains before any real-money implementation

This project intentionally contains no live-money switch. A separate implementation and review would need exchange calendars/halts, streaming quotes and order events, broker-hosted protection, robust cancellation/replacement policies, cash-settlement and instrument checks, alert delivery, broader failure recovery, and independently evaluated forward results. Local model fluency and paper profits are not sufficient grounds to authorize live trading.
