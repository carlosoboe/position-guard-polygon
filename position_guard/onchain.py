"""On-chain Aave v3 health-factor monitor (no subgraph, no API key).

Calls ``Pool.getUserAccountData(address)`` through any JSON-RPC endpoint, so
the numbers are exactly what the protocol itself computes: no raw-unit or
price-conversion issues, no stale subgraph data.

Usage (inside the position-guard repo, from the project root):

    python -m position_guard.onchain check --address 0xYOUR --chain polygon
    python -m position_guard.onchain watch --address 0xYOUR --chain polygon \
        --interval 300 --telegram

Environment variables (all optional):

    POSITION_GUARD_ADDRESS   default for --address (comma-separated for several)
    POSITION_GUARD_CHAIN     default for --chain (default: polygon)
    RPC_URL                  override the public RPC endpoint of the main --chain
                             (recommended: an Alchemy / Infura / QuickNode URL)
    RPC_URL_ETHEREUM, RPC_URL_POLYGON, ...   same, for one specific chain
    POOL_ADDRESS, POOL_ADDRESS_<CHAIN>       override the Aave v3 Pool address
    Several chains: add @chain to an address, e.g. 0xABC...@ethereum
    POSITION_GUARD_LEVELS    alert levels as 5 comma-separated health factors:
                             liquidation,danger,critical,warning,watch
                             (default 1.0,1.12,1.25,1.40,1.60)
    TELEGRAM_BOT_TOKEN       enable Telegram alerts (with --telegram)
    TELEGRAM_CHAT_ID         chat that receives alerts (the owner). The name
                             YOUR_PRIVATE_TELEGRAM_CHAT_ID is accepted too: set
                             only one of them
    POSITION_GUARD_STEP_DOWN alert whenever HF falls this much since the last alert
    POSITION_GUARD_STEP_UP   alert whenever HF rises this much since the last alert
                             (0 disables). Unset = zone defaults, tighter near
                             liquidation: HF>1.40 -0.03/+0.10, 1.25-1.40 -0.02/+0.05,
                             below 1.25 -0.01/+0.03
    POSITION_GUARD_STEP_ZONES  your own zones, "upper:down/up" comma-separated, last
                             one "max", e.g.
                             "1.2:0.01/0.01,1.5:0.03/0.05,2:0.05/0.10,3:0.25/0.25,max:0.30/0.30"
                             (a zone applies when HF <= its upper bound)
    Bot commands (while `watch --telegram` runs): send /health to the bot to get
    the current health factor. Only your chat (TELEGRAM_CHAT_ID) and chats listed
    in --notify are answered. Disable with --no-commands.
    Escalation when HF is very low (your own wallets only):
    POSITION_GUARD_CALL_BELOW          HF at or below which to escalate (default 1.10)
    POSITION_GUARD_CALL_EVERY_MINUTES  repeat while still below (default 30)
    PUSHOVER_TOKEN, PUSHOVER_USER   Pushover emergency alert: loud, bypasses the
                             silent switch / Focus, repeats until you acknowledge it
    POSITION_GUARD_STATE_FILE  where the last alert of each wallet is saved so it
                             survives restarts (default /data/position_guard_state.json
                             when /data exists, else ./position_guard_state.json;
                             "none" = keep in memory only). Mount a volume on /data.
    POSITION_GUARD_REF_ASSET   reference asset for the liquidation price shown in your
                             alerts: CoinGecko id (default "bitcoin"; "none" = off)
    POSITION_GUARD_REF_LABEL   label for it (default BTC)
    POSITION_GUARD_NOTIFY    extra recipients, "0xADDR=CHATID,0xADDR2=CHATID2":
                             alerts for that address also go to that chat
                             (same as repeating --notify ADDR=CHATID)

Only depends on ``httpx`` (already a dependency of position-guard).
Not financial advice. Always confirm against app.aave.com before acting.
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import sys
import threading
import time
from dataclasses import asdict, dataclass

import httpx

# Aave v3 Pool contracts (verify against the Aave address book / docs).
CHAINS: dict[str, dict[str, str]] = {
    "ethereum": {
        "pool": "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2",
        "rpc": "https://ethereum-rpc.publicnode.com",
    },
    "polygon": {
        "pool": "0x794a61358D6845594F94dc1DB02A252b5b4814aD",
        "rpc": "https://polygon-bor-rpc.publicnode.com",
    },
    "arbitrum": {
        "pool": "0x794a61358D6845594F94dc1DB02A252b5b4814aD",
        "rpc": "https://arbitrum-one-rpc.publicnode.com",
    },
    "optimism": {
        "pool": "0x794a61358D6845594F94dc1DB02A252b5b4814aD",
        "rpc": "https://optimism-rpc.publicnode.com",
    },
    "avalanche": {
        "pool": "0x794a61358D6845594F94dc1DB02A252b5b4814aD",
        "rpc": "https://avalanche-c-chain-rpc.publicnode.com",
    },
}

# keccak256("getUserAccountData(address)")[:4]
SELECTOR = "bf92857c"
BASE_DECIMALS = 10**8  # Aave v3 base currency is USD with 8 decimals
HF_DECIMALS = 10**18
MAX_UINT256 = 2**256 - 1
ADDRESS_RE = re.compile(r"^0x[0-9a-fA-F]{40}$")

# Alert levels: (upper bound of HF, inclusive; level name), checked in order.
#
# Aave v3 facts these are based on (aave.com/help/borrowing/liquidations and
# the LiquidationLogic contract): a position becomes liquidatable at HF < 1.0;
# between 0.95 and 1.0 a liquidator may repay up to 50% of the debt, at or
# below 0.95 up to 100%, and the borrower also pays a liquidation bonus on the
# seized collateral.
#
# HF falls roughly in proportion to collateral price, so a fall of
# (1 - 1/HF) in collateral value reaches liquidation (debt held stable):
#   1.60 -> -37%   1.40 -> -29%   1.25 -> -20%   1.12 -> -11%   1.00 -> 0%
# The defaults warn early enough to act before a fast market move.
DEFAULT_BOUNDS = (1.00, 1.12, 1.25, 1.40, 1.60)
LEVEL_NAMES = ("liquidation", "danger", "critical", "warning", "watch")
SEVERITY = {"healthy": 0, "watch": 1, "warning": 2, "critical": 3, "danger": 4, "liquidation": 5}
HYSTERESIS = 0.03  # HF must clear a boundary by this much to count as recovered
REMIND_FROM = "critical"  # re-send alerts at this severity or worse


def load_bounds() -> tuple[float, ...]:
    raw = os.environ.get("POSITION_GUARD_LEVELS", "").strip()
    if not raw:
        return DEFAULT_BOUNDS
    try:
        vals = tuple(float(x) for x in raw.split(","))
    except ValueError:
        vals = ()
    if len(vals) != 5 or any(a >= b for a, b in zip(vals, vals[1:])) or vals[0] < 1.0:
        log("POSITION_GUARD_LEVELS invalid (need 5 ascending numbers, first >= 1.0); using defaults")
        return DEFAULT_BOUNDS
    return vals


BOUNDS = DEFAULT_BOUNDS  # resolved in main() after env is known

# HF step alerts: (HF at or below, (step down, step up)); the last row is the catch-all.
STEP_ZONES = ((1.25, (0.01, 0.03)), (1.40, (0.02, 0.05)), (float("inf"), (0.03, 0.10)))


def _env_float(name: str) -> float | None:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return None
    try:
        v = float(raw)
        if v < 0:
            raise ValueError
        return v
    except ValueError:
        log(f"{name} invalid ({raw!r}); using zone default")
        return None


def load_step_zones() -> tuple:
    raw = os.environ.get("POSITION_GUARD_STEP_ZONES", "").strip()
    if not raw:
        return STEP_ZONES
    try:
        zones = []
        for item in raw.split(","):
            bound_s, _, steps = item.strip().partition(":")
            down_s, _, up_s = steps.partition("/")
            bound = float("inf") if bound_s.strip().lower() in ("max", "inf") else float(bound_s)
            zones.append((bound, (float(down_s), float(up_s))))
        ok = (
            zones
            and zones[-1][0] == float("inf")
            and all(a[0] < b[0] for a, b in zip(zones, zones[1:]))
            and all(d >= 0 and u >= 0 for _, (d, u) in zones)
        )
        if not ok:
            raise ValueError
        return tuple(zones)
    except ValueError:
        log("POSITION_GUARD_STEP_ZONES invalid (use upper:down/up,... ending in max:down/up); using defaults")
        return STEP_ZONES


ACTIVE_ZONES = STEP_ZONES  # resolved in main()


def steps_for(hf: float) -> tuple[float, float]:
    """(step_down, step_up) for the current HF; env vars override the zones."""
    down, up = next(v for bound, v in ACTIVE_ZONES if hf <= bound)
    d, u = _env_float("POSITION_GUARD_STEP_DOWN"), _env_float("POSITION_GUARD_STEP_UP")
    return (down if d is None else d), (up if u is None else u)


def redact(text: str, rpc_url: str) -> str:
    """Remove the RPC URL (it may embed an API key) from error text."""
    host = rpc_url.split("//", 1)[-1].split("/", 1)[0]
    return text.replace(rpc_url, f"<rpc {host}>")


class OnChainError(RuntimeError):
    """RPC call failed or returned something unexpected."""


@dataclass
class AccountData:
    address: str
    chain: str
    collateral_usd: float
    debt_usd: float
    available_borrow_usd: float
    liquidation_threshold: float  # fraction, e.g. 0.825
    ltv: float  # fraction
    health_factor: float | None  # None = no debt (infinite)
    level: str
    margin_usd: float | None  # weighted collateral - debt; None if no debt


def classify(hf: float | None) -> str:
    if hf is None:
        return "healthy"
    for bound, name in zip(BOUNDS, LEVEL_NAMES):
        if hf <= bound:
            return name
    return "healthy"


def effective_level(prev: str | None, hf: float | None) -> str:
    """Level with hysteresis: gets worse immediately, but only improves once HF
    clears the boundary by HYSTERESIS. Stops repeated alerts when HF hovers
    around a boundary."""
    raw = classify(hf)
    if prev is None or hf is None or SEVERITY[raw] >= SEVERITY[prev]:
        return raw
    bound = BOUNDS[LEVEL_NAMES.index(prev)]  # upper bound of the previous level
    return raw if hf > bound + HYSTERESIS else prev


def _encode_call(address: str) -> str:
    return "0x" + SELECTOR + address.lower().removeprefix("0x").rjust(64, "0")


def decode_account_data(result: str, address: str, chain: str) -> AccountData:
    """Decode the 6 x uint256 return value of getUserAccountData."""
    raw = result.removeprefix("0x")
    if len(raw) < 6 * 64:
        raise OnChainError(f"unexpected RPC result length: {len(raw)}")
    words = [int(raw[i * 64 : (i + 1) * 64], 16) for i in range(6)]
    collateral, debt, available, liq_thr, ltv, hf_raw = words
    hf = None if hf_raw == MAX_UINT256 else hf_raw / HF_DECIMALS
    collateral_usd = collateral / BASE_DECIMALS
    debt_usd = debt / BASE_DECIMALS
    threshold = liq_thr / 10_000
    margin = None if debt == 0 else collateral_usd * threshold - debt_usd
    return AccountData(
        address=address,
        chain=chain,
        collateral_usd=collateral_usd,
        debt_usd=debt_usd,
        available_borrow_usd=available / BASE_DECIMALS,
        liquidation_threshold=threshold,
        ltv=ltv / 10_000,
        health_factor=hf,
        level=classify(hf),
        margin_usd=margin,
    )


class OnChainAaveClient:
    def __init__(
        self,
        chain: str = "polygon",
        rpc_url: str | None = None,
        pool: str | None = None,
        timeout: float = 15.0,
        transport: httpx.BaseTransport | None = None,
        primary: bool = True,
    ) -> None:
        if chain not in CHAINS:
            raise OnChainError(f"unsupported chain '{chain}' (use: {', '.join(CHAINS)})")
        self.chain = chain
        # RPC_URL / POOL_ADDRESS apply to the main --chain only; other chains use
        # RPC_URL_<CHAIN> / POOL_ADDRESS_<CHAIN> (e.g. RPC_URL_ETHEREUM) or defaults.
        suffix = chain.upper()
        self.rpc_url = (rpc_url or os.environ.get(f"RPC_URL_{suffix}")
                        or (os.environ.get("RPC_URL") if primary else None)
                        or CHAINS[chain]["rpc"])
        self.pool = (pool or os.environ.get(f"POOL_ADDRESS_{suffix}")
                     or (os.environ.get("POOL_ADDRESS") if primary else None)
                     or CHAINS[chain]["pool"])
        self.timeout = timeout
        self._transport = transport

    def get_account(self, address: str) -> AccountData:
        if not ADDRESS_RE.match(address):
            raise OnChainError(f"invalid address: {address!r}")
        payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "eth_call",
            "params": [{"to": self.pool, "data": _encode_call(address)}, "latest"],
        }
        kwargs: dict = {"timeout": self.timeout}
        if self._transport is not None:
            kwargs["transport"] = self._transport
        try:
            with httpx.Client(**kwargs) as client:
                resp = client.post(self.rpc_url, json=payload)
                resp.raise_for_status()
                body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise OnChainError(redact(f"RPC request failed: {exc}", self.rpc_url)) from None
        if "error" in body:
            raise OnChainError(redact(f"RPC error: {body['error']}", self.rpc_url))
        result = body.get("result")
        if not isinstance(result, str) or result in ("0x", ""):
            raise OnChainError("empty RPC result (wrong chain or pool address?)")
        return decode_account_data(result, address, self.chain)


# ---------------------------------------------------------------------------
# Alert text + Telegram
# ---------------------------------------------------------------------------


class State:
    """Last alert of each wallet (HF, level, time), saved to a JSON file so a restart or
    redeploy does not forget the reference. Thread-safe; manual /health never writes here."""

    def __init__(self, path: str | None) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.data: dict[str, dict] = {}
        self._warned = False
        self.loaded = 0
        if path:
            try:
                with open(path, encoding="utf-8") as fh:
                    raw = json.load(fh)
                if isinstance(raw, dict):
                    self.data = {k: v for k, v in raw.items() if isinstance(v, dict)}
                    self.loaded = len(self.data)
            except FileNotFoundError:
                pass
            except (OSError, ValueError) as exc:
                log(f"state: could not read {path} ({type(exc).__name__}); starting empty")

    def get(self, key: str) -> dict:
        with self.lock:
            return dict(self.data.get(key, {}))

    def update(self, key: str, **fields) -> None:
        with self.lock:
            self.data.setdefault(key, {}).update(fields)
            self._save()

    def _save(self) -> None:
        if not self.path:
            return
        try:
            d = os.path.dirname(self.path)
            if d:
                os.makedirs(d, exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.data, fh, indent=1)
            os.replace(tmp, self.path)
        except OSError as exc:
            if not self._warned:
                log(f"state: cannot write {self.path} ({type(exc).__name__}); "
                    "last-alert memory will be lost on restart")
                self._warned = True


def state_path() -> str | None:
    raw = os.environ.get("POSITION_GUARD_STATE_FILE", "").strip()
    if raw.lower() in ("none", "off"):
        return None
    if raw:
        return raw
    return "/data/position_guard_state.json" if os.path.isdir("/data") else "position_guard_state.json"


def _ago(ts: float) -> str:
    sec = max(0, int(time.time() - ts))
    if sec < 90:
        return "just now"
    if sec < 5400:
        return f"{round(sec / 60)} min ago"
    if sec < 172800:
        return f"{sec / 3600:.1f} h ago"
    return f"{sec / 86400:.0f} d ago"


def step_pair(anchor: float, hf: float) -> tuple[float, float]:
    """(down, up) steps. The tighter of the zone of the last alert and the zone of the
    current HF wins, so a threshold never silently becomes wider because HF moved
    into a looser zone."""
    d1, u1 = steps_for(anchor)
    d2, u2 = steps_for(hf)
    return min(d1, d2), min(u1, u2)


ADVICE = {
    "liquidation": "Liquidators can take your collateral right now. Repay or add collateral immediately.",
    "danger": "Very close to liquidation. Add collateral or repay now.",
    "critical": "A sharp market move could liquidate you. Top up or repay today.",
    "warning": "Plan a top-up or partial repay soon.",
    "watch": "Keep an eye on it.",
    "healthy": "Nothing to do.",
}
LEVEL_EMOJI = {"healthy": "🟢", "watch": "🔵", "warning": "🟡", "critical": "🟠",
               "danger": "🔴", "liquidation": "🚨"}

COINGECKO_PRICE_URL = "https://api.coingecko.com/api/v3/simple/price"
_REF_CACHE: dict = {"key": "", "ts": 0.0, "price": None}


def reference_price() -> tuple[str, float] | None:
    """(label, USD price) of the reference asset (default BTC), cached 60 s.
    None when disabled or when CoinGecko cannot be reached."""
    cg = os.environ.get("POSITION_GUARD_REF_ASSET", "bitcoin").strip().lower()
    if cg in ("", "none", "off"):
        return None
    label = os.environ.get("POSITION_GUARD_REF_LABEL", "").strip() or (
        "BTC" if cg == "bitcoin" else cg.upper())
    now = time.time()
    if _REF_CACHE["key"] == cg and _REF_CACHE["price"] and now - _REF_CACHE["ts"] < 60:
        return label, _REF_CACHE["price"]
    try:
        r = httpx.get(COINGECKO_PRICE_URL, params={"ids": cg, "vs_currencies": "usd"}, timeout=8.0)
        r.raise_for_status()
        price = float(r.json()[cg]["usd"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        log("reference price unavailable (CoinGecko); alert sent without it")
        return None
    _REF_CACHE.update(key=cg, ts=now, price=price)
    return label, price


def _short(addr: str) -> str:
    return f"{addr[:6]}…{addr[-4:]}"


def alert_text(a: AccountData, previous: str | None = None, prev_hf: float | None = None,
               ref: tuple[str, float] | None = None) -> str:
    """One-line plain text (logs, CLI)."""
    hf = "no debt" if a.health_factor is None else f"{a.health_factor:.2f}"
    head = f"[{a.level.upper()}] Aave v3 on {a.chain} ({_short(a.address)}): HF {hf}."
    if a.health_factor is None:
        return head + " You have no borrows, so there is nothing to liquidate."
    margin = (f"~${a.margin_usd:,.0f} of breathing room"
              if a.margin_usd is not None and a.margin_usd > 0 else "no breathing room left")
    drop = max(0.0, 1 - 1 / a.health_factor) * 100
    fall = f" A ~{drop:.0f}% fall in collateral value would reach liquidation." if drop > 0 else ""
    if ref and a.health_factor > 1:
        fall += f" {ref[0]} now ${ref[1]:,.0f}; liquidation at ~${ref[1] / a.health_factor:,.0f}."
    prev = f" (was {previous})" if previous else ""
    if prev_hf is not None:
        arrow = "▼ fell" if a.health_factor < prev_hf else "▲ rose"
        prev = f" {arrow} from {prev_hf:.2f}."
    return (f"{head}{prev} Collateral ${a.collateral_usd:,.0f}, debt ${a.debt_usd:,.0f}, "
            f"{margin}.{fall} {ADVICE[a.level]}")


def format_html(a: AccountData, previous: str | None = None, prev_hf: float | None = None,
                ref: tuple[str, float] | None = None, manual: bool = False,
                last_alert: dict | None = None) -> str:
    """Telegram message (HTML parse mode): level colour, line breaks, bold values.
    manual=True marks a /health reply (it never changes the alert reference)."""
    e = html.escape
    emoji = LEVEL_EMOJI.get(a.level, "⚪")
    was = f" <i>(was {e(previous)})</i>" if previous else ""
    lines = []
    if manual:
        lines.append("📋 <i>Manual check (does not affect alerts)</i>")
    lines += [
        f"{emoji} <b>{e(a.level.upper())}</b>{was} · Aave v3 · {e(a.chain)}",
        f"👛 <code>{_short(a.address)}</code>",
        "",
    ]
    if a.health_factor is None:
        lines += [
            "✅ No borrows: nothing to liquidate",
            f"💰 Collateral <b>${a.collateral_usd:,.0f}</b>",
        ]
        return "\n".join(lines)
    hf = a.health_factor
    change = ""
    if prev_hf is not None:
        change = f"   {'▼ fell' if hf < prev_hf else '▲ rose'} from {prev_hf:.2f}"
    lines.append(f"❤️ Health factor <b>{hf:.2f}</b>{change}")
    lines.append(f"💰 Collateral <b>${a.collateral_usd:,.0f}</b>")
    lines.append(f"🏦 Debt <b>${a.debt_usd:,.0f}</b>")
    if a.margin_usd is not None and a.margin_usd > 0:
        lines.append(f"🛟 Room left <b>~${a.margin_usd:,.0f}</b>")
    lines.append("")
    if hf <= 1:
        lines.append("🚨 <b>Liquidatable right now</b>")
    else:
        drop = (1 - 1 / hf) * 100
        lines.append(f"📉 Liquidation if collateral falls <b>~{drop:.0f}%</b>")
        if ref:
            label, price = ref
            icon = "₿" if label.upper() == "BTC" else "🪙"
            lines.append(f"{icon} {e(label)} now <b>${price:,.0f}</b> → liquidated at ≈ "
                         f"<b>${price / hf:,.0f}</b>")
            lines.append(f"<i>assumes all your collateral moves like {e(label)}; debt stable</i>")
    if last_alert and isinstance(last_alert.get("anchor"), (int, float)):
        when = f" · {_ago(last_alert['ts'])}" if isinstance(last_alert.get("ts"), (int, float)) else ""
        lines += ["", f"🔔 Last alert sent at HF <b>{last_alert['anchor']:.2f}</b>{when}"]
    lines += ["", f"💬 {ADVICE[a.level]}"]
    return "\n".join(lines)


def owner_chat_id() -> str:
    """Your own chat ID: TELEGRAM_CHAT_ID, or YOUR_PRIVATE_TELEGRAM_CHAT_ID as an alias."""
    return (os.environ.get("TELEGRAM_CHAT_ID") or os.environ.get("YOUR_PRIVATE_TELEGRAM_CHAT_ID") or "").strip()


def send_telegram(text: str, chat_id: str | None = None, as_html: bool = False) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = chat_id or owner_chat_id()
    if not token or not chat_id:
        log("telegram: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID (or YOUR_PRIVATE_TELEGRAM_CHAT_ID) not set, skipping")
        return False
    payload: dict = {"chat_id": chat_id, "text": text}
    if as_html:
        payload["parse_mode"] = "HTML"
        payload["disable_web_page_preview"] = True
    try:
        r = httpx.post(f"https://api.telegram.org/bot{token}/sendMessage",
                       json=payload, timeout=15.0)
        r.raise_for_status()
        return True
    except httpx.HTTPStatusError as exc:
        if as_html and exc.response.status_code == 400:
            # Telegram rejected the formatting: resend as plain text so the alert is never lost.
            return send_telegram(html.unescape(re.sub(r"<[^>]+>", "", text)), chat_id)
        log(f"telegram: send failed (HTTP {exc.response.status_code})")
        return False
    except httpx.HTTPError as exc:
        # Do not print the URL: it contains the bot token.
        log(f"telegram: send failed ({type(exc).__name__})")
        return False


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


# ---------------------------------------------------------------------------
# Telegram bot commands (/health)
# ---------------------------------------------------------------------------

HELP_TEXT = "Commands:\n/health - current health factor of your wallet(s)\n/help - this message"


def build_allowed(targets: list[tuple[str, str]], notify: dict[str, list[str]],
                  no_copy: bool) -> dict[str, list[str]]:
    """chat_id -> list of 'addr@chain' that chat may query."""
    allowed: dict[str, list[str]] = {}
    owner = owner_chat_id()
    if owner:
        allowed[owner] = [f"{a}@{c}" for a, c in targets if not (no_copy and target_key(a, c) in notify)]
    for addr, chain in targets:
        for chat in notify.get(target_key(addr, chain), []):
            lst = allowed.setdefault(chat, [])
            if f"{addr}@{chain}" not in lst:
                lst.append(f"{addr}@{chain}")
    return allowed


def handle_update(upd: dict, allowed: dict[str, list[str]], get_client, reply,
                  own: set[str] | None = None, state: "State | None" = None) -> None:
    """Answer one Telegram update. get_client(chain) -> OnChainAaveClient;
    reply(chat_id, text, as_html=False) sends the answer. `own` = 'addr@chain'
    specs that are yours (they get the BTC reference price); None = all."""
    msg = upd.get("message") or {}
    text = (msg.get("text") or "").strip()
    chat = str((msg.get("chat") or {}).get("id", ""))
    if not text.startswith("/") or not chat:
        return
    cmd = text.split()[0].split("@")[0].lower()
    if chat not in allowed:
        reply(chat, f"This chat is not authorized. Your chat ID is {chat} "
                    "(send it to the owner to be added).")
        return
    if cmd in ("/start", "/help"):
        reply(chat, HELP_TEXT)
    elif cmd in ("/health", "/salud", "/status"):
        parts = []
        ref = None
        ref_done = False
        for spec in allowed[chat]:
            addr, _, chain = spec.partition("@")
            try:
                data = get_client(chain).get_account(addr)
            except OnChainError as exc:
                parts.append(f"⚠️ <code>{_short(addr)}</code> ({html.escape(chain)}): "
                             f"could not read — {html.escape(str(exc))}")
                continue
            use_ref = own is None or spec in own
            if use_ref and not ref_done:
                ref, ref_done = reference_price(), True
            last = state.get(target_key(addr, chain)) if state else None
            parts.append(format_html(data, ref=ref if use_ref else None, manual=True,
                                     last_alert=last))  # read-only: /health never saves state
        reply(chat, "\n\n".join(parts) or "No wallets are configured for this chat.", True)
    else:
        reply(chat, "Unknown command.\n" + HELP_TEXT)


def command_loop(allowed: dict[str, list[str]], get_client, stop: threading.Event,
                 own: set[str] | None = None, state: "State | None" = None) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    base = f"https://api.telegram.org/bot{token}"
    try:
        httpx.post(f"{base}/setMyCommands", timeout=15.0, json={"commands": [
            {"command": "health", "description": "Current health factor"},
            {"command": "help", "description": "List commands"},
        ]})
    except httpx.HTTPError:
        pass
    offset = None
    warned_conflict = False
    log("bot commands enabled: /health")
    while not stop.is_set():
        try:
            payload: dict = {"timeout": 25, "allowed_updates": ["message"]}
            if offset is not None:
                payload["offset"] = offset
            r = httpx.post(f"{base}/getUpdates", json=payload, timeout=35.0)
            if r.status_code == 409:
                if not warned_conflict:
                    log("bot commands: another program is reading this bot's updates "
                        "(webhook or second poller); /health will not work")
                    warned_conflict = True
                stop.wait(30)
                continue
            r.raise_for_status()
            for upd in r.json().get("result", []):
                offset = upd["update_id"] + 1
                handle_update(upd, allowed, get_client,
                              lambda c, t, h=False: send_telegram(t, c, h), own, state)
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            # Never print the exception text: it contains the bot token in the URL.
            log(f"bot commands: poll failed ({type(exc).__name__})")
            stop.wait(10)


# ---------------------------------------------------------------------------
# Escalation: Pushover emergency alert
# ---------------------------------------------------------------------------


def _env_num(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        log(f"{name} invalid; using {default}")
        return default


def escalation_channels() -> list[str]:
    ch = []
    if os.environ.get("PUSHOVER_TOKEN") and os.environ.get("PUSHOVER_USER"):
        ch.append("pushover")
    return ch


def escalate(hf: float, chain: str, every_minutes: float) -> list[str]:
    """Emergency push. Returns the channels that accepted the request.
    Failures are logged by exception type only (URLs/bodies may hold secrets)."""
    done = []
    spoken = (f"Alert. Your Aave health factor on {chain} is {hf:.2f}. "
              "Liquidation risk. Check your position now.")
    token, puser = os.environ.get("PUSHOVER_TOKEN"), os.environ.get("PUSHOVER_USER")
    if token and puser:
        try:
            r = httpx.post("https://api.pushover.net/1/messages.json", timeout=20.0, data={
                "token": token, "user": puser, "title": f"AAVE HF {hf:.2f}",
                "message": spoken, "priority": 2, "retry": 60,
                "expire": int(min(max(every_minutes, 1) * 60, 10800)), "sound": "siren",
            })
            r.raise_for_status()
            done.append("pushover")
        except httpx.HTTPError as exc:
            log(f"escalation: Pushover failed ({type(exc).__name__})")
    return done


def cmd_test_call(args: argparse.Namespace) -> int:
    ch = escalation_channels()
    if not ch:
        print("No escalation channel configured (set PUSHOVER_TOKEN and PUSHOVER_USER).")
        return 1
    print("channels configured:", ", ".join(ch))
    done = escalate(1.05, args.chain, 30)
    print("accepted by:", ", ".join(done) or "none (see log)")
    return 0 if done else 1


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _addresses(arg: list[str] | None) -> list[str]:
    raw = arg or [os.environ.get("POSITION_GUARD_ADDRESS", "")]
    out = [a.strip() for chunk in raw for a in chunk.split(",") if a.strip()]
    if not out:
        raise SystemExit("error: provide --address or set POSITION_GUARD_ADDRESS")
    return out


def split_spec(spec: str, default_chain: str) -> tuple[str, str]:
    """'0xADDR' or '0xADDR@chain' -> (address, chain)."""
    addr, _, chain = spec.strip().partition("@")
    chain = (chain or default_chain).strip().lower()
    if not ADDRESS_RE.match(addr):
        raise SystemExit(f"error: invalid address {addr!r}")
    if chain not in CHAINS:
        raise SystemExit(f"error: unsupported chain {chain!r} (use: {', '.join(CHAINS)})")
    return addr, chain


def target_key(addr: str, chain: str) -> str:
    return f"{addr.lower()}@{chain}"


def parse_notify(items: list[str] | None, default_chain: str):
    """Parse ADDR[@chain]=CHATID entries (CLI flags + POSITION_GUARD_NOTIFY env).
    Returns ({target_key: [chat ids]}, [(addr, chain), ...])."""
    raw = list(items or [])
    raw += [x for x in os.environ.get("POSITION_GUARD_NOTIFY", "").split(",") if x.strip()]
    out: dict[str, list[str]] = {}
    targets: list[tuple[str, str]] = []
    for item in raw:
        spec, sep, chat = item.strip().partition("=")
        chat = chat.strip()
        if not sep or not re.fullmatch(r"-?\d+", chat):
            raise SystemExit(f"error: bad --notify value {item!r} (use 0xADDRESS[@chain]=CHAT_ID)")
        addr, chain = split_spec(spec, default_chain)
        key = target_key(addr, chain)
        if key not in out:
            targets.append((addr, chain))
        chats = out.setdefault(key, [])
        if chat not in chats:
            chats.append(chat)
    return out, targets


def make_client_factory(default_chain: str):
    cache: dict[str, OnChainAaveClient] = {}

    def get(chain: str) -> OnChainAaveClient:
        if chain not in cache:
            cache[chain] = OnChainAaveClient(chain, primary=(chain == default_chain))
        return cache[chain]

    return get


def cmd_check(args: argparse.Namespace) -> int:
    get_client = make_client_factory(args.chain)
    ref = None if args.json_out else reference_price()
    rc = 0
    for spec in _addresses(args.address):
        addr, chain = split_spec(spec, args.chain)
        try:
            data = get_client(chain).get_account(addr)
        except OnChainError as exc:
            log(f"{addr} ({chain}): ERROR {exc}")
            rc = 1
            continue
        if args.json_out:
            print(json.dumps(asdict(data), indent=2))
        else:
            print(alert_text(data, ref=ref))
    return rc


def cmd_watch(args: argparse.Namespace) -> int:
    get_client = make_client_factory(args.chain)
    notify, notify_targets = parse_notify(args.notify, args.chain)
    targets: list[tuple[str, str]] = []
    seen: set[str] = set()
    sources = list(args.address or [])
    if not sources and not notify:
        sources = [os.environ.get("POSITION_GUARD_ADDRESS", "")]
    for spec in _addresses(sources) if sources else []:
        addr, chain = split_spec(spec, args.chain)
        if target_key(addr, chain) not in seen:
            seen.add(target_key(addr, chain))
            targets.append((addr, chain))
    for addr, chain in notify_targets:  # watch every address that has a recipient
        if target_key(addr, chain) not in seen:
            seen.add(target_key(addr, chain))
            targets.append((addr, chain))
    if not targets:
        raise SystemExit("error: provide --address / --notify or set POSITION_GUARD_ADDRESS")
    call_below = _env_num("POSITION_GUARD_CALL_BELOW", 1.10)
    call_every = _env_num("POSITION_GUARD_CALL_EVERY_MINUTES", 30)
    channels = escalation_channels()
    last_escal: dict[str, float] = {}
    if channels:
        log(f"escalation: {', '.join(channels)} when HF <= {call_below:.2f}, "
            f"repeating every {call_every:g} min (your own wallets only)")
    else:
        log("escalation: not configured (no emergency push)")
    state = State(state_path())
    stop_event = threading.Event()
    if args.telegram and not args.once and not args.no_commands \
            and os.environ.get("TELEGRAM_BOT_TOKEN"):
        allowed = build_allowed(targets, notify, args.no_copy)
        own = {f"{a}@{c}" for a, c in targets if target_key(a, c) not in notify}
        threading.Thread(target=command_loop, args=(allowed, get_client, stop_event, own, state),
                         daemon=True).start()
    last_level: dict[str, str] = {}
    last_sent: dict[str, float] = {}
    anchors: dict[str, float] = {}
    failures: dict[str, int] = {}
    restored = 0
    for addr0, chain0 in targets:  # restore the last alert of each wallet
        k0 = target_key(addr0, chain0)
        st = state.get(k0)
        if isinstance(st.get("anchor"), (int, float)):
            anchors[k0] = float(st["anchor"])
            restored += 1
        if st.get("level") in SEVERITY:
            last_level[k0] = st["level"]
        if isinstance(st.get("ts"), (int, float)):
            last_sent[k0] = float(st["ts"])
    per_chain: dict[str, int] = {}
    for _, c in targets:
        per_chain[c] = per_chain.get(c, 0) + 1
    summary = ", ".join(f"{n} on {c}" for c, n in per_chain.items())
    hosts = ", ".join(sorted({get_client(c).rpc_url.split("//", 1)[-1].split("/", 1)[0]
                              for _, c in targets}))
    log(f"watching {summary} every {args.interval}s via {hosts}")
    log("step zones (HF <= : down/up): " + ", ".join(
        f"{'max' if b == float('inf') else b}: {d}/{u}" for b, (d, u) in ACTIVE_ZONES))
    if os.environ.get("POSITION_GUARD_STEP_DOWN") or os.environ.get("POSITION_GUARD_STEP_UP"):
        log("NOTE: POSITION_GUARD_STEP_DOWN/STEP_UP are set and OVERRIDE the zones: "
            f"down={os.environ.get('POSITION_GUARD_STEP_DOWN') or 'zone'}, "
            f"up={os.environ.get('POSITION_GUARD_STEP_UP') or 'zone'}")
    log("levels (HF <=): " + ", ".join(f"{n} {b:.2f}" for n, b in zip(LEVEL_NAMES, BOUNDS)))
    log(f"state: {state.path or 'memory only'}; restored the last alert of {restored} "
        f"of {len(targets)} wallet(s)")
    if args.telegram:
        # Startup ping: proves the service is running this command and that
        # Telegram is configured. Deliberately omits the RPC URL (may hold a key).
        send_telegram(
            f"position-guard started: watching {summary}, every {args.interval}s. "
            f"Last-alert memory restored for {restored} of {len(targets)} wallet(s)"
            + ("" if state.path else " (memory only: lost on restart)") + "."
        )
    try:
        while True:
            for addr, chain in targets:
                key = target_key(addr, chain)
                try:
                    data = get_client(chain).get_account(addr)
                    failures[key] = 0
                except OnChainError as exc:
                    failures[key] = failures.get(key, 0) + 1
                    log(f"{addr} ({chain}): ERROR {exc} (failure #{failures[key]})")
                    # Tell the user once if monitoring has silently stopped working.
                    if failures[key] == 3 and args.telegram:
                        send_telegram(f"position-guard cannot read {addr[:6]}…{addr[-4:]} "
                                      f"on {chain}: {exc}")
                    continue
                prev = last_level.get(key)
                level = effective_level(prev, data.health_factor)
                data.level = level
                hfv = data.health_factor
                hf = "no debt" if hfv is None else f"{hfv:.3f}"
                log(f"{addr[:8]}… ({chain}) HF={hf} level={level}")
                worse = (prev is None and level != "healthy") or (
                    prev is not None and SEVERITY[level] > SEVERITY[prev]
                )
                recovered = prev is not None and SEVERITY[level] < SEVERITY[prev]
                remind = (
                    args.remind_minutes > 0
                    and prev == level
                    and SEVERITY[level] >= SEVERITY[REMIND_FROM]
                    and time.time() - last_sent.get(key, 0) >= args.remind_minutes * 60
                )
                # HF step alerts, measured from the HF at the last alert sent to Telegram.
                step_from = None
                anchor = anchors.get(key)
                if hfv is not None and anchor is not None:
                    down, up = step_pair(anchor, hfv)
                    log(f"   last alert at HF {anchor:.3f}: next alert if HF <= {anchor - down:.3f} "
                        f"(step -{down}) or >= {anchor + up:.3f} (step +{up})")
                    if down > 0 and hfv <= anchor - down + 1e-9:
                        step_from = anchor
                    elif up > 0 and hfv >= anchor + up - 1e-9:
                        step_from = anchor
                first_reading = hfv is not None and anchor is None
                delivered = True
                if worse or remind or step_from is not None or (recovered and args.recoveries):
                    level_event = worse or (recovered and args.recoveries)
                    text = alert_text(
                        data,
                        prev if (prev != level and level_event) else None,
                        step_from if not level_event else None,
                    )
                    log("ALERT " + text)
                    if args.telegram:
                        friends = notify.get(key, [])
                        # BTC reference price only for your own wallets (a friend's
                        # collateral may not be BTC).
                        ref = reference_price() if key not in notify else None
                        msg = format_html(
                            data,
                            prev if (prev != level and level_event) else None,
                            step_from if not level_event else None,
                            ref,
                        )
                        results = []
                        if not (friends and args.no_copy):
                            results.append(send_telegram(msg, as_html=True))  # owner
                        for chat in friends:
                            results.append(send_telegram(msg, chat, True))
                        delivered = any(results)
                        if not delivered:
                            log(f"ALERT NOT DELIVERED for {addr[:8]}… ({chain}); will retry next poll")
                    if delivered:
                        last_sent[key] = time.time()
                        if hfv is not None:
                            anchors[key] = hfv
                        state.update(key, anchor=hfv, level=level, ts=last_sent[key])
                if first_reading and anchors.get(key) is None and hfv is not None:
                    anchors[key] = hfv  # first ever reading: steps count from here
                    state.update(key, anchor=hfv, level=level, ts=time.time())
                # Escalation (emergency push) for your own wallets only.
                if channels and hfv is not None and key not in notify:
                    if hfv > call_below + HYSTERESIS:
                        last_escal.pop(key, None)  # left the zone: re-arm
                    elif hfv <= call_below and \
                            time.time() - last_escal.get(key, 0) >= call_every * 60:
                        done = escalate(hfv, chain, call_every)
                        log(f"ESCALATION HF {hfv:.3f} ({chain}): {', '.join(done) or 'no channel accepted'}")
                        if done:
                            last_escal[key] = time.time()
                if delivered:
                    if last_level.get(key) != level and not (worse or remind or step_from is not None):
                        state.update(key, level=level)  # silent level change: keep it saved
                    last_level[key] = level
            if args.once:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        stop_event.set()
        log("stopped")
        return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="position_guard.onchain", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    tc = sub.add_parser("test-call", help="try the emergency push now")
    tc.add_argument("--chain", default="polygon")
    tc.set_defaults(func=cmd_test_call)
    for name in ("check", "watch"):
        sp = sub.add_parser(name)
        sp.add_argument("--address", action="append", help="wallet address (repeatable)")
        sp.add_argument("--chain", default=os.environ.get("POSITION_GUARD_CHAIN", "polygon"),
                        choices=sorted(CHAINS))
        if name == "check":
            sp.add_argument("--json-out", action="store_true")
            sp.set_defaults(func=cmd_check)
        else:
            sp.add_argument("--interval", type=int, default=300, help="seconds between polls")
            sp.add_argument("--telegram", action="store_true")
            sp.add_argument("--notify", action="append", metavar="ADDR=CHAT_ID",
                            help="also send alerts for ADDR to this Telegram chat "
                                 "(repeatable; the address is watched automatically)")
            sp.add_argument("--no-commands", action="store_true",
                            help="do not answer bot commands such as /health")
            sp.add_argument("--no-copy", action="store_true",
                            help="alerts for addresses given with --notify go ONLY to that "
                                 "chat, not to you")
            sp.add_argument("--recoveries", action="store_true", help="also alert on improvement")
            sp.add_argument("--once", action="store_true", help="single pass (for cron)")
            sp.add_argument("--remind-minutes", type=int, default=60,
                            help="re-send the alert this often while at critical or worse "
                                 "(0 = never; default 60)")
            sp.set_defaults(func=cmd_watch)
    args = p.parse_args(argv)
    global BOUNDS, ACTIVE_ZONES
    BOUNDS = load_bounds()
    ACTIVE_ZONES = load_step_zones()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
