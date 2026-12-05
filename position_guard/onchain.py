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
    RPC_URL                  override the public RPC endpoint (recommended:
                             an Alchemy / Infura / QuickNode URL)
    POOL_ADDRESS             override the Aave v3 Pool contract address
    TELEGRAM_BOT_TOKEN       enable Telegram alerts (with --telegram)
    TELEGRAM_CHAT_ID         chat that receives alerts

Only depends on ``httpx`` (already a dependency of position-guard).
Not financial advice. Always confirm against app.aave.com before acting.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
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

# (upper bound of HF, level name), checked in order; mirrors the README table.
LEVELS = [
    (1.00, "liquidation"),
    (1.15, "critical"),
    (1.30, "warning"),
    (1.50, "watch"),
]
SEVERITY = {"healthy": 0, "watch": 1, "warning": 2, "critical": 3, "liquidation": 4}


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
    for bound, name in LEVELS:
        if hf <= bound:
            return name
    return "healthy"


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
    ) -> None:
        if chain not in CHAINS:
            raise OnChainError(f"unsupported chain '{chain}' (use: {', '.join(CHAINS)})")
        self.chain = chain
        self.rpc_url = rpc_url or os.environ.get("RPC_URL") or CHAINS[chain]["rpc"]
        self.pool = pool or os.environ.get("POOL_ADDRESS") or CHAINS[chain]["pool"]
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
            raise OnChainError(f"RPC request failed: {exc}") from exc
        if "error" in body:
            raise OnChainError(f"RPC error: {body['error']}")
        result = body.get("result")
        if not isinstance(result, str) or result in ("0x", ""):
            raise OnChainError("empty RPC result (wrong chain or pool address?)")
        return decode_account_data(result, address, self.chain)


# ---------------------------------------------------------------------------
# Alert text + Telegram
# ---------------------------------------------------------------------------


def alert_text(a: AccountData, previous: str | None = None) -> str:
    hf = "no debt" if a.health_factor is None else f"{a.health_factor:.2f}"
    head = f"[{a.level.upper()}] Aave v3 on {a.chain} ({a.address[:6]}…{a.address[-4:]}): HF {hf}."
    if a.health_factor is None:
        return head + " You have no borrows, so there is nothing to liquidate."
    margin = f"~${a.margin_usd:,.0f} of breathing room" if a.margin_usd is not None else ""
    advice = {
        "liquidation": "Liquidators can take your collateral right now. Repay or add collateral immediately.",
        "critical": "This is liquidation-adjacent. Top up or repay today.",
        "warning": "Plan a top-up or partial repay soon.",
        "watch": "Keep an eye on it.",
        "healthy": "Nothing to do.",
    }[a.level]
    prev = f" (was {previous})" if previous else ""
    return f"{head}{prev} Collateral ${a.collateral_usd:,.0f}, debt ${a.debt_usd:,.0f}, {margin}. {advice}"


def send_telegram(text: str) -> bool:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        log("telegram: TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set, skipping")
        return False
    try:
        r = httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text},
            timeout=15.0,
        )
        r.raise_for_status()
        return True
    except httpx.HTTPError as exc:
        # Do not print the URL: it contains the bot token.
        log(f"telegram: send failed ({type(exc).__name__})")
        return False


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _addresses(arg: list[str] | None) -> list[str]:
    raw = arg or [os.environ.get("POSITION_GUARD_ADDRESS", "")]
    out = [a.strip() for chunk in raw for a in chunk.split(",") if a.strip()]
    if not out:
        raise SystemExit("error: provide --address or set POSITION_GUARD_ADDRESS")
    return out


def cmd_check(args: argparse.Namespace) -> int:
    client = OnChainAaveClient(args.chain)
    rc = 0
    for addr in _addresses(args.address):
        try:
            data = client.get_account(addr)
        except OnChainError as exc:
            log(f"{addr}: ERROR {exc}")
            rc = 1
            continue
        if args.json_out:
            print(json.dumps(asdict(data), indent=2))
        else:
            print(alert_text(data))
    return rc


def cmd_watch(args: argparse.Namespace) -> int:
    client = OnChainAaveClient(args.chain)
    addrs = _addresses(args.address)
    last_level: dict[str, str] = {}
    failures: dict[str, int] = {}
    log(f"watching {len(addrs)} address(es) on {args.chain} every {args.interval}s via {client.rpc_url}")
    if args.telegram:
        # Startup ping: proves the service is running this command and that
        # Telegram is configured. Deliberately omits the RPC URL (may hold a key).
        send_telegram(
            f"position-guard started: watching {len(addrs)} address(es) on {args.chain}, "
            f"every {args.interval}s. You will be alerted when the health level gets worse."
        )
    try:
        while True:
            for addr in addrs:
                try:
                    data = client.get_account(addr)
                    failures[addr] = 0
                except OnChainError as exc:
                    failures[addr] = failures.get(addr, 0) + 1
                    log(f"{addr}: ERROR {exc} (failure #{failures[addr]})")
                    # Tell the user once if monitoring has silently stopped working.
                    if failures[addr] == 3 and args.telegram:
                        send_telegram(f"position-guard cannot read {addr[:6]}…{addr[-4:]} "
                                      f"on {args.chain}: {exc}")
                    continue
                prev = last_level.get(addr)
                hf = "no debt" if data.health_factor is None else f"{data.health_factor:.3f}"
                log(f"{addr[:8]}… HF={hf} level={data.level}")
                worse = prev is None and data.level != "healthy" or (
                    prev is not None and SEVERITY[data.level] > SEVERITY[prev]
                )
                recovered = prev is not None and SEVERITY[data.level] < SEVERITY[prev]
                if worse or (recovered and args.recoveries):
                    text = alert_text(data, prev)
                    log("ALERT " + text)
                    if args.telegram:
                        send_telegram(text)
                last_level[addr] = data.level
            if args.once:
                return 0
            time.sleep(args.interval)
    except KeyboardInterrupt:
        log("stopped")
        return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="position_guard.onchain", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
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
            sp.add_argument("--recoveries", action="store_true", help="also alert on improvement")
            sp.add_argument("--once", action="store_true", help="single pass (for cron)")
            sp.set_defaults(func=cmd_watch)
    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
