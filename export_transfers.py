#!/usr/bin/env python3
"""Scan a Solana wallet's transaction history for direct SOL/SPL transfers."""

import argparse
import base64
import hashlib
import json
import os
import random
import struct
import time
from datetime import datetime, timezone
from decimal import Decimal

import requests

TOKEN_PROGRAM_ID = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
TOKEN_2022_PROGRAM_ID = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"

SYSTEM_PROGRAM_TRANSFER_TYPES = {"transfer", "transferWithSeed"}
TOKEN_PROGRAM_TRANSFER_TYPES = {"transfer", "transferChecked"}
IGNORED_PROGRAM_IDS = {"ComputeBudget111111111111111111111111111111"}
# Instructions that don't move value themselves but commonly precede a plain
# transfer: a durable-nonce advance (offline/cold-wallet signing), or creating
# the recipient's associated token account before sending SPL tokens to it.
IGNORABLE_INSTRUCTION_TYPES = {
    "system": {"advanceNonce"},
    "spl-associated-token-account": {"create", "createIdempotent"},
}

METAPLEX_METADATA_PROGRAM_ID = "metaqbxxUerdq28cj1RbAWkYQm3ybzjb6a8bt518x1s"

# Transfers smaller than this (in whole units, for both SOL and SPL tokens) are
# collapsed into a single line per direction instead of being listed one by one.
# Wallets attract large volumes of 1-lamport spam, which otherwise drowns out
# every real transfer. Collapsed transfers still count towards the totals.
DUST_BELOW = Decimal("0.001")

BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def rpc_call(session, rpc_url, method, params, max_attempts=6):
    payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    for attempt in range(max_attempts):
        try:
            resp = session.post(rpc_url, json=payload, timeout=20)
        except requests.RequestException:
            if attempt == max_attempts - 1:
                raise
            time.sleep(min(30, 2 ** attempt) + random.uniform(0, 0.5))
            continue

        if resp.status_code == 200:
            data = resp.json()
            if "error" in data:
                raise RuntimeError(f"RPC error for {method}: {data['error']}")
            return data.get("result")

        if resp.status_code in (429, 503):
            if attempt == max_attempts - 1:
                resp.raise_for_status()
            retry_after = resp.headers.get("Retry-After")
            delay = float(retry_after) if retry_after else min(30, 2 ** attempt)
            time.sleep(delay + random.uniform(0, 0.5))
            continue

        resp.raise_for_status()

    raise RuntimeError(f"RPC call {method} failed after {max_attempts} attempts")


def fetch_all_signatures(session, rpc_url, address, max_signatures=None):
    all_sigs = []
    cursor = None
    while True:
        params = [address, {"limit": 1000}]
        if cursor:
            params[1]["before"] = cursor
        page = rpc_call(session, rpc_url, "getSignaturesForAddress", params)
        if not page:
            break
        all_sigs.extend(page)
        cursor = page[-1]["signature"]
        if max_signatures and len(all_sigs) >= max_signatures:
            all_sigs = all_sigs[:max_signatures]
            break
        if len(page) < 1000:
            break
        time.sleep(0.35)
    return all_sigs


def fetch_wallet_token_accounts(session, rpc_url, wallet):
    """Token accounts (ATAs) currently owned by wallet.

    A plain SPL transfer into an already-existing ATA, sent via a durable
    nonce, may never reference the owner's main pubkey as an account key at
    all -- only the ATA pubkey appears. getSignaturesForAddress(wallet) then
    misses it entirely, so we also scan each of the wallet's token accounts.
    Note: this only finds accounts that are still open right now; an ATA
    closed before this scan runs is not discoverable this way.
    """
    accounts = []
    for program_id in (TOKEN_PROGRAM_ID, TOKEN_2022_PROGRAM_ID):
        result = rpc_call(
            session, rpc_url, "getTokenAccountsByOwner",
            [wallet, {"programId": program_id}, {"encoding": "jsonParsed"}],
        )
        for acc in result.get("value", []):
            accounts.append(acc["pubkey"])
    return accounts


def fetch_transaction_cached(session, rpc_url, cache_dir, signature):
    cache_path = os.path.join(cache_dir, f"{signature}.json")
    if os.path.exists(cache_path) and os.path.getsize(cache_path) > 0:
        with open(cache_path, "r") as f:
            return json.load(f)

    params = [
        signature,
        {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 1},
    ]
    tx = rpc_call(session, rpc_url, "getTransaction", params)
    time.sleep(0.35)

    os.makedirs(cache_dir, exist_ok=True)
    with open(cache_path, "w") as f:
        json.dump(tx, f)

    return tx


