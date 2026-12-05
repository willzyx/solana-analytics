# On-chain parsing notes

How to read a Solana wallet's DeFi activity from raw RPC data: find every
transaction, turn balance changes into actions, and decode Orca Whirlpool
and Kamino accounts. Pitfalls are noted where they bite.

Layouts, account indices and formulas were checked against mainnet data; the
**Verified** lines say how. The exception is instruction variants that did
not occur in the checked history. Their account order is taken from the
program's IDL, and they are marked †.

## Finding the transactions

- **Query the wallet and every one of its token accounts.** Call
  `getSignaturesForAddress` for the wallet and for each token account it
  owns, under both token programs. A token transfer into an existing token
  account names the two token accounts and the sender, but not the
  recipient's wallet. Querying only the wallet misses it.
- **Closed token accounts are invisible.** `getTokenAccountsByOwner` returns
  only accounts that are open now. A transfer that touched only an account
  closed since then can be missed.
- **Order within a slot.** Sort by slot. `getSignaturesForAddress` lists
  newest first, within a slot too, so within a slot use the reverse of each
  transaction's position in the wallet's list. This matters when, for
  example, a swap and the liquidity position it funds land in the same slot.
  A signature found only in a token account's list takes its position from
  that list. Positions in different lists are not comparable, so its order
  against the wallet's own transactions in the same slot is arbitrary.
- **Fetch once.** Call `getTransaction` with `jsonParsed` encoding and cache
  the result by signature: a confirmed transaction never changes.
- **Ask for versioned transactions.** Without
  `maxSupportedTransactionVersion`, the RPC refuses every v0 transaction,
  and most DeFi transactions are v0.
- **Account keys.** With `jsonParsed`, `accountKeys` already includes the
  addresses loaded from lookup tables. `preBalances`, `postBalances` and the
  `accountIndex` of token balances all index into that one list.
- **Pruned history.** An endpoint that prunes old blocks still lists a
  signature but returns `null` for the transaction. That is missing data,
  not an empty transaction.

## Reading a transaction

### Recognizing instructions

- **Parsed and raw instructions.** `jsonParsed` decodes the System, Token
  and Associated Token Account programs into `parsed.type` and
  `parsed.info`. Any other instruction comes as `programId`, a list of
  `accounts` and base58 `data`.
- **Anchor discriminator.** Orca and Kamino are Anchor programs: the first
  8 bytes of `data` are `sha256("global:<name>")[:8]`, where `<name>` is
  the instruction's snake_case name.
