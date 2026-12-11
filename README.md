# LongTail Scout — Solana Token Due-Diligence Agent

An agent that does the first pass of Solana token due diligence for you, grounded
in live data: **every number it prints is fetched at runtime and links to its
source.** Nothing is invented, nothing is hard-coded.

Built for the **Long Tail: CoinGecko API Hackathon on Solana** (AI Agents track),
11 December 2026.

## What it does

1. **Scout** — scans trending (or newest) Solana DEX pools and risk-screens each
   one with a transparent, graduated rule set: liquidity depth, volume/liquidity
   (wash-trading smell), FDV/liquidity on shallow pools (exit slippage), pool
   age, 1h/24h volatility, buy/sell flow balance, unique-trader count. Output:
   a ranked brief with a summary line, safest first, each pool linked to its
   data page. The newest-pool scan is where rugs are born — flagged on sight.
2. **Due diligence** — give it any Solana mint address (or BONK/JUP/SOL/USDC) and
   it writes a memo with a deterministic **verdict grade (A–F)** and the reasons
   behind it: price, FDV, market cap, total visible DEX liquidity, liquidity
   concentration, top pools, and the onchain facts that matter — mint
   authority, freeze authority, decimals, supply — read straight from Solana
   mainnet RPC. Issuer-controlled stablecoins (USDC/USDT) are graded correctly:
   live authority there is expected, not a rug flag.
3. **Compare** — side-by-side verdicts for up to 5 tokens, safest first pass wins.
4. **Watchlist** — the agent remembers tokens you care about and alerts on
   ±20% price moves, −30% liquidity drops, new flags, or grade changes.
5. **Web UI** — the same agent behind buttons (scout / newest / dd / compare),
   for judges and humans. `--json` on every command for other agents.

Who uses it next week: anyone about to ape a trending Solana token who wants the
red flags (live mint authority, $20K liquidity, 100x volume/liquidity) in ten
seconds instead of opening six tabs.

## Run it (no dependencies, Python 3.9+ stdlib only)

```bash
python3 app.py scout            # trending-pool brief (add --new for newest pools)
python3 app.py dd BONK          # due-diligence memo + verdict (or any mint address)
python3 app.py compare BONK JUP USDC   # side-by-side, safest first
python3 app.py watch add BONK   # watchlist; then: watch check / list / remove
python3 app.py serve 8765       # web UI at http://localhost:8765
python3 tests.py                # offline unit tests (scoring + verdict)
```

Sample real outputs are in [`examples/`](examples/).

## How CoinGecko API is used

- **CoinGecko API** (`/simple/price`) for the SOL reference price and 24h change
  that anchors every brief.
- **GeckoTerminal onchain API** (CoinGecko's onchain data) for Solana DEX pools:
  trending pools, per-token pools, price, liquidity reserve, 24h volume, FDV,
  price change, transaction counts, pool creation time. This data *is* the
  product — remove it and the agent has nothing to say.
- Works on public endpoints with no key; set `COINGECKO_API_KEY` (see
  `.env.example`) to use a hackathon Analyst key for higher limits.
- Attribution: "Data by CoinGecko / GeckoTerminal" is shown in the UI and in
  every memo.

## How Solana is used

- All pools screened are **Solana DEX pools** (Raydium/Orca/Meteora etc. via
  GeckoTerminal's `solana` network).
- **Solana mainnet RPC** (`getAccountInfo` jsonParsed + `getTokenSupply`) reads
  each token's mint account directly: mint authority, freeze authority,
  decimals, supply — the checks a price chart can't give you.
- Read-only by design: no wallet, no signing, no funds ever move.

## Design choices

- **Grounded or silent:** if an upstream call fails, the agent errors loudly
  instead of guessing. Scores are deterministic rules printed next to the flags
  that produced them, so a judge can audit every deduction.
- **Zero dependencies:** one Python file, stdlib only — a judge runs it in
  seconds from this README. 60-second disk cache + retry/backoff on
  429/5xx keep it polite under rate limits; errors are friendly and loud,
  never a traceback or a guess.

## License

MIT. Not financial advice.

## Screenshots

![Scout brief](screenshots/scout.png)
![Due-diligence memo](screenshots/dd-bonk.png)
![Compare](screenshots/compare.png)
