# solana-analytics

A small, dependency-light CLI that walks a Solana wallet's entire transaction
history and prints a per-token summary of every **direct** SOL and SPL-token
transfer: who sent what, who received what, and the totals.

It is built for the cases where you need a plain ledger of "money in, money
out" for one address — bookkeeping, tax export, reconciling a treasury wallet,
or tracing where funds went — without pulling in an indexer, a database, or a
paid analytics API. All it needs is Python and a Solana JSON-RPC endpoint.

## What counts as a "direct transfer"

This is the one thing worth understanding before you run it, because it decides
what ends up in the report.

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
python3 export_transfers.py --address <WALLET_ADDRESS>
```

| Flag | Default | Description |
| --- | --- | --- |
| `--address` | *(required)* | Wallet address to scan. |
| `--rpc-url` | `https://api.mainnet-beta.solana.com` | Solana JSON-RPC endpoint. |
| `--out` | *(stdout only)* | Also write the report to this file. |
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
  --out /tmp/report.txt
```

## Output

An aligned text report on stdout, one section per token, ordered by volume.
Within a section, incoming transfers are grouped by sender and outgoing ones by
recipient, each transfer listed with its timestamp, followed by subtotals, the
direction totals and a net line.

Tokens are labelled with their real symbol, resolved on-chain: from the
`tokenMetadata` extension for Token-2022 mints, and from the Metaplex metadata
account for classic SPL mints. A mint with no metadata is shown as a truncated
address instead.

Transfers below `0.001` are treated as dust and collapsed into a single line
per direction rather than listed one by one. Wallets attract a lot of 1-lamport
spam, and without this a report is mostly noise. **Collapsed transfers are
still counted in the totals** — the summary never disagrees with the chain. The
threshold is the `DUST_BELOW` constant in the script.

An illustrative excerpt — every address below is a placeholder, not a real
on-chain value:

```
Wallet:  ExampleWalletAAA...AAA
Period:  2026-01-15 .. 2026-03-02
Scanned: 324 transactions -> 100 with transfers, 211 not a direct transfer, 13 failed, 0 without data
Dust:    below 0.001, collapsed but still counted in totals

======== USDC  ExampleMintBBB...BBB ========

IN
  ExampleSenderCCC...CCC
      2026-01-15T09:04:11                     2500
      2026-02-03T18:22:40                     2500
      subtotal (2 transfers)                  5000
  TOTAL IN (2 transfers)                      5000

OUT
  ExampleRecipientDDD...DDD
      2026-03-02T11:47:09                      750
  TOTAL OUT (1 transfer)                       750

NET                                           4250

======== SOL  native ========

IN
  ExampleSenderCCC...CCC
      2026-01-15T09:03:58               1.12690785
  dust: 88 transfers from 37 addresses 0.000020086
  TOTAL IN (89 transfers)              1.126927936

OUT
  (none)
  TOTAL OUT (0 transfers)                        0

NET                                    1.126927936
```

Amounts are printed in plain decimal notation, never scientific — a single
lamport reads as `0.000000001` — and with no trailing zeros. A `self` section
appears for transfers where the wallet is both sender and recipient; those are
left out of the net.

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
4. **Classify.** Apply the rule described above, resolving token account
   owners and decimals from the transaction's pre/post token balances.
5. **Label and summarise.** Look up each mint's symbol (cached under
   `<cache-dir>/mints/`, separately from the transaction cache, since a symbol
   does not depend on the wallet), group the transfers per token and
   counterparty, and render the report.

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
  bound and is yours to clean up. Token symbols are cached the same way, so a
  token renamed after your first scan keeps its old label until you delete its
  file under `<cache-dir>/mints/`.
- **One dust threshold for every asset.** `0.001` is compared against the whole
  unit amount, whether that is SOL or a token, so a genuinely small transfer of
  a high-value token is collapsed along with the spam. It still counts towards
  the totals.

## License

MIT — see [LICENSE](LICENSE).
