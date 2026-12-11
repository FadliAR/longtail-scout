#!/usr/bin/env python3
"""LongTail Scout — Solana token due-diligence agent.

Grounded by design: every number in the memo comes from a live API call and
carries its source. Data: CoinGecko API (prices) + GeckoTerminal onchain API
(CoinGecko's onchain data: Solana DEX pools) + Solana mainnet RPC (mint
authority, supply, decimals). No API key required for the public endpoints;
set COINGECKO_API_KEY to use a hackathon Analyst key (higher limits).

Usage:
  python3 app.py scout                 # scan trending Solana pools, risk-screen
  python3 app.py dd <mint-address>     # due-diligence memo for one token
  python3 app.py dd BONK               # presets: SOL BONK JUP USDC
  python3 app.py serve [port]          # web UI (default 8765)
"""
import json, os, sys, urllib.request, urllib.error
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

CG = "https://api.coingecko.com/api/v3"
GT = "https://api.geckoterminal.com/api/v2"
RPC = os.environ.get("SOLANA_RPC", "https://api.mainnet-beta.solana.com")
KEY = os.environ.get("COINGECKO_API_KEY", "")
PRESETS = {
    "SOL": "So11111111111111111111111111111111111111112",
    "BONK": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
    "JUP": "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",
    "USDC": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
}

def get(url):
    req = urllib.request.Request(url, headers={"Accept": "application/json",
        "User-Agent": "longtail-scout/1.0", **({"x-cg-demo-api-key": KEY} if KEY else {})})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r)

