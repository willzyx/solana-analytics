# solana-analytics

A small, dependency-light CLI that walks a Solana wallet's entire transaction
history and exports every **direct** SOL and SPL-token transfer to a CSV file.

It is built for the cases where you need a plain ledger of "money in, money
out" for one address — bookkeeping, tax export, reconciling a treasury wallet,
or tracing where funds went — without pulling in an indexer, a database, or a
paid analytics API. All it needs is Python and a Solana JSON-RPC endpoint.

## What counts as a "direct transfer"

This is the one thing worth understanding before you run it, because it decides
what ends up in the CSV.

A transaction is exported only if **every** one of its top-level instructions is
a plain transfer:

- `system::transfer` or `system::transferWithSeed` (SOL)
- `spl-token::transfer` or `spl-token::transferChecked` (SPL tokens, including
  Token-2022)

Three kinds of instruction are ignored when applying that rule, because they
routinely accompany a plain transfer without moving value themselves:

- anything from the ComputeBudget program (priority fees),
- `system::advanceNonce` (durable-nonce transactions, used by offline and cold
  wallet signing),
- `spl-associated-token-account::create` / `createIdempotent` (creating the
  recipient's token account before sending to it).

Everything else is skipped. A swap, a staking operation, an NFT sale, a call to
any on-chain program — even when it does move your tokens — is **not** reported,
because the transfer happens inside a CPI rather than as a top-level
instruction. That is deliberate: the goal is an unambiguous list of transfers
between wallets, not a full accounting of every balance change. See
[Limitations](#limitations) if that is not what you want.

## Requirements

- Python 3.8 or newer
- One third-party package, `requests`
- A Solana JSON-RPC endpoint

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Usage

```bash
python3 export_transfers.py --address <WALLET_ADDRESS> --out transfers.csv
```

| Flag | Default | Description |
| --- | --- | --- |
| `--address` | *(required)* | Wallet address to scan. |
| `--rpc-url` | `https://api.mainnet-beta.solana.com` | Solana JSON-RPC endpoint. |
| `--out` | `transfers.csv` | Path of the CSV to write. |
| `--cache-dir` | `./cache` | Where fetched transactions are cached. Each wallet gets its own subdirectory. |
| `--include-failed` | off | Also export transfers from transactions that failed on-chain. |
| `--max-signatures` | *(all)* | Stop after this many signatures per scanned address. Useful for a quick look at a large wallet. |

A first run against a wallet with real history means one RPC round trip per
transaction, so it can take a while. The default public endpoint is heavily
rate-limited and will throttle you long before a busy wallet is done; for
anything beyond a quick test, point `--rpc-url` at a dedicated RPC provider.

Example — a fast sanity check against a busy wallet, without touching the
default cache:

```bash
python3 export_transfers.py \
  --address <WALLET_ADDRESS> \
  --rpc-url https://<your-provider-endpoint> \
  --max-signatures 50 \
  --cache-dir /tmp/solana-cache \
  --out /tmp/sample.csv
```

## Output

One CSV row per transfer instruction. A single transaction that contains
several transfers produces several rows, all sharing the same signature.

| Column | Description |
| --- | --- |
| `signature` | Transaction signature. |
| `datetime_utc` | Block time as an ISO-8601 UTC timestamp. Empty if the RPC reports no block time. |
| `slot` | Slot the transaction landed in. |
| `direction` | `in`, `out`, or `self` — relative to the scanned wallet. |
| `asset_type` | `SOL` or `SPL`. |
| `mint` | SPL mint address; empty for SOL. |
| `amount` | Decimal amount in whole units, already scaled by the mint's decimals (not lamports or raw base units). |
| `counterparty_address` | The other wallet. For SPL transfers this is the *owner* of the token account, not the token account itself; `UNKNOWN` when the owner cannot be resolved from the transaction's balance records. |
| `status` | `success`, or `failed` when `--include-failed` is used. |

An illustrative excerpt — every signature, address and mint below is a
placeholder, not a real on-chain value:

```csv
signature,datetime_utc,slot,direction,asset_type,mint,amount,counterparty_address,status
ExampleSignatureAAA...AAA,2026-01-15T09:04:11+00:00,300000001,in,SOL,,1.5,ExampleSenderAAA...AAA,success
ExampleSignatureBBB...BBB,2026-01-15T09:07:35+00:00,300000042,out,SPL,ExampleMintCCC...CCC,250,ExampleRecipientDDD...DDD,success
```

Amounts are written exactly as the division works out — `250`, not
`250.000000` — so parse them as decimals rather than matching on a fixed
number of digits. Rows are sorted by slot, then by signature, so the file
reads chronologically.

## How it works

1. **Find the wallet's token accounts.** `getTokenAccountsByOwner` for both the
   SPL Token and Token-2022 programs. This step exists for a subtle reason: an
   SPL transfer into an *already existing* token account, sent with a durable
   nonce, may never mention the owner's main pubkey among the transaction's
   account keys. Scanning only the wallet address would miss it entirely.
2. **Collect signatures.** `getSignaturesForAddress`, paged 1000 at a time, for
   the wallet *and* each of its token accounts, then deduplicated.
3. **Fetch each transaction.** `getTransaction` with `jsonParsed` encoding.
   Every response is cached on disk under `--cache-dir`, keyed by signature, so
   re-runs cost nothing and an interrupted scan resumes where it stopped.
4. **Classify and export.** Apply the rule described above, resolve token
   account owners and decimals from the transaction's pre/post token balances,
   and write the rows out.

Throughout, RPC calls retry with exponential backoff and honour `Retry-After`
on HTTP 429 and 503. Amounts are computed with `Decimal`, never floats, so no
precision is lost on large balances or high-decimal mints.

## Limitations

Known and intentional, so you can judge whether the output is what you need:

- **Top-level instructions only.** Transfers performed through a CPI by another
  program (DEX swaps, aggregators, multisigs, escrow programs) are not
  reported. The transaction is classified as "not a direct transfer" and
  skipped.
- **Closed token accounts are invisible.** Discovery only sees token accounts
  that are still open at scan time. If an account was closed earlier, transfers
  that touched only that account can be missed.
- **`--max-signatures` is per address, not global.** It caps each scanned
  address separately, so a wallet with several token accounts can process more
  signatures in total than the number you gave.
- **Pruned transactions stay pruned.** If the RPC returns no data for a
  signature — common for old history on endpoints that prune — the empty result
  is cached and the transaction stays skipped on later runs. Delete that
  signature's file under `--cache-dir` to retry it, ideally against an
  archival endpoint.
- **Failed transactions are skipped** unless you pass `--include-failed`.
- **The cache never expires.** It is keyed by signature and confirmed
  transactions are immutable, so this is safe — but the directory grows without
  bound and is yours to clean up.

## License

MIT — see [LICENSE](LICENSE).
