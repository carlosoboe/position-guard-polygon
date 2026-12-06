# 🛡️ position-guard-polygon

Self-hosted **health-factor monitor for Aave v3**. It reads your position directly from the Aave Pool contract (no subgraph, no price feed, no API key beyond an optional RPC), tracks the health factor (HF), and warns you on **Telegram** before liquidators do.

It runs on **Polygon, Ethereum, Arbitrum, Optimism and Avalanche**, can watch several wallets across different chains, and routes each wallet's alerts to its own owner.

[![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![Aave v3](https://img.shields.io/badge/Aave%20v3-on--chain-2EBAC6)](https://aave.com/)
[![Telegram](https://img.shields.io/badge/Telegram-alerts-26A5E4)](https://core.telegram.org/bots)

> ⚠️ **Not financial advice; not a liquidation service.** This tool only reads public data and tells you what it sees. It never touches your funds. Always confirm numbers against the protocol UI ([app.aave.com](https://app.aave.com)) before acting. Interest accrues every block, so small differences are normal.

This is a fork of [`pxlcrtiv/position-guard`](https://github.com/pxlcrtiv/position-guard) (MIT). The fork adds the on-chain monitor in [`position_guard/onchain.py`](position_guard/onchain.py).

---

## Contents

- [Why a fork?](#why-a-fork-the-subgraph-problem)
- [Features](#features)
- [Quickstart](#quickstart)
- [Command reference](#command-reference)
- [Watching several wallets and chains](#watching-several-wallets-and-chains)
- [Alert levels](#alert-levels)
- [Step alerts](#step-alerts-every-x-points-of-hf)
- [Telegram setup](#telegram-setup)
- [Who receives what](#who-receives-what-friends-and-privacy)
- [Bot commands](#bot-commands)
- [Emergency escalation](#emergency-escalation-pushover)
- [Environment variables](#environment-variables)
- [Deploying on Easypanel](#deploying-on-easypanel)
- [Troubleshooting](#troubleshooting)
- [Limitations](#limitations)
- [Original subgraph CLI](#original-subgraph-cli)
- [Security notes](#security-notes)
- [Credits and license](#credits-and-license)

---

## Why a fork? (the subgraph problem)

The upstream project reads positions from The Graph's legacy hosted service (`api.thegraph.com/subgraphs/name/...`). That service now rejects requests (`auth error: malformed API key`), so the original `position-guard watch` silently falls back to bundled demo data.

It then reports a synthetic position that has nothing to do with your wallet.

Reading the subgraph also has accuracy issues: balances and prices come in raw units that need conversion, and subgraph data can be stale between interactions.

The on-chain monitor avoids all of that. It calls `Pool.getUserAccountData(address)` through a JSON-RPC endpoint, so the health factor is exactly the number the protocol itself computes.

## Features

- 📡 **Live on-chain data:** one `eth_call` per wallet to the Aave v3 Pool.
- 🌐 **Multi-chain:** Ethereum, Polygon, Arbitrum, Optimism and Avalanche.
- 🚦 **Five alert levels:** watch, warning, critical, danger and liquidation.
- 📉 **Step alerts:** alerts whenever HF moves a configured amount since the last alert.
- 🔁 **Reminders:** every hour while at critical or worse.
- 👥 **Per-wallet recipients:** send a friend's wallet alerts directly to their Telegram chat.
- 🤖 **Bot commands:** send `/health` to get current numbers.
- 🚨 **Emergency escalation:** optional Pushover emergency alerts.
- 🔒 **Safe logging:** RPC URLs and bot tokens are not printed in logs or error messages.
- 🔐 **Private configuration:** wallet addresses, Telegram chat IDs and credentials can be stored in Easypanel environment variables rather than GitHub.

---

## Quickstart

### Install

```bash
git clone https://github.com/carlosoboe/position-guard-polygon.git
cd position-guard-polygon

python -m venv .venv
source .venv/bin/activate

pip install -e .
```

### 1. Read a position once

```bash
python -m position_guard.onchain check \
  --address 0xYourAddress \
  --chain polygon
```

Add `--json-out` for machine-readable output.

### 2. Watch and receive Telegram alerts

```bash
export TELEGRAM_BOT_TOKEN="YOUR_BOT_TOKEN"
export TELEGRAM_CHAT_ID="YOUR_CHAT_ID"

python -m position_guard.onchain watch \
  --address 0xYourAddress \
  --chain polygon \
  --interval 120 \
  --telegram
```

You get a startup message immediately, then alerts whenever the configured rules fire.

### 3. Compare against Aave

Compare the first `check` output with [app.aave.com](https://app.aave.com).

Check health factor, collateral and debt.

---

## Command reference

All commands use:

```bash
python -m position_guard.onchain <command>
```

### `check`: read a position once

| Option | Description |
|---|---|
| `--address ADDR[@chain]` | Wallet to read. Repeatable. Falls back to `POSITION_GUARD_ADDRESS`. |
| `--chain CHAIN` | Default chain for addresses without `@chain`. Default: polygon. |
| `--json-out` | Print full JSON output. |

JSON fields include:

`address, chain, collateral_usd, debt_usd, available_borrow_usd, liquidation_threshold, ltv, health_factor, level, margin_usd`.

### `watch`: poll continuously and alert

| Option | Default | Description |
|---|---|---|
| `--address ADDR[@chain]` | Environment | Wallet to watch. Repeatable. Alerts go to the owner. |
| `--notify ADDR[@chain]=CHAT_ID` | None | Additional wallet and Telegram recipient. Repeatable. |
| `--chain CHAIN` | polygon | Default chain. |
| `--interval SECONDS` | 300 | Seconds between polls. |
| `--telegram` | Off | Enable Telegram alerts. |
| `--no-copy` | Off | Send notification wallet alerts only to the configured recipient. |
| `--no-commands` | Off | Disable Telegram commands. |
| `--remind-minutes N` | 60 | Repeat critical alerts. Set to 0 to disable. |
| `--recoveries` | Off | Also alert when the health level improves. |
| `--once` | Off | Run once and exit. |

### `test-call`: test emergency notifications

```bash
python -m position_guard.onchain test-call
```

Sends a test alert through configured escalation channels.

---

## Watching several wallets and chains

Add `@chain` after an address. Without it, the default `--chain` is used.

Example:

```bash
python -m position_guard.onchain watch \
  --address 0xYOUR_ADDRESS \
  --notify 0xFRIEND_ADDRESS@ethereum=CHAT_ID \
  --notify 0xANOTHER_ADDRESS@polygon=CHAT_ID \
  --chain polygon \
  --interval 120 \
  --telegram \
  --no-copy
```

Important:

- The same address on two chains is tracked independently.
- Notification wallets are automatically added to monitoring targets.
- You do not need to repeat notification wallets in `--address`.
- Multiple `--notify` arguments are supported.
- The `POSITION_GUARD_NOTIFY` environment variable can also configure multiple recipients.
- Each notification entry can specify its own chain.

Example startup summary:

```text
watching 2 on polygon, 1 on ethereum every 120s via ...
```

### Supported chains and Pool contracts

| Chain | Aave v3 Pool |
|---|---|
| Ethereum | `0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2` |
| Polygon | `0x794a61358D6845594F94dc1DB02A252b5b4814aD` |
| Arbitrum | `0x794a61358D6845594F94dc1DB02A252b5b4814aD` |
| Optimism | `0x794a61358D6845594F94dc1DB02A252b5b4814aD` |
| Avalanche | `0x794a61358D6845594F94dc1DB02A252b5b4814aD` |

Verify addresses against the [Aave address book](https://aave.com/docs/resources/addresses).

On Ethereum, only the main Core market is read.

### RPC endpoints

Public RPC endpoints work for testing but can be rate-limited.

For production, consider Alchemy, Infura or QuickNode.

Environment variables:

```text
RPC_URL
RPC_URL_ETHEREUM
RPC_URL_POLYGON
RPC_URL_ARBITRUM
RPC_URL_OPTIMISM
RPC_URL_AVALANCHE
```

`RPC_URL` applies to the main `--chain`. Other chains use their specific RPC variable or the public default.

---

## Alert levels

A wallet's alert level is based on its health factor.

| Level | HF at or below |
|---|---:|
| 🔴 Liquidation | 1.00 |
| 🔴 Danger | 1.12 |
| 🟠 Critical | 1.25 |
| 🟡 Warning | 1.40 |
| 🔵 Watch | 1.60 |
| 🟢 Healthy | Above 1.60 |

Aave positions become liquidatable when HF falls below 1.

The approximate collateral price decline required to reach liquidation is:

`1 − 1/HF`

This assumes stable debt and all collateral moving together.

Alerts are sent when the level becomes worse and on the first reading if the position is not healthy.

Critical alerts and worse repeat every 60 minutes by default.

### Hysteresis

The level improves only after HF clears the previous boundary by 0.03.

For example, from warning (1.40), it returns to watch only above 1.43.

This avoids repeated alerts when HF moves around a boundary.

### Custom alert levels

```bash
POSITION_GUARD_LEVELS=1.0,1.12,1.25,1.40,1.60
```

The values represent:

`liquidation,danger,critical,warning,watch`

---

## Step alerts (every X points of HF)

Besides level changes, the monitor sends messages when HF moves a configured amount since the last alert.

The reference is the HF at the last alert, not the previous reading.

### Default zones

| HF at or below | Fall | Rise |
|---|---:|---:|
| 1.25 | 0.01 | 0.03 |
| 1.40 | 0.02 | 0.05 |
| Above 1.40 | 0.03 | 0.10 |

### Custom zones

```bash
POSITION_GUARD_STEP_ZONES=1.2:0.01/0.01,1.5:0.03/0.05,2:0.05/0.10,3:0.25/0.25,max:0.30/0.30
```

### Fixed steps

```bash
POSITION_GUARD_STEP_DOWN=0.05
POSITION_GUARD_STEP_UP=0.10
```

Set a value to `0` to disable that direction.

Fixed steps override the zone configuration.

---

## Telegram setup

1. Open Telegram and contact **@BotFather**.
2. Send `/newbot`.
3. Copy the bot token.
4. Open your new bot and press **Start**.
5. Send the bot a message.
6. Find your chat ID using `/health` or @userinfobot.
7. Configure the following environment variables:

```text
TELEGRAM_BOT_TOKEN
TELEGRAM_CHAT_ID
```

Never commit these values to GitHub.

### Test Telegram

```bash
python -c "from position_guard.onchain import send_telegram; print(send_telegram('position-guard test'))"
```

`True` means the message was delivered.

### iPhone sounds

Open the bot chat, tap its name, then Notifications → Customize.

Choose a distinct sound and ensure Telegram is allowed in your Focus modes.

Telegram bots cannot override the silent switch. For that, use Pushover.

---

## Who receives what (friends and privacy)

| Message | Recipient |
|---|---|
| Alerts for your wallets (`--address`) | Owner |
| Alerts for `--notify` wallets | Friend and owner |
| Alerts with `--no-copy` | Friend only |
| Startup message | Owner |
| Wallet read errors | Owner |
| `/health` | Each chat sees only its authorized wallets |

Friends must open the bot, press Start and send `/health`.

Add their wallet using:

```text
0xFRIEND_ADDRESS[@chain]=FRIEND_CHAT_ID
```

Only configured Telegram chats can read position data.

Unauthorized chats cannot access wallet information.

---

## Bot commands

Available while `watch --telegram` is running.

| Command | Description |
|---|---|
| `/health` | Current HF, collateral, debt and liquidation margin. |
| `/salud` | Alias for `/health`. |
| `/status` | Alias for `/health`. |
| `/help` | List commands. |
| `/start` | List commands. |

Only one program can read updates from a Telegram bot at a time.

If another program uses the same bot token, `/health` may stop working.

Use a separate bot for each program.

Disable commands with:

```bash
--no-commands
```

---

## Emergency escalation (Pushover)

Telegram cannot ring your phone or bypass the silent switch.

The monitor supports [Pushover](https://pushover.net/) emergency priority.

1. Install the Pushover app.
2. Obtain your User Key.
3. Create an application to obtain an API Token.
4. Configure:

```text
PUSHOVER_USER
PUSHOVER_TOKEN
```

5. On iPhone, allow Critical Alerts for Pushover.
6. Test:

```bash
python -m position_guard.onchain test-call
```

### Behaviour

- Triggers when HF is at or below `POSITION_GUARD_CALL_BELOW`.
- Default threshold: 1.10.
- Repeats every `POSITION_GUARD_CALL_EVERY_MINUTES`.
- Default repeat interval: 30 minutes.
- Re-arms when HF recovers above the limit plus 0.03.
- Applies only to your own wallets, not notification wallets.

---

## Environment variables

All configuration can be supplied through environment variables.

For Easypanel deployments, configure private values in the Easypanel **Environment** section.

Do not put real addresses, chat IDs, bot tokens or private RPC URLs in GitHub.

### Telegram

| Variable | Description |
|---|---|
| `TELEGRAM_BOT_TOKEN` | Private Telegram bot token from @BotFather. |
| `TELEGRAM_CHAT_ID` | Owner's Telegram chat ID. |
| `POSITION_GUARD_NOTIFY` | Additional notification wallets and chat IDs. |

`POSITION_GUARD_NOTIFY` supports comma-separated entries.

Format:

```text
0xADDRESS@ethereum=CHAT_ID,0xADDRESS@polygon=CHAT_ID
```

The chain is optional. If omitted, the default chain is used.

### What to watch

| Variable | Default | Description |
|---|---|---|
| `POSITION_GUARD_ADDRESS` | None | Main wallet address. Supports comma-separated addresses and `@chain`. |
| `POSITION_GUARD_CHAIN` | polygon | Default chain. |
| `POSITION_GUARD_INTERVAL` | 120 in the Easypanel startup script | Polling interval used by `scripts/start.sh`. |

### RPC and contracts

| Variable | Description |
|---|---|
| `RPC_URL` | RPC endpoint for the main chain. |
| `RPC_URL_ETHEREUM` | Ethereum RPC endpoint. |
| `RPC_URL_POLYGON` | Polygon RPC endpoint. |
| `RPC_URL_ARBITRUM` | Arbitrum RPC endpoint. |
| `RPC_URL_OPTIMISM` | Optimism RPC endpoint. |
| `RPC_URL_AVALANCHE` | Avalanche RPC endpoint. |
| `POOL_ADDRESS` | Override the Aave Pool for the main chain. |
| `POOL_ADDRESS_<CHAIN>` | Override the Pool for a specific chain. |

### Alert rules

| Variable | Default | Description |
|---|---|---|
| `POSITION_GUARD_LEVELS` | `1.0,1.12,1.25,1.40,1.60` | Alert level boundaries. |
| `POSITION_GUARD_STEP_ZONES` | Built-in zones | Custom step zones. |
| `POSITION_GUARD_STEP_DOWN` | Zone value | Fixed step for falls. |
| `POSITION_GUARD_STEP_UP` | Zone value | Fixed step for rises. |

### Escalation

| Variable | Default | Description |
|---|---|---|
| `PUSHOVER_TOKEN` | None | Pushover application token. |
| `PUSHOVER_USER` | None | Pushover user key. |
| `POSITION_GUARD_CALL_BELOW` | 1.10 | HF escalation threshold. |
| `POSITION_GUARD_CALL_EVERY_MINUTES` | 30 | Repeat interval. |

---

## Deploying on Easypanel

This project can run as a background worker using **Nixpacks** on [Easypanel](https://easypanel.io/).

It does not require a domain or public port.

The recommended setup keeps your private wallet addresses, Telegram chat IDs, Telegram bot token and RPC credentials out of GitHub.

### 1. Connect your GitHub repository

1. Open Easypanel.
2. Create a new App service.
3. Select **Source → GitHub**.
4. Select your `position-guard-polygon` repository.
5. Select the `main` branch.
6. Set the build path to `/`.

### 2. Configure Nixpacks

Under **Build → Nixpacks**, select Nixpacks.

Set the Install Command to:

```bash
python -m venv --copies /opt/venv && . /opt/venv/bin/activate && pip install -e .
```

Set the Start Command to:

```bash
bash /app/scripts/start.sh
```

Save the configuration using the **Save under Build** button.

Important: do not use the long Python command with private wallet addresses in the Start Command. The startup script reads the configuration from environment variables.

### 3. Create the startup script

The repository must contain:

```text
scripts/
    start.sh
```

The file should contain:

```bash
#!/usr/bin/env bash
set -euo pipefail

: "${POSITION_GUARD_ADDRESS:?POSITION_GUARD_ADDRESS is required}"
: "${TELEGRAM_BOT_TOKEN:?TELEGRAM_BOT_TOKEN is required}"
: "${TELEGRAM_CHAT_ID:?TELEGRAM_CHAT_ID is required}"

exec /opt/venv/bin/python -m position_guard.onchain watch \
  --address "$POSITION_GUARD_ADDRESS" \
  --chain "${POSITION_GUARD_CHAIN:-polygon}" \
  --interval "${POSITION_GUARD_INTERVAL:-120}" \
  --telegram \
  --no-copy
```

The script contains no personal wallet addresses, Telegram chat IDs or bot tokens.

It reads notification recipients directly from `POSITION_GUARD_NOTIFY`.

### 4. Configure private environment variables

Open the **Environment** tab in Easypanel.

Add the following variables.

| Variable | Value |
|---|---|
| `POSITION_GUARD_ADDRESS` | Your main wallet address |
| `POSITION_GUARD_CHAIN` | `polygon` |
| `POSITION_GUARD_INTERVAL` | `120` |
| `POSITION_GUARD_NOTIFY` | Comma-separated notification wallet and chat ID entries |
| `TELEGRAM_BOT_TOKEN` | Your private Telegram bot token |
| `TELEGRAM_CHAT_ID` | Your private Telegram chat ID |
| `RPC_URL` | Your Polygon RPC URL, if using a private RPC |
| `RPC_URL_ETHEREUM` | Your Ethereum RPC URL, if using a private RPC |

Example format for `POSITION_GUARD_NOTIFY` (use your own values only in Easypanel):

```text
0xADDRESS1@ethereum=CHAT_ID1,0xADDRESS2@polygon=CHAT_ID2
```

You can add as many notification wallets as needed.

Each entry can use a different chain and Telegram chat ID.

**Important:** Do not paste real values into this README or commit them to GitHub.

### 5. Deploy

1. Save the Environment configuration.
2. Confirm that the Start Command is `bash /app/scripts/start.sh`.
3. Save the Build configuration.
4. Trigger a fresh deployment.
5. Open the service Logs tab.

Expected startup summary for two Polygon wallets and one Ethereum wallet:

```text
watching 2 on polygon, 1 on ethereum every 120s via ...
```

You should then see individual wallet readings.

For example:

```text
0xMAIN... (polygon) HF=...
0xFRIEND... (ethereum) HF=...
0xANOTHER... (polygon) HF=...
```

The actual logs only display shortened wallet addresses.

### 6. Updating your configuration

You can change your monitoring configuration without editing the Python code or startup script.

To change your main wallet:

Edit `POSITION_GUARD_ADDRESS` in Easypanel.

To add or remove a notification wallet:

Edit `POSITION_GUARD_NOTIFY` in Easypanel.

To change your polling interval:

Edit `POSITION_GUARD_INTERVAL`.

To change the default chain:

Edit `POSITION_GUARD_CHAIN`.

Save the environment configuration and redeploy or restart the application so the new values are loaded.

### 7. Console commands

The Easypanel Console may use the system Python, which does not have the project dependencies installed.

Always use the virtual environment interpreter:

```bash
/opt/venv/bin/python -m position_guard.onchain check \
  --address 0xYOUR_ADDRESS \
  --chain polygon
```

To inspect the running process:

```bash
pgrep -af 'position_guard.onchain watch'
```

To inspect the complete process command:

```bash
PID=$(pgrep -f 'position_guard.onchain watch' | head -n1)
tr '\0' ' ' < /proc/$PID/cmdline
```

---

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `pip: command not found` during build | Use the custom Install Command documented above. |
| `ModuleNotFoundError: No module named 'httpx'` | Use `/opt/venv/bin/python`. |
| Old startup command still running | Check the Start Command under Build → Nixpacks, save the Build configuration and trigger a fresh deployment. |
| `scripts/start.sh` not found | Confirm the file exists in the repository under `scripts/start.sh` and that the deployment uses the correct branch and build path. |
| Main wallet missing | Check `POSITION_GUARD_ADDRESS` in Easypanel. |
| Notification wallet missing | Check `POSITION_GUARD_NOTIFY`, including commas, chain names and numeric chat IDs. |
| Only two wallets appear instead of three | Check the startup summary and ensure both notification entries are configured. |
| Wallet appears on the wrong chain | Add the correct `@chain` suffix to the notification entry. |
| No Telegram alerts | Check `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID`. Make sure the bot has been started. |
| `RPC request failed` | Check your RPC endpoint and rate limits. |
| `empty RPC result` | Check the chain and Pool address. |
| `/health` does nothing | Check whether another process is reading the same Telegram bot updates. |
| `send_telegram` returns `False` | Check Telegram credentials and recipient authorization. |
| First alert after deployment | Expected if the first reading is not healthy. State is held in memory. |
| Alerts seem to be missing | Check the step-alert reference and configured step thresholds. |

### Checking notification parsing

The following command tests whether multiple notification entries are parsed correctly:

```bash
/opt/venv/bin/python -c "
from position_guard.onchain import parse_notify

n, t = parse_notify([
    '0x1111111111111111111111111111111111111111@ethereum=123456789',
    '0x2222222222222222222222222222222222222222@polygon=987654321'
], 'polygon')

print('NOTIFY:', n)
print('TARGETS:', t)
"
```

The expected result is two notification targets, one Ethereum and one Polygon.

---

## Limitations

- **State is in memory.** After a restart, the step reference and level start again from the first reading.
- **One Pool per chain.** The main Aave v3 market is monitored.
- **Totals only.** `getUserAccountData` returns total collateral and debt in USD.
- The estimated percentage fall to liquidation assumes stable debt and all collateral moving together.
- Alerts depend on the process, RPC and internet connection being available.
- Polling means a fast market move can be detected up to one interval late.
- Emergency escalation covers your own wallets only.
- Telegram cannot ring your phone or override the silent switch.

---

## Original subgraph CLI

The upstream commands (`position-guard check`, `watch`, `demo`, `preview`, `history`) are still in the repository.

They use The Graph for Aave v3 and Compound v3, with bundled-fixture fallback, threshold state machine, optional LLM-written alerts, SQLite history and a static HTML preview.

The Graph's legacy hosted service is no longer reliable for this use case, so live mode may fall back to synthetic fixture data.

For real monitoring, use:

```bash
python -m position_guard.onchain
```

See the [upstream README](https://github.com/pxlcrtiv/position-guard#readme).

---

## Security notes

- Treat `TELEGRAM_BOT_TOKEN`, `PUSHOVER_TOKEN` and RPC URLs as secrets.
- Keep private configuration in the Easypanel Environment tab.
- Never commit actual wallet addresses, Telegram chat IDs, bot tokens or private RPC URLs to GitHub.
- The monitor hides RPC URLs and tokens in logs and error messages.
- It only reads public on-chain data.
- It does not contain wallet private keys and cannot move funds.
- Alerts for friends' wallets include collateral and debt information. Obtain their consent before monitoring their positions.
- Only authorized Telegram chats can access position data.

**Recommended configuration:** keep `scripts/start.sh` and the Python source code in GitHub, and keep all personal configuration in Easypanel.

---

## Credits and license

Forked from [pxlcrtiv/position-guard](https://github.com/pxlcrtiv/position-guard).

The on-chain monitor, multi-chain support, recipient routing, alert rules, bot commands and emergency escalation were added in this fork.

MIT License. See [LICENSE](LICENSE).