def base58_decode(value):
    """Decode a base58 Solana address into its 32 raw bytes."""
    number = 0
    for char in value:
        number = number * 58 + BASE58_ALPHABET.index(char)
    return number.to_bytes(32, "big")


def base58_encode(raw):
    number = int.from_bytes(raw, "big")
    encoded = ""
    while number:
        number, remainder = divmod(number, 58)
        encoded = BASE58_ALPHABET[remainder] + encoded
    leading_zeros = len(raw) - len(raw.lstrip(b"\x00"))
    return "1" * leading_zeros + encoded


ED25519_P = 2 ** 255 - 19
ED25519_D = (-121665 * pow(121666, ED25519_P - 2, ED25519_P)) % ED25519_P


def is_on_ed25519_curve(point):
    """Whether 32 bytes decompress to a valid ed25519 point.

    Program-derived addresses are defined as the ones that do *not*, which is
    what makes them unsignable; deriving one means searching for a bump seed
    that lands off the curve.
    """
    y = int.from_bytes(point, "little") & ((1 << 255) - 1)
    if y >= ED25519_P:
        return False
    u = (y * y - 1) % ED25519_P
    v = (ED25519_D * y * y + 1) % ED25519_P
    x_squared = u * pow(v, ED25519_P - 2, ED25519_P) % ED25519_P
    x = pow(x_squared, (ED25519_P + 3) // 8, ED25519_P)
    if (x * x - x_squared) % ED25519_P != 0:
        x = x * pow(2, (ED25519_P - 1) // 4, ED25519_P) % ED25519_P
    return (x * x - x_squared) % ED25519_P == 0


def metaplex_metadata_address(mint):
    """The Metaplex metadata account for a mint (a program-derived address)."""
    program = base58_decode(METAPLEX_METADATA_PROGRAM_ID)
    seeds = b"metadata" + program + base58_decode(mint)
    for bump in range(255, -1, -1):
        candidate = hashlib.sha256(
            seeds + bytes([bump]) + program + b"ProgramDerivedAddress"
        ).digest()
        if not is_on_ed25519_curve(candidate):
            return base58_encode(candidate)
    raise ValueError(f"no off-curve metadata address for mint {mint}")


def parse_metaplex_metadata(raw):
    """Read name and symbol out of a Metaplex metadata account.

    Layout: one key byte, the 32-byte update authority, the 32-byte mint, then
    name and symbol as Borsh strings (u32 length followed by utf-8 bytes),
    each padded with NUL bytes to a fixed size.
    """
    offset = 1 + 32 + 32
    values = []
    for _ in range(2):
        (length,) = struct.unpack_from("<I", raw, offset)
        offset += 4
        text = raw[offset:offset + length].decode("utf-8", "replace")
        values.append(text.rstrip("\x00").strip())
        offset += length
    return values[0], values[1]


def get_account_info(session, rpc_url, address, encoding):
    """getAccountInfo that yields None instead of raising.

    Token metadata is a nicety -- a mint we cannot name is still reported by
    its address -- so a hiccup here must never abort a scan.
    """
    try:
        result = rpc_call(session, rpc_url, "getAccountInfo", [address, {"encoding": encoding}])
    except (RuntimeError, requests.RequestException):
        return None
    finally:
        time.sleep(0.35)
    return (result or {}).get("value")


def resolve_mint_info(session, rpc_url, mint):
    """Look up a token's symbol and name on-chain.

    Token-2022 mints carry metadata in the mint account itself, under the
    tokenMetadata extension. Classic SPL mints keep it in a separate Metaplex
    account, which has to be derived.
    """
    symbol = name = None

    account = get_account_info(session, rpc_url, mint, "jsonParsed")
    data = (account or {}).get("data")
    if isinstance(data, dict):
        extensions = data.get("parsed", {}).get("info", {}).get("extensions") or []
        for extension in extensions:
            if extension.get("extension") == "tokenMetadata":
                state = extension.get("state") or {}
                symbol, name = state.get("symbol"), state.get("name")
                break

    if not symbol:
        try:
            metadata_address = metaplex_metadata_address(mint)
        except ValueError:
            metadata_address = None
        if metadata_address:
            metadata = get_account_info(session, rpc_url, metadata_address, "base64")
            if metadata:
                try:
                    name, symbol = parse_metaplex_metadata(base64.b64decode(metadata["data"][0]))
                except (ValueError, KeyError, IndexError, struct.error):
                    symbol = name = None

    return {"symbol": symbol or None, "name": name or None}


def fetch_mint_info_cached(session, rpc_url, cache_dir, mint):
    """Cached wrapper around resolve_mint_info.

    Cached outside the per-wallet transaction cache, because a mint's symbol
    has nothing to do with the wallet being scanned. Misses are cached too, so
    an unlabelled mint is not looked up again on every run.
    """
    cache_path = os.path.join(cache_dir, f"{mint}.json")
    if os.path.exists(cache_path) and os.path.getsize(cache_path) > 0:
        with open(cache_path, "r") as f:
            return json.load(f)

    info = resolve_mint_info(session, rpc_url, mint)

    os.makedirs(cache_dir, exist_ok=True)
    with open(cache_path, "w") as f:
        json.dump(info, f)

    return info


def build_token_owner_map(tx):
    account_keys = []
    for key in tx["transaction"]["message"]["accountKeys"]:
        account_keys.append(key["pubkey"] if isinstance(key, dict) else key)

    owner_map = {}
    meta = tx["meta"]
    for balances in (meta.get("preTokenBalances") or [], meta.get("postTokenBalances") or []):
        for bal in balances:
            idx = bal["accountIndex"]
            if idx >= len(account_keys):
                continue
            token_account = account_keys[idx]
            owner_map[token_account] = {
                "owner": bal.get("owner"),
                "mint": bal.get("mint"),
                "decimals": bal["uiTokenAmount"]["decimals"],
            }
    return owner_map


def classify_and_extract(tx, wallet, include_failed):
    if tx is None:
        return None, "no_data"

    meta = tx["meta"]
    failed = meta.get("err") is not None
    if failed and not include_failed:
        return None, "failed"

    instructions = tx["transaction"]["message"]["instructions"]
    relevant = [i for i in instructions if i.get("programId") not in IGNORED_PROGRAM_IDS]
    relevant = [
        i for i in relevant
        if not (
            isinstance(i.get("parsed"), dict)
            and i["parsed"].get("type") in IGNORABLE_INSTRUCTION_TYPES.get(i.get("program"), set())
        )
    ]

    if not relevant:
        return None, "not_transfer"

    for instr in relevant:
        program = instr.get("program")
        parsed = instr.get("parsed")
        if not isinstance(parsed, dict):
            return None, "not_transfer"
        itype = parsed.get("type")
        if program == "system" and itype in SYSTEM_PROGRAM_TRANSFER_TYPES:
            continue
        if program == "spl-token" and itype in TOKEN_PROGRAM_TRANSFER_TYPES:
            continue
        return None, "not_transfer"

    slot = tx.get("slot")
    block_time = tx.get("blockTime")
    if block_time is not None:
        dt = datetime.fromtimestamp(block_time, tz=timezone.utc).isoformat()
    else:
        dt = ""
    status = "failed" if failed else "success"
    signature = tx["transaction"]["signatures"][0]

    owner_map = None
    rows = []

    for instr in relevant:
        parsed = instr["parsed"]
        info = parsed["info"]
        itype = parsed["type"]

        if instr["program"] == "system":
            source = info["source"]
            destination = info["destination"]
            lamports = int(info["lamports"])
            amount = Decimal(lamports) / Decimal(10 ** 9)

            if source == wallet and destination == wallet:
                direction, counterparty = "self", wallet
            elif source == wallet:
                direction, counterparty = "out", destination
            elif destination == wallet:
                direction, counterparty = "in", source
            else:
                continue

            rows.append({
                "signature": signature,
                "datetime_utc": dt,
                "slot": slot,
                "direction": direction,
                "asset_type": "SOL",
                "mint": "",
                "amount": amount,
                "counterparty_address": counterparty,
                "status": status,
            })

        else:  # spl-token transfer / transferChecked
            if owner_map is None:
                owner_map = build_token_owner_map(tx)

            source_acct = info["source"]
            dest_acct = info["destination"]

            if itype == "transferChecked":
                token_amount = info["tokenAmount"]
                decimals = token_amount["decimals"]
                raw_amount = int(token_amount["amount"])
                mint = info.get("mint", "")
            else:
                raw_amount = int(info["amount"])
                src_meta = owner_map.get(source_acct)
                dst_meta = owner_map.get(dest_acct)
                decimals_meta = src_meta or dst_meta
                if decimals_meta is None:
                    continue
                decimals = decimals_meta["decimals"]
                mint = decimals_meta.get("mint", "")

            amount = Decimal(raw_amount) / Decimal(10 ** decimals)

            src_owner = (owner_map.get(source_acct) or {}).get("owner")
            dst_owner = (owner_map.get(dest_acct) or {}).get("owner")

            if src_owner == wallet and dst_owner == wallet:
                direction, counterparty = "self", wallet
            elif src_owner == wallet:
                direction, counterparty = "out", dst_owner or "UNKNOWN"
            elif dst_owner == wallet:
                direction, counterparty = "in", src_owner or "UNKNOWN"
            else:
                continue

            rows.append({
                "signature": signature,
                "datetime_utc": dt,
                "slot": slot,
                "direction": direction,
                "asset_type": "SPL",
                "mint": mint,
                "amount": amount,
                "counterparty_address": counterparty,
                "status": status,
            })

    if not rows:
        return None, "not_transfer"
    return rows, "transfer"


def format_amount(value):
    """Render a Decimal in plain notation, without trailing zeros.

    str(Decimal) switches to scientific notation for small numbers -- a single
    lamport comes out as 1E-9 -- which is unreadable in a report and awkward
    for anything that parses it back.
    """
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def plural(count, singular, plural_form=None):
    return f"{count} {singular if count == 1 else plural_form or singular + 's'}"


def token_label(mint, mint_info):
    """The short name a token section is headed with."""
    if not mint:
        return "SOL"
    symbol = (mint_info or {}).get("symbol")
    return symbol or f"{mint[:4]}...{mint[-4:]}"


def aggregate(rows):
    """Group transfer rows into per-token sections.

    Each section holds, per direction, the transfers of every counterparty in
    chronological order, plus a dust bucket. Dust is kept out of the listing
    but still added to the totals, so the report never disagrees with the
    chain. Sections come back ordered by volume, counterparties by subtotal.
    """
    tokens = {}
    for row in rows:
        token = tokens.setdefault(row["mint"], {
            "mint": row["mint"],
            "flows": {
                direction: {"by_counterparty": {}, "dust": [], "total": Decimal(0), "count": 0}
                for direction in ("in", "out", "self")
            },
        })
        flow = token["flows"][row["direction"]]
        flow["total"] += row["amount"]
        flow["count"] += 1
        if row["amount"] < DUST_BELOW:
            flow["dust"].append(row)
        else:
            flow["by_counterparty"].setdefault(row["counterparty_address"], []).append(row)

    sections = []
    for token in tokens.values():
        for flow in token["flows"].values():
            for transfers in flow["by_counterparty"].values():
                transfers.sort(key=lambda r: (r["datetime_utc"], r["signature"]))
            flow["by_counterparty"] = dict(sorted(
                flow["by_counterparty"].items(),
                key=lambda item: -sum(r["amount"] for r in item[1]),
            ))
        token["volume"] = token["flows"]["in"]["total"] + token["flows"]["out"]["total"]
        sections.append(token)

    sections.sort(key=lambda token: (-token["volume"], token["mint"]))
    return sections


def render_report(wallet, sections, labels, counts, signature_count, period):
    """Lay the aggregated sections out as aligned plain text."""
    entries = []

    def line(text="", amount=None):
        entries.append((text, amount))

    line(f"Wallet:  {wallet}")
    line(f"Period:  {period[0]} .. {period[1]}" if period else "Period:  n/a")
    line(
        f"Scanned: {signature_count} transactions -> "
        f"{counts['transfer']} with transfers, "
        f"{counts['not_transfer']} not a direct transfer, "
        f"{counts['failed']} failed, "
        f"{counts['no_data']} without data"
    )
    line(f"Dust:    below {format_amount(DUST_BELOW)}, collapsed but still counted in totals")

    if not sections:
        line()
        line("No direct transfers found.")

    for section in sections:
        mint = section["mint"]
        line()
        line(f"======== {labels.get(mint, 'SOL')}  {mint or 'native'} ========")

        for direction, title in (("in", "IN"), ("out", "OUT"), ("self", "SELF")):
            flow = section["flows"][direction]
            if direction == "self" and not flow["count"]:
                continue

            line()
            line(title)
            if not flow["count"]:
                line("  (none)")

            for counterparty, transfers in flow["by_counterparty"].items():
                line(f"  {counterparty}")
                for row in transfers:
                    line(f"      {row['datetime_utc'][:19] or 'unknown time'}",
                         format_amount(row["amount"]))
                if len(transfers) > 1:
                    line(f"      subtotal ({plural(len(transfers), 'transfer')})",
                         format_amount(sum(row["amount"] for row in transfers)))

            if flow["dust"]:
                senders = len({row["counterparty_address"] for row in flow["dust"]})
                line(
                    f"  dust: {plural(len(flow['dust']), 'transfer')} "
                    f"from {plural(senders, 'address', 'addresses')}",
                    format_amount(sum(row["amount"] for row in flow["dust"])),
                )

            line(f"  TOTAL {title} ({plural(flow['count'], 'transfer')})",
                 format_amount(flow["total"]))

        line()
        line("NET", format_amount(section["flows"]["in"]["total"] - section["flows"]["out"]["total"]))

    label_width = max((len(text) for text, amount in entries if amount is not None), default=0)
    amount_width = max((len(amount) for _, amount in entries if amount is not None), default=0)

    rendered = []
    for text, amount in entries:
        rendered.append(text if amount is None
                        else f"{text.ljust(label_width)}  {amount.rjust(amount_width)}")
    return "\n".join(rendered).rstrip() + "\n"


def main():
    parser = argparse.ArgumentParser(
        description="Summarise a Solana wallet's direct SOL/SPL transfers, per token."
    )
    parser.add_argument("--address", required=True, help="Wallet address to scan")
    parser.add_argument("--rpc-url", default="https://api.mainnet-beta.solana.com")
    parser.add_argument("--out", default=None,
                        help="Also write the report to this file (default: stdout only)")
    parser.add_argument("--cache-dir", default="./cache")
    parser.add_argument("--include-failed", action="store_true")
    parser.add_argument("--max-signatures", type=int, default=None)
    args = parser.parse_args()

    session = requests.Session()
    cache_dir = os.path.join(args.cache_dir, args.address)

    print(f"Fetching token accounts owned by {args.address} ...")
    token_accounts = fetch_wallet_token_accounts(session, args.rpc_url, args.address)
    print(f"Found {len(token_accounts)} token accounts.")

    signatures_by_sig = {}
    for addr in [args.address] + token_accounts:
        print(f"Fetching signatures for {addr} ...")
        for sig_info in fetch_all_signatures(session, args.rpc_url, addr, args.max_signatures):
            signatures_by_sig[sig_info["signature"]] = sig_info
    signatures = list(signatures_by_sig.values())
    print(f"Found {len(signatures)} unique signatures across wallet + token accounts.")

    signatures.sort(key=lambda s: (s["slot"] if s.get("slot") is not None else 0, s["signature"]))

    rows = []
    counts = {"transfer": 0, "failed": 0, "not_transfer": 0, "no_data": 0}

    for i, sig_info in enumerate(signatures, 1):
        signature = sig_info["signature"]
        tx = fetch_transaction_cached(session, args.rpc_url, cache_dir, signature)
        tx_rows, status = classify_and_extract(tx, args.address, args.include_failed)
        counts[status] += 1
        if tx_rows:
            rows.extend(tx_rows)
        if i % 100 == 0 or i == len(signatures):
            print(f"  processed {i}/{len(signatures)} signatures...")

    sections = aggregate(rows)

    mint_cache_dir = os.path.join(args.cache_dir, "mints")
    labels = {}
    for section in sections:
        mint = section["mint"]
        if not mint:
            labels[mint] = "SOL"
            continue
        print(f"Resolving token {mint} ...")
        labels[mint] = token_label(
            mint, fetch_mint_info_cached(session, args.rpc_url, mint_cache_dir, mint)
        )

    timestamps = [row["datetime_utc"][:10] for row in rows if row["datetime_utc"]]
    period = (min(timestamps), max(timestamps)) if timestamps else None

    report = render_report(args.address, sections, labels, counts, len(signatures), period)
    print()
    print(report, end="")

    if args.out:
        with open(args.out, "w") as f:
            f.write(report)
        print(f"\nReport written to {args.out}")


if __name__ == "__main__":
    main()
