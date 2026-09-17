#!/usr/bin/env python3
"""Scan a Solana wallet's transaction history for direct SOL/SPL transfers."""

import argparse
import csv
import json
import os
import random
import sys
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

CSV_FIELDS = [
    "signature",
    "datetime_utc",
    "slot",
    "direction",
    "asset_type",
    "mint",
    "amount",
    "counterparty_address",
    "status",
]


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
        {"encoding": "jsonParsed", "maxSupportedTransactionVersion": 0},
    ]
    tx = rpc_call(session, rpc_url, "getTransaction", params)
    time.sleep(0.35)

    os.makedirs(cache_dir, exist_ok=True)
    with open(cache_path, "w") as f:
        json.dump(tx, f)

    return tx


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
                "amount": str(amount),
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
                "amount": str(amount),
                "counterparty_address": counterparty,
                "status": status,
            })

    if not rows:
        return None, "not_transfer"
    return rows, "transfer"


def main():
    parser = argparse.ArgumentParser(description="Scan a Solana wallet for direct transfers.")
    parser.add_argument("--address", required=True, help="Wallet address to scan")
    parser.add_argument("--rpc-url", default="https://api.mainnet-beta.solana.com")
    parser.add_argument("--out", default="transfers.csv")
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

    rows.sort(key=lambda r: (r["slot"] if r["slot"] is not None else 0, r["signature"]))

    with open(args.out, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)

    print(
        f"Processed {len(signatures)} signatures: "
        f"{len(rows)} transfer rows written from {counts['transfer']} qualifying txs, "
        f"{counts['failed']} skipped (failed tx), "
        f"{counts['not_transfer']} skipped (not a direct transfer), "
        f"{counts['no_data']} skipped (no data)."
    )
    print(f"Output written to {args.out}")


if __name__ == "__main__":
    main()
