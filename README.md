# 🛡️ position-guard-polygon

Self-hosted **health-factor monitor for Aave v3**. It reads your position **directly from the Aave Pool contract** (no subgraph, no price feed, no API key beyond an optional RPC), tracks the health factor (HF), and warns you on **Telegram** before liquidators do. It runs on **Polygon, Ethereum, Arbitrum, Optimism and Avalanche**, and can watch several wallets, even on different chains, and route each wallet's alerts to its own owner.

[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Aave v3](https://img.shields.io/badge/Aave%20v3-on--chain-2EBAC6)](https://aave.com/)
[![Telegram](https://img.shields.io/badge/Telegram-alerts-26A5E4)](https://core.telegram.org/bots)

> ⚠️ **Not financial advice; not a liquidation service.** This tool only *reads* public data and tells you what it sees. It never touches your funds. Always confirm numbers against the protocol UI ([app.aave.com](https://app.aave.com)) before acting. Interest accrues every block, so small differences are normal.

This is a fork of [`pxlcrtiv/position-guard`](https://github.com/pxlcrtiv/position-guard) (MIT). The fork adds the on-chain monitor in [`position_guard/onchain.py`](position_guard/onchain.py) and everything documented below.

---

## Contents

- [Why a fork? (the subgraph problem)](#why-a-fork-the-subgraph-problem)
- [Features](#features)
- [Quickstart](#quickstart)
- [Command reference](#command-reference)
- [Watching several wallets and chains](#watching-several-wallets-and-chains)
- [Alert levels](#alert-levels)
- [Step alerts (every X points of HF)](#step-alerts-every-x-points-of-hf)
- [Telegram setup](#telegram-setup)
- [Who receives what (friends and privacy)](#who-receives-what-friends-and-privacy)
- [Bot commands](#bot-commands)
- [Emergency escalation (Pushover)](#emergency-escalation-pushover)
- [Environment variables](#environment-variables)
- [Deploying on Easypanel](#deploying-on-easypanel)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)
- [Original subgraph CLI](#original-subgraph-cli)
- [Security notes](#security-notes)
- [Credits and license](#credits-and-license)

---

## Why a fork? (the subgraph problem)

The upstream project reads positions from The Graph's **legacy hosted service** (`api.thegraph.com/subgraphs/name/...`). That service now rejects requests (`auth error: malformed API key`), so the original `position-guard watch` silently falls back to **bundled demo data**. It then reports a synthetic position (HF 1.12) that has nothing to do with your wallet.

Reading the subgraph also has accuracy issues: balances and prices come in raw units that need conversion, and subgraph data can be stale between interactions.

The on-chain monitor avoids all of that. It calls `Pool.getUserAccountData(address)` through a JSON-RPC endpoint, so the health factor is **exactly the number the protocol itself computes**, on any supported chain.

## Features

- 📡 **Live on-chain data**: one `eth_call` per wallet to the Aave v3 Pool. Needs only `httpx`.
- 🌐 **Multi-chain**: Ethereum, Polygon, Arbitrum, Optimism, Avalanche. Each address can be on its own chain (`0xABC…@ethereum`).
- 🚦 **Five alert levels** (`watch → warning → critical → danger → liquidation`) with hysteresis so a position hovering around a boundary does not spam you.
- 📉 **Step alerts**: a message every time HF moves a set number of points since your *last alert*, with tighter steps closer to liquidation (fully configurable zones).
- 💬 **Readable Telegram alerts**: colour-coded level (🟢🔵🟡🟠🔴🚨), one value per line, bold numbers, and the **Bitcoin price at which you would be liquidated** (configurable reference asset).
- 🔁 **Reminders** every hour while at *critical* or worse.
- 👥 **Per-wallet recipients**: watch a friend's wallet and send *his* alerts to *his* Telegram chat (optionally without sending you a copy).
- 🤖 **Bot commands**: send `/health` to your bot to get the current numbers on demand.
- 🚨 **Emergency escalation** (optional): a loud Pushover emergency alert that bypasses the iPhone silent switch when HF gets very low.
- 🔒 **Safe logging**: RPC URLs (which can contain API keys) and bot tokens never appear in logs or error messages.

## Quickstart

```bash
git clone https://github.com/carlosoboe/position-guard-polygon.git
cd position-guard-polygon
python -m venv .venv && source .venv/bin/activate
pip install -e .
```

**1. Read a position once**

```bash
python -m position_guard.onchain check --address 0xYourAddress --chain polygon
```

```
[WARNING] Aave v3 on polygon (0xYour…Addr): HF 1.36. Collateral $100,000, debt $60,000, ~$22,000 of breathing room. A ~26% fall in collateral value would reach liquidation. BTC now $95,000; liquidation at ~$69,853. Plan a top-up or partial repay soon.
```

Add `--json-out` for machine-readable output.

**2. Watch it and get Telegram alerts**

```bash
export TELEGRAM_BOT_TOKEN="123456789:ABC..."
export TELEGRAM_CHAT_ID="123456789"
python -m position_guard.onchain watch --address 0xYourAddress --chain polygon --interval 120 --telegram
```

You get a startup message right away, then alerts whenever the rules below fire.

**3. Sanity check against Aave**

Compare the first `check` output with [app.aave.com](https://app.aave.com) (health factor, collateral, debt). If they match, you can trust the alerts.

## Command reference

All commands are run as `python -m position_guard.onchain <command>` (inside a virtualenv that has the package installed).

### `check`: read the position(s) once

| Option | Description |
|---|---|
| `--address ADDR[@chain]` | Wallet to read. Repeatable. Falls back to `POSITION_GUARD_ADDRESS`. |
| `--chain CHAIN` | Default chain for addresses without `@chain` (default `polygon`, or `POSITION_GUARD_CHAIN`). |
| `--json-out` | Print the full result as JSON instead of one line. |

JSON fields: `address, chain, collateral_usd, debt_usd, available_borrow_usd, liquidation_threshold, ltv, health_factor, level, margin_usd`. `health_factor` and `margin_usd` are `null` when the wallet has no debt.

### `watch`: poll continuously and alert

| Option | Default | Description |
|---|---|---|
| `--address ADDR[@chain]` | env | Wallet to watch. Repeatable. Its alerts go to **you** (`TELEGRAM_CHAT_ID`). |
| `--notify ADDR[@chain]=CHAT_ID` | none | Also watch this wallet and send its alerts to that Telegram chat. Repeatable. |
| `--chain CHAIN` | `polygon` | Default chain for addresses without `@chain`. |
| `--interval SECONDS` | `300` | Seconds between polls. `60`–`120` is a good range. |
| `--telegram` | off | Send alerts to Telegram (needs the bot token). Without it, alerts only go to the log. |
| `--no-copy` | off | Alerts for `--notify` wallets go **only** to the friend, not to you. |
| `--no-commands` | off | Do not answer bot commands such as `/health`. |
| `--remind-minutes N` | `60` | Re-send the alert every N minutes while at *critical* or worse. `0` disables. |
| `--recoveries` | off | Also alert when the *level* improves (step-up alerts are controlled separately). |
| `--once` | off | Do a single pass and exit (for cron). |

### `test-call`: test the emergency push

```bash
python -m position_guard.onchain test-call
```

Sends a fake alert at HF 1.05 through every configured escalation channel and prints which ones accepted it.

## Watching several wallets and chains

Add `@chain` after any address. Without it, the `--chain` default is used.

```bash
python -m position_guard.onchain watch \
  --address 0xYOURS \
  --address 0xYOURS@ethereum \
  --notify 0xFRIEND@ethereum=987654321 \
  --chain polygon --interval 120 --telegram
```

- The same address on two chains is tracked as two independent targets.
- Addresses used in `--notify` are watched automatically; you do not need to repeat them in `--address`.
- The startup message and log show a summary such as `watching 2 on polygon, 1 on ethereum`.

**Supported chains and Pool contracts**

| Chain | Aave v3 Pool (default) | Default public RPC |
|---|---|---|
| `ethereum` | `0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2` | `ethereum-rpc.publicnode.com` |
| `polygon` | `0x794a61358D6845594F94dc1DB02A252b5b4814aD` | `polygon-bor-rpc.publicnode.com` |
| `arbitrum` | `0x794a61358D6845594F94dc1DB02A252b5b4814aD` | `arbitrum-one-rpc.publicnode.com` |
| `optimism` | `0x794a61358D6845594F94dc1DB02A252b5b4814aD` | `optimism-rpc.publicnode.com` |
| `avalanche` | `0x794a61358D6845594F94dc1DB02A252b5b4814aD` | `avalanche-c-chain-rpc.publicnode.com` |

Verify the addresses against the [Aave address book](https://aave.com/docs/resources/addresses) and override them with `POOL_ADDRESS[_<CHAIN>]` if needed. **On Ethereum only the main (Core) market is read.** Other Aave v3 instances on Ethereum (for example Prime or Horizon) use different Pool contracts. A wallet that only borrows there will show no position.

**RPC endpoints.** The public endpoints work for testing but can rate-limit. For production, create a free [Alchemy](https://www.alchemy.com/) (or Infura/QuickNode) app per chain and set:

```
RPC_URL=https://polygon-mainnet.g.alchemy.com/v2/<key>          # the main --chain
RPC_URL_ETHEREUM=https://eth-mainnet.g.alchemy.com/v2/<key>     # other chains
```

`RPC_URL` applies **only to the main `--chain`**. Other chains use `RPC_URL_<CHAIN>` or the public default, so a Polygon URL is never used for Ethereum by mistake.

## Alert levels

A wallet's level is based on its HF. A level applies when HF is **at or below** its limit.

| Level | HF at or below | A fall in collateral of about this much reaches liquidation* |
|---|---|---|
| 🔴 `liquidation` | 1.00 | 0% (liquidatable now) |
| 🔴 `danger` | 1.12 | ~11% |
| 🟠 `critical` | 1.25 | ~20% |
| 🟡 `warning` | 1.40 | ~29% |
| 🔵 `watch` | 1.60 | ~37% |
| 🟢 `healthy` | above 1.60 | more than 37% |

\*`1 − 1/HF`, assuming the debt stays stable and all collateral falls together.

**Aave background:** a position can be liquidated when HF < 1. Between 0.95 and 1.0 a liquidator may repay up to 50% of the debt; at or below 0.95, up to 100%. You also pay a liquidation bonus on the collateral that is seized. See Aave's [liquidation docs](https://aave.com/help/borrowing/liquidations).

**You get an alert when the level gets worse** (and on the very first reading if it is not healthy). Alerts at *critical* or worse repeat every `--remind-minutes` (default 60).

**Hysteresis:** the level improves only once HF clears the boundary by **0.03**. For example, from *warning* (≤1.40) it returns to *watch* only above 1.43. This stops repeated messages when HF hovers around a boundary.

Change the boundaries with five ascending numbers:

```
POSITION_GUARD_LEVELS=1.0,1.12,1.25,1.40,1.60   # liquidation,danger,critical,warning,watch
```

The first value must be at least 1.0. An invalid value is reported in the log and the defaults are used.

## Step alerts (every X points of HF)

Besides level changes, you get a message each time HF moves a set number of points **since your last alert**, down or up.

- The reference is the HF at the **last alert** (level change, step alert, or reminder), *not* the previous reading. A slow drift of 0.003 per poll still triggers once the total reaches the step.
- A reply to `/health` does **not** reset the reference.
- The reference lives in memory and restarts from the first reading after every restart or redeploy.

**Default zones** (the zone is chosen from the *current* HF; steps are tighter near liquidation):

| HF at or below | Alert on a fall of | Alert on a rise of |
|---|---|---|
| 1.25 | 0.01 | 0.03 |
| 1.40 | 0.02 | 0.05 |
| above 1.40 | 0.03 | 0.10 |

Example in the 1.25–1.40 zone: last alert at HF 1.40, so the next one comes at **1.38 or lower** or **1.45 or higher**. If you are alerted at 1.38, the new reference is 1.38 and the next alerts are at 1.36 or lower and 1.43 or higher.

**Custom zones:** `upper:down/up`, comma-separated, ending with `max`:

```
POSITION_GUARD_STEP_ZONES=1.2:0.01/0.01,1.5:0.03/0.05,2:0.05/0.10,3:0.25/0.25,max:0.30/0.30
```

**Fixed steps for every zone** override the zones. Set a value to `0` to disable that direction:

```
POSITION_GUARD_STEP_DOWN=0.05
POSITION_GUARD_STEP_UP=0.10
```

> If alerts seem to be missing, check the log. With the default `--interval` it prints one line per poll, for example:
> `last alert at HF 1.368: next alert if HF <= 1.348 (step -0.02) or >= 1.408 (step +0.04)`.
> At start it also prints the active zones, and warns if `STEP_DOWN`/`STEP_UP` are overriding them.

## What an alert looks like

Telegram alerts are formatted with line breaks, bold values and a colour per level:

```
🟠 CRITICAL (was warning) · Aave v3 · polygon
👛 0xCE6d…D1A2

❤️ Health factor 1.22   ▼ fell from 1.25
💰 Collateral $230,691
🏦 Debt $156,000
🛟 Room left ~$34,320

📉 Liquidation if collateral falls ~18%
₿ BTC now $95,000 → liquidated at ≈ $77,869
assumes all your collateral moves like BTC; debt stable

💬 A sharp market move could liquidate you. Top up or repay today.
```

| Level | Colour |
|---|---|
| healthy | 🟢 |
| watch | 🔵 |
| warning | 🟡 |
| critical | 🟠 |
| danger | 🔴 |
| liquidation | 🚨 |

**How the BTC price is calculated.** HF falls in proportion to collateral value, so liquidation happens when the price is `current price ÷ HF` (for example HF 1.22 and BTC at $95,000 gives $95,000 ÷ 1.22 ≈ $77,869). The figure assumes **all your collateral moves like BTC** and your debt stays stable (for example stablecoins). If part of your collateral is stablecoins or other assets, the real liquidation price is *lower* (further away), so the shown price is the cautious one.

- The reference price comes from CoinGecko (cached for 60 seconds). If it is unreachable, the alert is sent without that line.
- It is shown **only for your own wallets** (`--address`), not for friends' wallets (`--notify`), because a friend's collateral may not be BTC.
- Use another asset with `POSITION_GUARD_REF_ASSET` (a [CoinGecko id](https://www.coingecko.com/), e.g. `ethereum`) and `POSITION_GUARD_REF_LABEL`. Set `POSITION_GUARD_REF_ASSET=none` to turn the line off.

## Telegram setup

1. In Telegram, open **@BotFather**, send `/newbot`, and copy the **token**.
2. Open your new bot, press **Start**, and send it any message (a bot cannot message you before that).
3. Find your **chat ID**: the easiest way is to run the monitor, send `/health` to the bot from your chat, and read the chat ID in its reply, or message **@userinfobot**.
4. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`, then run `watch` with `--telegram`.

Test quickly:

```bash
python -c "from position_guard.onchain import send_telegram; print(send_telegram('position-guard test'))"
```

`True` means the message was delivered.

**iPhone sounds:** open the bot chat → tap its name → Notifications → Customize → pick a distinct sound. Make sure Telegram is allowed in your Focus modes. Telegram bots cannot override the silent switch; for that, use [Pushover](#emergency-escalation-pushover).

## Who receives what (friends and privacy)

| Message | Goes to |
|---|---|
| Alerts for your wallets (`--address`) | You |
| Alerts for `--notify` wallets | The friend **and** you (a copy) |
| Alerts for `--notify` wallets with `--no-copy` | The friend only |
| Startup message and "cannot read wallet" warning | You only |
| `/health` | Each chat sees only its own wallets |

Ask your friend to open the bot, press **Start**, and send `/health`. The bot replies with his chat ID if he is not authorized yet. Add it as `--notify 0xHIS_ADDRESS[@chain]=HIS_CHAT_ID`.

Only chats you configure can read position data. Any other chat gets a refusal that includes only its own chat ID.

## Bot commands

Available while `watch --telegram` is running (the commands are registered in the bot's `/` menu at startup):

| Command | Reply |
|---|---|
| `/health` (also `/salud`, `/status`) | The same formatted card as an alert, for each of your wallets: HF, level, collateral, debt, room left, % fall to liquidation and the BTC liquidation price (own wallets only). |
| `/help`, `/start` | List of commands. |

Notes:

- Only **one program** can read a bot's messages at a time. If another script or webhook uses the same bot token, the log says `another program is reading this bot's updates` and `/health` will not work. Use a separate bot for each program.
- Disable commands with `--no-commands`.

## Emergency escalation (Pushover)

Telegram bots cannot place calls or break through the silent switch. For a real alarm, the monitor supports [Pushover](https://pushover.net/) **emergency priority**: a loud siren that repeats every minute until you acknowledge it, and (on iOS, with Critical Alerts allowed) bypasses the silent switch and Focus. Pushover has a small one-time fee per platform.

1. Install the Pushover app and note your **User Key**.
2. At pushover.net, create an application to get an **API Token**.
3. Set `PUSHOVER_USER` and `PUSHOVER_TOKEN`.
4. On iPhone, allow **Critical Alerts** for Pushover (Settings → Notifications → Pushover).
5. Test: `python -m position_guard.onchain test-call`.

Behaviour:

- Triggers when HF is **at or below `POSITION_GUARD_CALL_BELOW`** (default `1.10`), immediately.
- Repeats every `POSITION_GUARD_CALL_EVERY_MINUTES` (default `30`) while it stays below.
- Re-arms when HF recovers above the limit + 0.03.
- Applies only to **your own wallets** (not to `--notify` wallets).

## Environment variables

All optional unless stated.

### Telegram

| Variable | Description |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Bot token from @BotFather. Needed for `--telegram` and bot commands. |
| `TELEGRAM_CHAT_ID` | Your own chat ID (the owner). Receives alerts for your wallets and copies of friends' alerts. |
| `POSITION_GUARD_NOTIFY` | Extra recipients, `0xADDR[@chain]=CHATID,0xADDR2=CHATID2`. Same as repeating `--notify`. |

### What to watch

| Variable | Default | Description |
|---|---|---|
| `POSITION_GUARD_ADDRESS` | none | Wallet(s) to watch, comma-separated, used when no `--address`/`--notify` is given. Supports `@chain`. |
| `POSITION_GUARD_CHAIN` | `polygon` | Default chain. |

### RPC and contracts

| Variable | Description |
|---|---|
| `RPC_URL` | RPC endpoint for the main `--chain`. Recommended: Alchemy/Infura/QuickNode. |
| `RPC_URL_ETHEREUM`, `RPC_URL_POLYGON`, `RPC_URL_ARBITRUM`, `RPC_URL_OPTIMISM`, `RPC_URL_AVALANCHE` | RPC endpoint for one specific chain. Takes priority over `RPC_URL`. |
| `POOL_ADDRESS` | Override the Aave v3 Pool address for the main chain. |
| `POOL_ADDRESS_<CHAIN>` | Same, for one specific chain (for example `POOL_ADDRESS_ETHEREUM`). |

### Alert message

| Variable | Default | Description |
|---|---|---|
| `POSITION_GUARD_REF_ASSET` | `bitcoin` | CoinGecko id of the asset used for the "liquidated at" price. `none` disables it. |
| `POSITION_GUARD_REF_LABEL` | `BTC` | Label shown in the message. |

### Alert rules

| Variable | Default | Description |
|---|---|---|
| `POSITION_GUARD_LEVELS` | `1.0,1.12,1.25,1.40,1.60` | Level boundaries: liquidation, danger, critical, warning, watch. |
| `POSITION_GUARD_STEP_ZONES` | see [Step alerts](#step-alerts-every-x-points-of-hf) | Custom zones `upper:down/up,...,max:down/up`. |
| `POSITION_GUARD_STEP_DOWN` | zone value | Fixed step for falls. Overrides zones. `0` disables. |
| `POSITION_GUARD_STEP_UP` | zone value | Fixed step for rises. Overrides zones. `0` disables. |

### Escalation

| Variable | Default | Description |
|---|---|---|
| `PUSHOVER_TOKEN` | none | Pushover application API token. |
| `PUSHOVER_USER` | none | Your Pushover user key. |
| `POSITION_GUARD_CALL_BELOW` | `1.10` | HF at or below which to escalate. |
| `POSITION_GUARD_CALL_EVERY_MINUTES` | `30` | Repeat interval while below. |

## Deploying on Easypanel

These settings were used with **Nixpacks** on [Easypanel](https://easypanel.io/). The monitor is a worker: it needs no domain or port.

1. In your project, click **+ Service → App**.
2. **Source → Github**: your fork (`<you>/position-guard-polygon`), branch `main`, build path `/`.
3. **Build → Nixpacks**, and set:
   - **Install Command**
     ```
     python -m venv --copies /opt/venv && . /opt/venv/bin/activate && pip install -e .
     ```
     (A plain `pip install -e .` fails with `pip: command not found`, because overriding the install step removes Nixpacks' virtualenv creation.)
   - **Start Command** (use the full venv path):
     ```
     /opt/venv/bin/python -m position_guard.onchain watch --address 0xYOURS --notify 0xFRIEND@ethereum=987654321 --chain polygon --interval 120 --telegram --no-copy
     ```
4. Click the **Save under the Build section** (the Source section has its own Save button).
5. **Environment** tab: add `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `RPC_URL`, and any others from [the table above](#environment-variables).
6. Click **Deploy**. Open the service **Logs** tab. You should see:
   ```
   watching 1 on polygon, 1 on ethereum every 120s via polygon-mainnet.g.alchemy.com, ...
   step zones (HF <= : down/up): ...
   levels (HF <=): liquidation 1.00, danger 1.12, ...
   ```
   and a "position-guard started" message in Telegram.

**Using the Console:** the Console shell uses the system Python, which lacks the project's packages. Always call the venv's interpreter, for example:

```bash
/opt/venv/bin/python -m position_guard.onchain check --address 0xYOURS --chain polygon
```

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `pip: command not found` during build | The custom Install Command replaced Nixpacks' venv step. Use the Install Command in [Deploying on Easypanel](#deploying-on-easypanel). |
| `ModuleNotFoundError: No module named 'httpx'` in the Console | You used the system `python`. Use `/opt/venv/bin/python`. |
| Logs show the boxed table, `bundled fixture` and `tick 1` | The **old** `position-guard watch` command is still running (demo data). The Start Command was not saved under the **Build** section, or the deploy did not rebuild. Check the `start` row of the Nixpacks box in the build log. |
| No alert although HF dropped | Compare with the log line `last alert at HF ...: next alert if ...`. Common cause: `POSITION_GUARD_STEP_DOWN`/`STEP_UP` set in the environment, overriding the zones. Also remember steps count from the *last alert* and the poll interval can delay detection. |
| First alert arrives right after every deploy | Expected: the first reading after a start counts as new when the level is not healthy. State is kept in memory. |
| Friend's wallet missing from the log | The Start Command has no `--notify`, the file was not deployed, or the line shows `(ethereum)` rather than his full address (only the first 8 characters of an address are logged). |
| `HF no debt` for a friend on Ethereum | He may not use the main Ethereum market, or has no borrow. Compare with app.aave.com. |
| `RPC request failed` or `empty RPC result` | Public RPC rate limit (set your own `RPC_URL[_<CHAIN>]`), wrong chain, or wrong Pool address. |
| `/health` does nothing, log says `another program is reading this bot's updates` | Another process uses the same bot token. Use a separate bot. |
| `send_telegram` returns `False` | Token or chat ID not set, or that person has not pressed **Start** on the bot. |
| Telegram silent at night | Allow Telegram in your Focus mode, or use [Pushover](#emergency-escalation-pushover). |

## Limitations

- **State is in memory.** After a restart the step reference and level start again from the first reading. There is no persistent history in the on-chain monitor.
- **One Pool per chain** (the main Aave v3 market). Other instances need `POOL_ADDRESS_<CHAIN>` (and may not be supported at all).
- **Totals only.** `getUserAccountData` returns totals in USD, so there are no per-asset liquidation prices in the on-chain monitor.
- The "% fall to liquidation" assumes stable debt and all collateral moving together. Real positions can be hit harder or softer.
- Alerts depend on the process, the RPC and the internet connection being up. Polling means a very fast move can be seen up to one interval late.
- Escalation covers **your** wallets only; friends would need their own setup.
- Telegram cannot ring your phone or override the silent switch.

## Original subgraph CLI

The upstream commands (`position-guard check|watch|demo|preview|history`) are still in the repo: Aave v3 and Compound v3 via The Graph with a bundled-fixture fallback, a threshold state machine in `position_guard/state.py`, optional LLM-written alerts, SQLite history and a static HTML preview. Their data source (The Graph's legacy hosted service) is down, so **live mode falls back to synthetic fixture data** and labels it `bundled fixture (demo/synthetic data)`. `position-guard demo` is still useful as an offline demo. For real monitoring use `python -m position_guard.onchain` as described above. See the [upstream README](https://github.com/pxlcrtiv/position-guard#readme) for those commands.

## Security notes

- Treat `TELEGRAM_BOT_TOKEN`, `PUSHOVER_TOKEN` and RPC URLs (Alchemy puts the key in the URL) as **secrets**. Keep them in the Environment tab, never in the repo, commits, chats or screenshots.
- The monitor hides RPC URLs and tokens in logs and error messages (only the RPC host is printed).
- It only reads public on-chain data, with no private keys, and cannot move funds.
- Alerts for a friend's wallet include his collateral and debt amounts, so get his consent. The address itself is public on-chain.
- Unauthorized Telegram chats cannot read any position data.

## Credits and license

Forked from [pxlcrtiv/position-guard](https://github.com/pxlcrtiv/position-guard). The on-chain monitor, multi-chain and recipient routing, alert rules, bot commands and escalation were added in this fork.

MIT. See [LICENSE](LICENSE).
