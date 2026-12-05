# PnL methodology

A method for measuring the profit and loss of a Solana wallet that trades
through swaps, Orca Whirlpool liquidity positions and Kamino vaults. This
document sets out the accounting rule for each kind of activity, how each
figure is derived, and how the result is checked.

## What is measured

Three figures, all in US dollars and all as of the moment of measurement:

1. **Money in and out**: the stablecoins deposited into the wallet, the
   stablecoins withdrawn from it, and what everything in it is worth now.
2. **Realized PnL**: every gain and loss already fixed in stablecoins.
3. **Unrealized PnL**: for each token still held, what it would fetch if
   sold now, minus its cost basis.

They are tied by an identity, which also serves as a check on the books:

```
gain = worth now - deposited + withdrawn = realized PnL + unrealized PnL
```

The identity holds as written for a wallet that is funded and emptied in
stablecoins only. A token transferred out of the wallet, or a balance change
that could not be explained, adds one more line to the right-hand side (see
[Money in and out](#money-in-and-out)).

## Accounting model

The method is **average cost**.

**Stablecoins are cash.** USDC, USDT, PYUSD and USDG count at exactly 1 USD
and have no cost basis. Any other dollar-pegged token can be treated the
same way.

**Every other asset is a token and has a holding.** That includes Kamino
vault shares. A holding is two numbers:

- **quantity**;
- **cost basis**: the stablecoins paid for that quantity.

A holding covers the token wherever it sits: in the wallet, in an open Orca
position, or staked in a Kamino farm.

**Average cost** is cost basis / quantity. It is also the **break-even
price**: selling the whole holding above it is a gain.

**Tokens always leave a holding at its average cost.** Selling 4 of 10 SOL
with a cost basis of 1,000 USD removes 400 USD of cost basis. Those 400 USD
are the **cost of tokens sold**.

**SOL that pays for transactions is kept apart**, in a gas reserve that has
no cost basis and stays outside the PnL (see
[Gas reserve](#gas-reserve-network-fees-tips-and-rent)).

**Realized or unrealized.** A gain is realized once its amount in
stablecoins can no longer change with any price. That is the case for the
proceeds of a sale, and equally for a fee, a reward or vault yield earned in
stablecoins, from the moment it accrues: waiting for the transaction that
collects it would only delay the same number. A gain that still depends on a
price is unrealized. Only tokens have unrealized PnL.

## Rules

| Activity | Treatment |
|---|---|
| Stablecoins transferred into or out of the wallet | Counted in *deposited* or *withdrawn*. No holding changes |
| SOL transferred in | Goes to the gas reserve |
| Any other token transferred in | Enters its holding at zero cost basis: what was paid for it is unknown |
| A token transferred out | Leaves its holding at average cost. The cost basis removed is neither a gain nor a loss and is reported on a line of its own. SOL leaves the gas reserve first |
| **Buy** a token with stablecoins | The holding grows by the quantity received; its cost basis grows by the stablecoins paid |
| **Sell** a token for stablecoins | **Realized PnL = proceeds − cost of tokens sold** |
| **Swap** one token for another (SOL → JitoSOL) | The cost of the tokens given up carries over to the holding of the token received, where it averages in. Nothing is realized |
| Swap one stablecoin for another | The difference is realized at once: usually a loss of up to about 0.1%, sometimes a small gain |
| Fees and rewards **in stablecoins** (Orca fees and rewards, Kamino farm rewards) | Realized income as soon as they accrue, collected or not |
| Fees and rewards **in tokens** (JitoSOL, SOL, cbBTC from Orca) | Enter the holding at zero cost basis: quantity grows, cost basis does not, average cost drops. They become realized PnL when the tokens are sold |
| Orca position | Not a trade while it is open. When it closes, the net difference between what came out and what went in is a trade (see below) |
| Kamino vault deposit or withdrawal | Buys or sells vault shares (see below) |
| Yield of a **stablecoin** Kamino vault | Realized as it accrues: shares at the current share price − their cost basis |
| Airdrop | Stablecoins are realized income. SOL goes to the gas reserve. Any other token enters its holding at zero cost basis |
| Network fees, tips and rent | Paid from the gas reserve, outside the PnL (see below) |

### Worked example

| Step | Cash, USD | SOL: quantity / cost basis / average cost | JitoSOL: quantity / cost basis / average cost | Realized PnL, USD |
|---|---|---|---|---|
| Deposit 1,000 USDC | 1,000 | | | |
| Buy 10 SOL for 1,000 USDC | 0 | 10 / 1,000 / 100 | | |
| Collect an Orca fee of 0.5 SOL | 0 | 10.5 / 1,000 / 95.24 | | |
| Swap 5.25 SOL for 4 JitoSOL | 0 | 5.25 / 500 / 95.24 | 4 / 500 / 125 | |
| Sell 2 JitoSOL for 280 USDC | 280 | 5.25 / 500 / 95.24 | 2 / 250 / 125 | +30 (280 − 2 × 125) |

Suppose Jupiter now pays 270 USDC for 2 JitoSOL and 472.50 USDC for 5.25 SOL.
Then:

- unrealized PnL on JitoSOL is 270 − 250 = **+20 USD**;
- unrealized PnL on SOL is 472.50 − 500 = **−27.50 USD**;
- worth now is 280 + 270 + 472.50 = 1,022.50 USD;
- gain is 1,022.50 − 1,000 = **+22.50 USD**, which equals 30 realized plus
  −7.50 unrealized.

JitoSOL breaks even above 125, SOL above 95.24.

### Orca Whirlpool positions

An Orca position is a **transparent container**. Adding liquidity is not a
sale: the assets stay in their holdings, they are just somewhere else. While
the position is open, the pool converts one asset into the other as the
price moves. That conversion is booked once, when the **position closes**:
everything the position paid out over its life, fees excluded, is compared
with everything that went in, and the net difference is a trade booked by
the rules above.

- 1,000 USDC in, 3 SOL + 600 USDC out → bought 3 SOL for 400 USDC.
- 100 JitoSOL in, 12,000 USDC out → sold 100 JitoSOL for 12,000 USDC;
  realized PnL = 12,000 − 100 × average cost of JitoSOL.
- 20 SOL in, 19.999999999 SOL out → not a trade. A relative difference of up
  to 1e-8 is rounding in the pool's math.
- One stablecoin in, another out → a stablecoin-for-stablecoin swap.

Fees and rewards earned by a position are not part of this comparison. They
follow the fee rules above, collected or not.

### Kamino vaults and farms

**Vault shares are a holding like any token.**

- A vault deposit **buys shares** for stablecoins. The stablecoins deposited
  are the cost basis of the shares.
- **The yield of a stablecoin vault is realized as it accrues.** The vault
  does not pay its yield out: it builds up in the share price. Shares at the
  current share price minus their cost basis is income fixed in stablecoins,
  so it counts as realized PnL while it is still in the vault.
- A vault withdrawal **sells shares**: realized PnL = stablecoins received −
  cost of the shares burned, at their average cost. This leaves total
  realized PnL practically unchanged: the same gain was already counted as
  yield still in the vault, and the withdrawal only moves it to proceeds of
  shares sold.

For example, a withdrawal returns 1,000 USDG for 950 shares whose average
cost is 1.02 USDG per share. It realizes 1,000 − 950 × 1.02 = **+31 USD**.
Just before the withdrawal, the same 31 USD was in realized PnL as yield
still in the vault.

**Staking shares in a Kamino farm** is a container, like an Orca position:
the shares stay in their holding.

**Farm rewards** follow the rules for fees and rewards. Paid in stablecoins,
they are realized income as soon as they accrue, harvested or not.
Depositing a reward back into the vault is simply another share purchase.

### Gas reserve: network fees, tips and rent

SOL that arrives in the wallet from outside forms a **gas reserve**. It pays
for:

- network fees, including those of failed transactions;
- tips: Jito tips, and small SOL payments to protocols next to a swap;
- **rent**: SOL locked in accounts the wallet creates, such as token
  accounts, Orca positions and tick arrays, and Kamino user accounts. Rent
  returns to the reserve when the account closes.

Gas SOL has no cost basis: it came from outside, and what was paid for it is
unknown. The gas reserve is not part of *deposited*, *worth now*, or either
PnL. It is tracked on its own, in SOL. As a result, the cost basis of the
SOL holding does not depend on how many transactions were sent.

SOL bought or earned sits in the SOL holding, not in the reserve. The two
meet in two edge cases:

- **A trade gives up more SOL than the SOL holding has.** The difference
  comes from the gas reserve at zero cost basis. For example, swapping 5 SOL
  for JitoSOL when the SOL holding has 4.5 SOL takes the other 0.5 SOL from
  the gas reserve, and that part enters the JitoSOL holding at zero cost.
  Such cases are disclosed together with the gas reserve.
- **The reserve runs out while fees, tips or rent still have to be paid.**
  The SOL comes from the SOL holding at its average cost, and that cost is
  charged to realized PnL.

## Valuation: close everything and sell now

Every figure is taken at one moment, under one scenario: all open positions
are closed and every token is sold for USDC right now. Nothing is sent to
the chain.

1. **Open Orca positions are closed virtually.**
   - The position's current contents are computed from its liquidity and the
     pool's current price.
   - Uncollected fees and rewards are added. The Orca program computes them
     itself, in a simulation of its `update_fees_and_rewards` instruction.
   - The close is then booked like a real one: the net difference with what
     went in is a trade, and fees follow the fee rules. Fees in stablecoins
     are realized; fees in tokens enter the holdings at zero cost basis.

   There is one difference from a real close. If the position has converted
   part of a token into stablecoins, that is a **virtual sale**, and its
   result counts towards that token's *unrealized* PnL. Unlike a fee, that
   part is not fixed yet: it turns back into the token if the price moves
   back.
2. **Pending Kamino farm rewards are added.** The amount is read from the
   farm's user account after a simulation of the farm program's own refresh,
   so it is exactly what a harvest would pay at that moment.
3. **Each token holding is quoted on Jupiter in full**, as one sell order
   into USDC, with the tokens from step 1 included. The quote includes price
   impact, so a large holding of an illiquid token is worth less than
   spot × quantity. Exit value / quantity is the **exit price**.
   - A holding with no Jupiter route is valued at its cost basis, so its
     unrealized PnL is zero.
   - A token with no route and no cost basis is treated as spam: it is
     listed and counts for nothing.
4. **Kamino shares are valued at the current share price**: the vault's
   assets net of its fees, divided by the shares issued, as stored in the
   vault account. Checked against a real withdrawal: the formula's price
   per share was within 0.002% of what the vault paid.

Only current prices are used; no historical prices. The result is therefore
a snapshot: an hour later it will differ.

## The three figures

### Realized PnL

```
realized PnL = sum of (proceeds - cost of tokens sold)   over tokens and Kamino shares
             + yield of stablecoin Kamino vaults still in the vault
               (shares at the current share price - their cost basis)
             + Orca fees and rewards earned in stablecoins, collected or not
             + Kamino farm rewards earned in stablecoins, harvested or not
             + other stablecoin income (airdrops)
             + result of stablecoin-for-stablecoin swaps (usually a loss)
             - cost of SOL taken from the SOL holding for gas (if the reserve ran out)
```

Fees and rewards received as tokens are not in realized PnL until those
tokens are sold. Until then they sit in the holdings at zero cost basis and
show up in unrealized PnL.

### Unrealized PnL

Per token:

```
unrealized PnL = exit value - cost basis
               + result of virtual sales inside open Orca positions
```

The total is the sum over all tokens. Stablecoin amounts never enter it:
uncollected stablecoin fees, pending stablecoin rewards and the yield of
stablecoin vaults are already realized.

### Money in and out

- **Deposited** and **withdrawn**: plain stablecoin transfers into and out
  of the wallet.
- **Worth now** adds up:
  - the Jupiter exit value of every token holding;
  - Kamino shares at the current share price;
  - stablecoins in the wallet and in open Orca positions, plus stablecoin
    fees and rewards earned but not collected yet;
  - holdings with no Jupiter route, at cost basis.
- **Gain** = worth now − deposited + withdrawn.

The gain splits into realized PnL, unrealized PnL and, when it applies, one
line of adjustments that are neither:

```
adjustments = - cost basis of tokens transferred out of the wallet
              + unexplained stablecoin inflows - unexplained stablecoin outflows
              - cost basis of tokens in unexplained outflows
```

The gas reserve is excluded from all of these figures. SOL deposited and the
SOL left in the reserve are reported separately, in SOL.

## From transactions to events

The history is every transaction that touches the wallet or one of its token
accounts, ordered by slot. Within a slot, transactions follow the order of
the wallet's own history. Each transaction becomes accounting events as
follows.

1. **A failed transaction** contributes only its network fee, if the wallet
   paid it.
2. **A transaction made only of plain transfers** is a deposit into the
   wallet or a withdrawal from it.
3. For any other transaction, compute the wallet's **economic balance
   change** per asset from the transaction's actual pre- and post-balances:
   - SOL and wrapped SOL are merged;
   - the network fee and rent are separated out.

   Rent is tracked per account the wallet creates or closes, including the
   way Orca's dynamic tick arrays grow when liquidity is added and shrink
   when it is removed.
4. **Recognize Orca Whirlpool and Kamino instructions.** The token transfers
   inside each instruction give its part of the balance change:

   | Instruction | Event |
   |---|---|
   | Orca: increase or decrease liquidity | Assets move into or out of a position. No holding changes |
   | Orca: close position | The position's net trade |
   | Orca: collect fees, collect reward | Fees and rewards |
   | Kamino vault: deposit, withdraw | Purchase or sale of shares |
   | Kamino farm: stake, unstake | None: the shares stay in their holding |
   | Kamino farm: harvest reward | Rewards |

5. **What is left** (balance change minus recognized parts) is classified by
   its shape:
   - assets both in and out are a **trade**, whichever program routed it:
     Jupiter, DFlow, Kamino Swap, Binance Wallet, a direct pool swap, or a
     program with no known name. Both sides come from the actual balances,
     so the amounts are exact even then;
   - a SOL leg of up to 0.001 SOL next to an otherwise complete swap is a
     tip or a refund, and goes to the gas reserve;
   - a leftover of only SOL, up to 0.01 SOL out, is a tip;
   - a leftover with nothing going out, in a transaction whose fee payer is
     not the wallet, is an airdrop;
   - anything else is **unexplained**. It is flagged rather than guessed,
     and kept out of both PnL figures: stablecoins and the cost basis of
     tokens going out are booked to the adjustments line, and tokens coming
     in enter their holdings at zero cost basis.

## Checks

- **Money identity.** Gain = realized PnL + unrealized PnL + adjustments, to
  the cent. Exit values appear on both sides and cancel, so this checks the
  bookkeeping, not the prices: every stablecoin and every unit of cost basis
  in the history is accounted for.
- **Reconciliation with the chain, per asset.** The quantity the history
  arrives at must match what is on-chain now, to one part in a million.
  This covers stablecoins, tokens and Kamino shares:
  - in the wallet;
  - in open Orca positions, uncollected fees and rewards included;
  - staked in Kamino farms, and the rewards pending there.

  For SOL, the history's quantity is the SOL holding plus the SOL available
  in the gas reserve.
- **Positions.** The open positions in the history must match the position
  NFTs in the wallet.
- **Rent.** The rent the gas reserve counts as locked must equal the rent
  registered for the accounts still open.
- **Holdings never go negative.** If the history takes more out of a holding
  than it has, the shortfall is taken at zero cost and flagged.

A mismatch in any of these means an event was missed or misclassified.

## Assumptions and limitations

- **Average cost, not FIFO.** It gives a single break-even price per token,
  which suits deciding when and at what price to sell.
- **Stablecoins count at exactly 1 USD.** A depeg is not reflected, and
  Jupiter quotes are taken in USDC.
- **Tokens that arrive from outside have no known cost.** SOL goes to the
  gas reserve; any other token enters its holding at zero cost basis.
  Whatever such a token later sells for counts as gain in full.
- **Network costs are outside the PnL.** Fees, tips and rent are paid in SOL
  that has no cost basis, so they reduce neither PnL figure unless the
  reserve runs out. They are reported in SOL.
- **An Orca position is netted once, at close.** A token that a position
  converts into and pays out in a partial withdrawal enters its holding only
  when the position closes. Selling it before that overdraws the holding and
  is flagged.
- **A Jupiter quote is one order for the whole holding.** Selling in parts
  may get a different price, and quotes change from minute to minute.
- **The Kamino share price is as of the vault's last refresh**, which
  happens on every deposit, withdrawal and crank. Interest accrued since
  then is not included. It is usually a matter of minutes.
- **Kamino vaults are assumed to hold a stablecoin.** The gain of a vault on
  any other token would follow that token and stay unrealized, with the
  underlying token valued at its Jupiter exit quote. That case is not
  covered.
- **A trade with more than one token on a side** (rare) is split between
  them by current Jupiter spot prices, the only place where a price other
  than an exit quote is used. Without a price, the split is equal and
  flagged. In a token-for-token swap, stablecoins paid alongside add to the
  cost carried over; stablecoins received alongside are a partial sale, also
  flagged.
- **Protocols recognized by name are Orca Whirlpool, Kamino vaults and
  Kamino farms.** A deposit into any other protocol shows up in one of two
  ways:
  - as a swap into its receipt token, if the protocol issues one;
  - as an unexplained outflow, if it does not, and is then flagged.
- **The history must be complete.** A transaction pruned by the RPC
  endpoint, or one that touched only a token account closed since, is
  missing from the books. The reconciliation with the chain shows the
  difference.