def rpc(method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(RPC, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.load(r).get("result")

def fnum(x):
    try: return float(x)
    except (TypeError, ValueError): return None

def money(x):
    if x is None: return "n/a"
    if abs(x) >= 1e9: return f"${x/1e9:.2f}B"
    if abs(x) >= 1e6: return f"${x/1e6:.2f}M"
    if abs(x) >= 1e3: return f"${x/1e3:.1f}K"
    return f"${x:.4g}"

def pool_view(p):
    a = p["attributes"]
    liq, vol, fdv = fnum(a.get("reserve_in_usd")), fnum((a.get("volume_usd") or {}).get("h24")), fnum(a.get("fdv_usd"))
    chg = fnum(((a.get("price_change_percentage") or {}).get("h24")))
    tx = (a.get("transactions") or {}).get("h24") or {}
    created = a.get("pool_created_at") or ""
    age_d = None
    try:
        age_d = (datetime.now(timezone.utc) - datetime.fromisoformat(created.replace("Z", "+00:00"))).days
    except ValueError: pass
    flags, score = [], 100
    if liq is not None and liq < 10_000: flags.append("thin liquidity (<$10K)"); score -= 35
    elif liq is not None and liq < 100_000: flags.append("low liquidity (<$100K)"); score -= 15
    if liq and vol is not None and vol / liq > 5: flags.append(f"volume/liquidity {vol/liq:.1f}x (wash/churn risk)"); score -= 15
    if liq and fdv and fdv / liq > 50: flags.append(f"FDV/liquidity {fdv/liq:.0f}x (exit will move price)"); score -= 15
    if age_d is not None and age_d < 2: flags.append(f"pool only {age_d}d old"); score -= 15
    if chg is not None and abs(chg) > 100: flags.append(f"24h move {chg:+.0f}% (extreme volatility)"); score -= 10
    buys, sells = tx.get("buys"), tx.get("sells")
    if buys and sells and (buys > 3 * max(sells, 1) or sells > 3 * max(buys, 1)):
        flags.append(f"one-sided flow {buys} buys / {sells} sells"); score -= 10
    return {"name": a.get("name"), "address": a.get("address"), "price_usd": fnum(a.get("base_token_price_usd")),
            "liquidity_usd": liq, "volume_24h_usd": vol, "fdv_usd": fdv, "change_24h_pct": chg,
            "age_days": age_d, "buys_24h": buys, "sells_24h": sells,
            "risk_score": max(score, 0), "flags": flags,
            "source": f"https://www.geckoterminal.com/solana/pools/{a.get('address')}"}

def scout():
    data = get(f"{GT}/networks/solana/trending_pools?page=1")["data"]
    pools = sorted((pool_view(p) for p in data), key=lambda x: -x["risk_score"])
    sol = get(f"{CG}/simple/price?ids=solana&vs_currencies=usd&include_24hr_change=true")["solana"]
    return {"generated_at": datetime.now(timezone.utc).isoformat(),
            "sol_price_usd": sol["usd"], "sol_24h_change_pct": sol.get("usd_24h_change"),
            "sol_source": "CoinGecko API /simple/price", "pools": pools}

def dd(mint):
    mint = PRESETS.get(mint.upper(), mint)
    tok = get(f"{GT}/networks/solana/tokens/{mint}")["data"]["attributes"]
    pools = [pool_view(p) for p in get(f"{GT}/networks/solana/tokens/{mint}/pools?page=1")["data"]]
    pools.sort(key=lambda x: -(x["liquidity_usd"] or 0))
    info = rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
    mint_info = (((info or {}).get("value") or {}).get("data") or {}).get("parsed", {}).get("info", {})
    supply = rpc("getTokenSupply", [mint]) or {}
    flags = []
    if mint_info.get("mintAuthority"): flags.append("mint authority still live (supply can inflate)")
    if mint_info.get("freezeAuthority"): flags.append("freeze authority live (accounts can be frozen)")
    total_liq = sum(p["liquidity_usd"] or 0 for p in pools)
    if total_liq < 100_000: flags.append(f"total visible liquidity only {money(total_liq)}")
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "mint": mint,
            "name": tok.get("name"), "symbol": tok.get("symbol"),
            "price_usd": fnum(tok.get("price_usd")), "fdv_usd": fnum(tok.get("fdv_usd")),
            "market_cap_usd": fnum(tok.get("market_cap_usd")),
            "total_liquidity_usd": total_liq, "pools": pools[:5],
            "solana_rpc": {"decimals": mint_info.get("decimals"),
                           "mint_authority": mint_info.get("mintAuthority"),
                           "freeze_authority": mint_info.get("freezeAuthority"),
                           "supply_ui": (supply.get("value") or {}).get("uiAmountString")},
            "flags": flags,
            "sources": [f"https://www.geckoterminal.com/solana/tokens/{mint}",
                        "Solana mainnet RPC getAccountInfo/getTokenSupply"]}

def memo_scout(r):
    lines = [f"# LongTail Scout — Solana trending-pool brief",
             f"Generated {r['generated_at']} · SOL {money(r['sol_price_usd'])} ({r['sol_24h_change_pct']:+.2f}% 24h, {r['sol_source']})",
             "", "| Pool | Price | Liquidity | Vol 24h | FDV | 24h | Age | Score | Flags |",
             "|---|---|---|---|---|---|---|---|---|"]
    for p in r["pools"]:
        lines.append(f"| [{p['name']}]({p['source']}) | {money(p['price_usd'])} | {money(p['liquidity_usd'])} | "
                     f"{money(p['volume_24h_usd'])} | {money(p['fdv_usd'])} | "
                     f"{p['change_24h_pct']:+.1f}% | {p['age_days']}d | {p['risk_score']}/100 | {'; '.join(p['flags']) or 'none'} |"
                     if p["change_24h_pct"] is not None else f"| {p['name']} | — | {money(p['liquidity_usd'])} | — | — | — | — | {p['risk_score']}/100 | {'; '.join(p['flags'])} |")
    lines += ["", "Score = transparent rule screen (liquidity, vol/liq, FDV/liq, age, volatility, flow balance).",
              "Every figure links to its GeckoTerminal (CoinGecko onchain) pool page. Not financial advice."]
    return "\n".join(lines)

def memo_dd(r):
    s = r["solana_rpc"]
    lines = [f"# Due-diligence memo — {r['name']} ({r['symbol']})",
             f"Mint `{r['mint']}` · generated {r['generated_at']}",
             f"- Price {money(r['price_usd'])} · FDV {money(r['fdv_usd'])} · market cap {money(r['market_cap_usd'])}",
             f"- Total visible DEX liquidity {money(r['total_liquidity_usd'])} across top pools",
             f"- Solana RPC: decimals {s['decimals']}, supply {s['supply_ui']}, "
             f"mint authority {s['mint_authority'] or 'revoked'}, freeze authority {s['freeze_authority'] or 'revoked'}",
             f"- Flags: {'; '.join(r['flags']) or 'none'}", "", "Top pools by liquidity:"]
    for p in r["pools"]:
        lines.append(f"- [{p['name']}]({p['source']}) liq {money(p['liquidity_usd'])}, vol24h {money(p['volume_24h_usd'])}, "
                     f"score {p['risk_score']}/100{(' — ' + '; '.join(p['flags'])) if p['flags'] else ''}")
    lines += ["", "Sources: " + " · ".join(r["sources"]), "Data by CoinGecko / GeckoTerminal. Not financial advice."]
    return "\n".join(lines)

HTML = """<!doctype html><meta charset=utf-8><title>LongTail Scout</title>
<style>body{font-family:system-ui;max-width:900px;margin:2rem auto;padding:0 1rem;background:#0b0e14;color:#e6e6e6}
input,button{font-size:1rem;padding:.5rem}pre{white-space:pre-wrap;background:#151a24;padding:1rem;border-radius:8px}
a{color:#7ee787}</style><h1>🦎 LongTail Scout</h1>
<p>Solana token due-diligence agent. Every number is fetched live and sourced — nothing invented.</p>
<button onclick="go('/api/scout')">Scan trending Solana pools</button>
<input id=m placeholder="Mint address or BONK/JUP/SOL/USDC" size=44>
<button onclick="go('/api/dd?mint='+encodeURIComponent(document.getElementById('m').value))">Due diligence</button>
<pre id=out>Pick an action…</pre>
<p><small>Data by <a href="https://www.coingecko.com">CoinGecko</a> API + GeckoTerminal onchain + Solana RPC. Not financial advice.</small></p>
<script>async function go(u){out.textContent='Fetching live data…';const r=await fetch(u);out.textContent=await r.text()}</script>"""

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        try:
            if u.path == "/": body, ct = HTML, "text/html"
            elif u.path == "/api/scout": body, ct = memo_scout(scout()), "text/plain"
            elif u.path == "/api/dd":
                body, ct = memo_dd(dd(parse_qs(u.query)["mint"][0])), "text/plain"
            else: self.send_response(404); self.end_headers(); return
            b = body.encode(); self.send_response(200)
            self.send_header("Content-Type", ct + "; charset=utf-8")
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        except Exception as e:
            self.send_response(502); self.end_headers(); self.wfile.write(f"upstream error: {e}".encode())
    def log_message(self, *a): pass

if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "scout"
    if cmd == "scout": print(memo_scout(scout()))
    elif cmd == "dd": print(memo_dd(dd(sys.argv[2])))
    elif cmd == "serve":
        port = int(sys.argv[2]) if len(sys.argv) > 2 else 8765
        print(f"LongTail Scout on http://localhost:{port}")
        HTTPServer(("0.0.0.0", port), H).serve_forever()
    else: print(__doc__); sys.exit(2)
