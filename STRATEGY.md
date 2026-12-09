# Strategy

The bot trades ETH, SOL and RAY against BTC on 15-minute candles. The score
is the final BTC multiplied by (1 - worst drawdown), so the bot is built to
keep the drawdown shallow first and to grow the balance second.

## Ledger replica

The bot mirrors the contest ledger in integer pBTC math: it tracks its BTC
balance, its position quantities, the latest close of every asset, and the
orders it has decided that are waiting to fill at the next candle's open,
including the buy-spend reservation rule. The replica re-converges to the
real ledger at every step boundary; inside a step it can differ from the
grader's total-holdings figure by the pending trades' one-step slippage
(typically well under 1%), which only ever makes its sizing slightly
conservative.

## Signals

For each asset the bot keeps the full history of closes it has seen. The
momentum signal is the return over the last 88 candles (22 hours). An asset
turns "on" when that return rises above +0.75% and turns "off" when it
falls below -0.5%; between the two thresholds it keeps its previous state,
which avoids flip-flopping around zero. The parameters sit in the middle
of a broad plateau of similar settings on the practice window, chosen for
robustness rather than for the single best practice score.

## Sizing

The risk budget is 90% of equity, split equally among the assets that are
on, with a cap of 50% per asset. The bot compares each asset's current
weight with its target and trades only when the gap reaches the contest's
20% minimum trade size, rounding the trade to the gap. This keeps the
number of trades, and therefore the 0.3% fees, low.

## Drawdown brake

At every step close the bot marks its equity and its running peak. If the
equity falls more than 6% below the peak, all targets go to zero for the
next 32 steps: positions are sold back into BTC and the bot waits. The
brake caps the worst drawdown near the trigger level instead of letting a
trend reversal compound it, which protects the (1 - drawdown) multiplier.

## Determinism

The bot uses no randomness, no clock and no network; the same candle stream
always produces the same decisions.