- **Top level only.** Orca and Kamino instructions are matched among the
  transaction's top-level instructions. A liquidity or vault instruction
  that another program invokes through CPI is not recognized. In the checked
  history the only such calls were Whirlpool `swap` and `swap_v2` inside
  aggregator routes, which need no recognition (see
  [Attributing the balance change](#attributing-the-balance-change)).

### Token flows per instruction

- **Group by top-level instruction.** Compute the wallet's token flows per
  top-level instruction: the instruction itself plus its inner instructions
  (`meta.innerInstructions`, grouped by `index`). One transaction can
  collect fees, withdraw liquidity, close a position and swap the proceeds;
  grouping keeps the parts apart.
- **Instructions that move tokens.** `transfer`, `transferChecked`,
  `mintTo`, `mintToChecked`, `burn` and `burnChecked`. A flow belongs to the
  wallet when the wallet owns the token account, per the owner map below.
  - Plain `transfer` carries neither the mint nor the decimals. The mint
    comes from the owner map. The decimals come from any token balance
    entry or checked instruction of that mint.
  - `jsonParsed` labels Token-2022 instructions with `"program":
    "spl-token"` too. Only `programId` tells the two programs apart.
- **The owner map** (token account → owner and mint) is built from two
  sources:
  - `preTokenBalances` and `postTokenBalances`;
  - parsed `initializeAccount`, `initializeAccount2` and
    `initializeAccount3` instructions, and associated-token-account `create`
    and `createIdempotent`.

  The second source is needed for temporary wrapped-SOL accounts. They are
  created and closed within one transaction, so they never appear in the
  balance lists.

### The wallet's economic SOL change

Native SOL and wrapped SOL (mint
`So11111111111111111111111111111111111111112`) are one asset. The lamport
delta of the wallet alone is misleading: it mixes in the network fee, misses
wrapped SOL held in token accounts, and counts rent parked in accounts the
wallet created as SOL spent. The economic change, with fee and rent taken
out, is:

```
economic SOL change = wallet lamport delta
                    + network fee          (if the wallet paid it)
                    + wrapped SOL delta    (token balances of the SOL mint)
                    + rent locked - rent released
```

The fee and the rent are then reported on their own.

- **Fee payer.** The wallet paid the fee only if it is `accountKeys[0]`.
  Sponsored transactions exist.
- **Wallet missing from the keys.** If the wallet's address is not among the
  account keys (the token transfer case above), its lamports did not change.
- **Failed transactions** change nothing except the fee, when the wallet
  paid it.

### Rent

Keep a registry: account → lamports of the wallet locked in it as rent.

- **Locked.** An account is registered when it was created in the
  transaction (`0 → >0` lamports) and funded by the wallet. Funding is a
  `createAccount` or `createAccountWithSeed` from the wallet, or a system
  transfer from the wallet into the new account. The rent is the account's
  lamports after the transaction.
- **Wrapped SOL accounts.** Their lamports include the wrapped amount, so
  rent = lamports after the transaction − token amount.
- **Topped up.** A later system transfer from the wallet into a registered
  account adds to its rent. Wrapped SOL accounts are excluded: there, a
  transfer in is wrapping.
- **Released.** A registered account that drops to 0 lamports releases all
  of its registered rent.
- **Orca dynamic tick arrays.**
  - They **grow** when added liquidity initializes a tick. The growth is
    rent paid by the wallet, sometimes routed through the new position
    account, so no transfer to the tick array is visible.
  - Detect it as lamport growth of an existing tick array in an
    `increase_liquidity*` instruction. The tick arrays are its last two
    accounts: indices 9–10 of 11, or 13–14 of 15 in the `_v2` forms.
  - The array **shrinks** when the tick is cleared, and the difference is
    refunded. So a registered account that shrinks without closing releases
    that much rent, up to what is registered. Wrapped SOL accounts are
    excluded again: their lamports drop on every transfer out.
  - **Verified:** without this rule, some Orca opens and closes left
    ±0.00156 SOL unexplained. With it, the registry matches the rent of the
    accounts still open.

### Attributing the balance change

Apply these in order.

1. **Plain transfers.** If every top-level instruction is a system
   `transfer` or `transferWithSeed`, or a token `transfer` or
   `transferChecked`, the transaction is a deposit into the wallet or a
   withdrawal from it, and the other side is the counterparty. ComputeBudget
   instructions, `advanceNonce` and associated-token-account `create` and
   `createIdempotent` are ignored when applying the test. Nothing below
   applies to such a transaction.
2. **Recognized instructions.** The Orca and Kamino instructions described
   below each explain their own token flows.
3. **Leftover = economic balance change − flows of recognized
   instructions.** The balance change comes from the transaction's actual
   pre- and post-balances, so the leftover is exact even for unknown
   programs.
   - **Swap.** A leftover with tokens both in and out is a swap, whatever
     program routed it.
   - **Tip next to a swap.** A SOL leg of up to 0.001 SOL, in or out, next
     to an otherwise complete token-for-token swap is a tip or a refund, not
     part of the swap. Without this rule, a USDC → JitoSOL swap that refunds
     1 lamport looks like a swap into two tokens.
   - **Tip alone.** A leftover of only SOL, up to 0.01 SOL out, is a tip.
   - **Airdrop.** A leftover with nothing going out, in a transaction whose
     fee payer is not the wallet, is an airdrop.
   - **Anything else is unexplained.** Flag it; do not guess.

**Naming the swap.** The first top-level instruction, in transaction order,
whose program is in this table names it:

| Program | Name |
|---|---|
| `JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4` | Jupiter |
| `DF1ow4tspfHX9JwWJsAb9epbkA8hmpSEAtxXy1V27QBH` | DFlow |
| `LiMoM9rMhrdYrfzUCxQppvxCSG1FcrUK9G8uLq4A1GF` | Kamino Swap |
| `BinAnceLh73MadMEF4zdi47Q3FN2kfMuQHG3fzuhhbs5` | Binance Wallet |
| `whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc` | Orca swap (direct pool swap) |

Several can appear in one transaction, such as a Kamino Swap order filled
through DFlow. RFQ and solver fills often come from programs with no public
name. Label those by the address of the first top-level program that is not
plumbing (ComputeBudget, System, Token, Token-2022, Associated Token
Account, Memo).

## Simulating an instruction

Some values are stale in the stored account and are brought up to date only
by an instruction of the program: fees owed to an Orca position, rewards
owed to a Kamino farm user. Let the program compute them:

1. Build an unsigned legacy transaction with that one instruction. The
   wallet is the fee payer and the only signer; its signature is 64 zero
   bytes and the recent blockhash is 32 zero bytes.
2. Call `simulateTransaction` with `sigVerify: false` and
   `replaceRecentBlockhash: true`, listing the accounts to return under
   `accounts.addresses`.
3. Decode the returned accounts with the same layouts as the stored ones.

Nothing is signed or sent.

## Orca Whirlpool

Program `whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc`.

### Instructions

Instructions that act on a position, and where the position account is:

| Instruction | Role | Position account index |
|---|---|---|
| `open_position` †, `open_position_with_metadata` †, `open_position_with_token_extensions` | open | 2 |
| `increase_liquidity` | deposit | 3 |
| `increase_liquidity_v2`, `increase_liquidity_by_token_amounts_v2` | deposit | 5 |
| `decrease_liquidity` | withdraw | 3 |
| `decrease_liquidity_v2` † | withdraw | 5 |
| `collect_fees`, `collect_fees_v2` † | fees | 2 |
| `collect_reward`, `collect_reward_v2` † | rewards | 2 |
| `close_position` †, `close_position_with_token_extensions` | close | 2 |

The `open_position*` instructions also carry the position NFT mint, the NFT
token account and the pool:

| Instruction | Mint | Token account | Whirlpool |
|---|---|---|---|
| `open_position` † | 3 | 4 | 5 |
| `open_position_with_metadata` † | 3 | 5 | 6 |
| `open_position_with_token_extensions` | 3 | 4 | 5 |

- **Register opens first.** Register the positions a transaction opens
  before computing any flows or balance changes, so the position NFT is
  never mistaken for a token the wallet received.
- **Swaps.** `swap`, `swap_v2`, `two_hop_swap` and `two_hop_swap_v2` † are
  not attributed here. Their flows stay in the leftover and become a swap.
- **No token flows.** `update_fees_and_rewards`,
  `initialize_dynamic_tick_array`, `initialize_tick_array` † and the
  `initialize_pool*` family move none of the wallet's tokens.
- **Anything else.** Flag any other Whirlpool instruction that moves the
  wallet's tokens.

### PDAs

- **Position:** `["position", position_mint]`. An open position can be found
  from the wallet's NFTs (decimals 0, amount 1).
- **Tick array:** `["tick_array", whirlpool, str(start_index)]`, where
  `start_index = floor(tick / (tick_spacing * 88)) * tick_spacing * 88` and
  `str` is the decimal string, with a minus sign when negative.

### Account layouts

**Position:**

| Offset | Field |
|---|---|
| 8 | whirlpool (pubkey) |
| 40 | position_mint (pubkey) |
| 72 | liquidity (u128) |
| 88 | tick_lower_index, tick_upper_index (i32, i32) |
| 112 | fee_owed_a (u64) |
| 136 | fee_owed_b (u64) |
| 144 + 24·i + 16 | reward i, amount_owed (u64), i = 0..2 |

**Whirlpool:**

| Offset | Field |
|---|---|
| 41 | tick_spacing (u16) |
| 65 | sqrt_price (u128, Q64.64) |
| 81 | tick_current_index (i32) |
| 101 | token_mint_a (pubkey) |
| 181 | token_mint_b (pubkey) |
| 269 + 128·i | reward i, mint (pubkey), i = 0..2 |

An unused reward slot holds the all-zero pubkey (`1111…1111`).

### What an open position holds

- **Amounts.** Let `P = sqrt_price / 2^64`, and let `lower` and `upper` be
  `1.0001^(tick / 2)` at the position's two ticks. With liquidity `L`, the
  raw amounts, rounded down, are:

  | Price | Token A | Token B |
  |---|---|---|
  | `P ≤ lower` | `L · (upper − lower) / (lower · upper)` | 0 |
  | `lower < P < upper` | `L · (upper − P) / (P · upper)` | `L · (P − lower)` |
  | `P ≥ upper` | 0 | `L · (upper − lower)` |

  - **Verified:** against `decrease_liquidity` withdrawals of out-of-range
    positions, to a millionth.
- **Price.** The price of A in B, in whole units, is `P^2 · 10^(dec_a −
  dec_b)`.
- **Uncollected fees and rewards.** The stored `fee_owed` and `amount_owed`
  are as of the position's last update.
  [Simulate](#simulating-an-instruction) `update_fees_and_rewards` and read
  the position account back. Its accounts are the whirlpool (writable), the
  position (writable), and the lower and upper tick arrays. It has no
  arguments.
  - This works the same for fixed and dynamic tick arrays.
  - A position with zero liquidity cannot be refreshed, but its stored
    values are already final.
- **Rounding.** 20 SOL deposited into a position can come back as
  19.999999999 SOL. When comparing what went in with what came out, allow a
  raw unit or two (a relative 1e-8 is safe).

## Kamino

### Vaults (kVault)

Program `KvauGMspG5k6rtzrqqn7WNn3oZdyKqLKwK2XWQ8FLjd`.

- **Deposit and withdrawal.** The instructions seen in history are `deposit`
  and `withdraw_from_available`. In both, account 1 is the vault state.
  - A deposit sends the underlying token from the wallet and mints vault
    shares to it.
  - A withdrawal burns shares and sends the token back.
- **Share mint → vault.** The share mint is the mint in the instruction's
  flows that is not the underlying token. Check it against `shares_mint` in
  the vault state.

**VaultState layout:**

| Offset | Field |
|---|---|
| 80 | token_mint (pubkey) |
| 112 | token_mint_decimals (u64) |
| 184 | shares_mint (pubkey) |
| 216 | shares_mint_decimals (u64) |
| 224 | token_available (u64) |
| 232 | shares_issued (u64) |
| 240 | available_crank_funds (u64) |
| 248 | unallocated_weight (u64) |
| 256 | performance_fee_bps (u64) |
| 264 | management_fee_bps (u64) |
| 272 | last_fee_charge_timestamp (u64) |
| 280 | prev_aum_sf (u128, fixed point with 60 fractional bits) |
| 296 | pending_fees_sf (u128, same format) |

**Share price**, in whole underlying tokens per whole share:

```
price = (prev_aum_sf / 2^60 / 10^token_mint_decimals)
      / (shares_issued / 10^shares_mint_decimals)
```

- **As of the last refresh.** The value is as of
  `last_fee_charge_timestamp`, which moves on every deposit, withdrawal and
  crank. Interest accrued since then is not in it.
- **Do not subtract pending fees.** `prev_aum_sf` is already net of
  `pending_fees_sf`. Subtracting them again undervalues the share.
- **Verified:** against a real withdrawal.
  - Its program log prints `prev_aum`, `new_aum` and the `total_sum` that
    the payout is computed from. `total_sum` was `new_aum` less only the
    fee charged in that refresh, 2.5% of the growth since `prev_aum`. The
    accumulated pending fees were not subtracted.
  - Tokens per share, against what the withdrawal paid:

    | Source | Difference from the payout |
    |---|---|
    | `prev_aum_sf / shares_issued` | +0.0014% |
    | The same with `pending_fees_sf` subtracted | −0.06% |

### Farms

Program `FarmsPZpWu9i7Kky8tPN37rs2TpmMrAZrC7S7vJa91Hr`.

- **Staking.** Shares bought through the Kamino UI are staked in a farm
  right away. `stake` moves them from the wallet's token account into the
  farm; they are still the wallet's. `unstake` makes them pending, and
  `withdraw_unstaked_deposits` returns them. All three have the farm user
  state at account 1.
- **Shares still owned** in a user state are `active_stake_scaled` plus
  `pending_withdrawal_unstake_scaled`.
- **Rewards.** `harvest_reward` pays out rewards. It also has the user
  state at account 1.
- **Delegated user states.** Some farms keep a second user state for the
  same owner, created by a delegate authority.
  - `initialize_user` creates it in a transaction the wallet does not sign.
    The wallet appears only as the owner, at account 2; the new user state
    is account 4.
  - Rewards are harvested from it with the same `harvest_reward`.
  - It never appears in a staking instruction of the wallet. Collect user
    states from harvests too, or from `initialize_user` to see rewards
    before the first harvest.
  - Its stake is **not** scaled by 10^18. The harvest log prints a user
    stake on the order of 10^9 there, against 10^27 in an ordinary farm,
    while the tally and the reward per share keep their 10^18 scale. The
    formula below divides the stake by 10^18, so it does not apply to a
    delegated user state as written. The simulation does.

**UserState layout** (920 bytes):

| Offset | Field |
|---|---|
| 16 | farm_state (pubkey) |
| 48 | owner (pubkey) |
| 88 | rewards_tally_scaled ([u128; 10], raw reward units × 10^18) |
| 248 | rewards_issued_unclaimed ([u64; 10], raw reward units) |
| 328 | last_claim_ts ([u64; 10]) |
| 408 | active_stake_scaled (u128, raw staked units × 10^18) |
| 448 | pending_withdrawal_unstake_scaled (u128, same scale) |

- **Verified:** for every vault, shares minted minus shares burned over the
  wallet's history equal `active_stake_scaled / 10^18` on-chain, to the last
  raw unit.

**FarmState layout** (8,336 bytes):

| Offset | Field |
|---|---|
| 72 | staked token mint (pubkey) |
| 104 | staked token decimals (u64) |
| 192 | reward_infos: 10 × RewardInfo, 704 bytes each |
| 7232 | num_reward_tokens (u64) |

Within a RewardInfo:

| Offset | Field |
|---|---|
| +0 | reward mint (pubkey) |
| +32 | reward decimals (u64) |
| +488 | last_issuance_ts (u64) |
| +512 | reward_per_share_scaled (u128, raw reward units per raw staked unit × 10^18) |

Reward slot i of a user state belongs to RewardInfo i of its farm. Unused
slots hold the all-zero pubkey (`1111…1111`).

**Rewards earned but not harvested.** From the stored accounts, per reward
slot, in raw reward units:

```
pending = rewards_issued_unclaimed
        + active_stake_scaled / 10^18 × reward_per_share_scaled / 10^18
        - rewards_tally_scaled / 10^18
```

`reward_per_share_scaled` is as of the farm's last refresh, so this misses
what accrued since. For the exact number,
[simulate](#simulating-an-instruction) `refresh_user_state`:

1. Its accounts are the user state (writable), the farm state (writable)
   and the scope price account. The price account is optional: pass the
   Farms program id for "none". It has no arguments.
2. Ask for both the user state and the farm state. The farm state gives the
   mint and decimals of each reward slot.
3. In the returned user state, `rewards_issued_unclaimed` is exactly what
   `harvest_reward` would pay at that moment. The instruction refreshes the
   farm first, so the farm's reward per share moves forward too.

- **Verified:**
  - The simulation's program log prints `user_refresh_reward reward N`. N
    agrees with the formula above to within the accrual since the farm's
    last refresh.
  - On every harvest in the history, the payout equals
    `rewards_issued_unclaimed` before the harvest plus the reward the log
    prints for that refresh. There is no harvest fee.

## Other pitfalls

- **Identify tokens by mint, never by symbol.** Spam tokens copy the
  metadata of real ones; a fake "USDT" is common. Well-known mints:

  | Token | Mint |
  |---|---|
  | USDC | `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v` |
  | USDT | `Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB` |
  | PYUSD | `2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo` |
  | USDG | `2u1tszSeqZ3qBWF3uNGPFc8TzMk2tdiwknnRMWGWjGWH` |
  | XAUt0 (Tether Gold, not a dollar token) | `AymATz4TCL9sWNEEV9Kvyz45CHVhDZ6kUgjTJPzLpU9P` |

- **1-lamport transfers are spam.** They arrive by the dozen. Collapse them
  for display, but keep them when reconciling balances.
- **The public RPC endpoint is heavily rate-limited.** A first full scan of
  an active wallet is slow there; a dedicated provider is much faster.
