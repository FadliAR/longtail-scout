#!/usr/bin/env python3
"""LongTail Scout — Solana token due-diligence agent.

Grounded by design: every number in the memo comes from a live API call and
carries its source. Data: CoinGecko API (prices) + GeckoTerminal onchain API
(CoinGecko's onchain data: Solana DEX pools) + Solana mainnet RPC (mint
authority, supply, decimals). No API key required for the public endpoints;
set COINGECKO_API_KEY to use a hackathon Analyst key (higher limits).

Usage:
  python3 app.py scout [--new] [--json]   # trending (or newest) Solana pools, risk-screened
  python3 app.py dd <mint|BONK> [--json]  # due-diligence memo + verdict for one token
  python3 app.py compare BONK JUP SOL     # side-by-side memos, safest first
  python3 app.py watch add <mint|BONK>    # watchlist with change alerts
  python3 app.py watch check              # re-check watchlist, alert on big moves/new flags
  python3 app.py watch list|remove <mint>
  python3 app.py serve [port]             # web UI (default 8765)
Presets: SOL BONK JUP USDC. Read-only: no wallet, no signing, no funds move.
"""
import hashlib, json, os, sys, time, urllib.request, urllib.error
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, parse_qs

CG = "https://api.coingecko.com/api/v3"
GT = "https://api.geckoterminal.com/api/v2"
RPC = os.environ.get("SOLANA_RPC", "https://api.mainnet-beta.solana.com")
KEY = os.environ.get("COINGECKO_API_KEY", "")
CACHE_DIR = os.environ.get("LTS_CACHE_DIR", os.path.expanduser("~/.cache/longtail-scout"))
CACHE_TTL = int(os.environ.get("LTS_CACHE_TTL", "60"))
WATCH_FILE = os.environ.get("LTS_WATCH_FILE", os.path.expanduser("~/.longtail-scout-watch.json"))
PRESETS = {
    "SOL": "So11111111111111111111111111111111111111112",
    "BONK": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
    "JUP": "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN",
    "USDC": "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
}

class UpstreamError(Exception):
    pass

def _cache_path(url):
    return os.path.join(CACHE_DIR, hashlib.sha256(url.encode()).hexdigest() + ".json")

def get(url, retries=3):
    """GET JSON with 60s disk cache + retry/backoff on 429/5xx. Errors loudly, never guesses."""
    if CACHE_TTL > 0:
        try:
            p = _cache_path(url)
            if time.time() - os.path.getmtime(p) < CACHE_TTL:
                with open(p) as f: return json.load(f)
        except (OSError, ValueError):
            pass
    last = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json",
                "User-Agent": "longtail-scout/2.0", **({"x-cg-demo-api-key": KEY} if KEY else {})})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.load(r)
            if CACHE_TTL > 0:
                try:
                    os.makedirs(CACHE_DIR, exist_ok=True)
                    with open(_cache_path(url), "w") as f: json.dump(data, f)
                except OSError:
                    pass
            return data
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504) or attempt == retries - 1:
                raise UpstreamError(f"GET {url.split('?')[0]} -> HTTP {e.code}") from e
            time.sleep(2 ** attempt * 2)
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            last = e
            if attempt == retries - 1:
                raise UpstreamError(f"GET {url.split('?')[0]} failed: {e}") from e
            time.sleep(2 ** attempt)
    raise UpstreamError(str(last))

def rpc(method, params):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(RPC, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            out = json.load(r)
    except Exception as e:
        raise UpstreamError(f"Solana RPC {method} failed: {e}") from e
    if out.get("error"):
        raise UpstreamError(f"Solana RPC {method}: {out['error']}")
    return out.get("result")

def fnum(x):
    try: return float(x)
    except (TypeError, ValueError): return None

def money(x):
    if x is None: return "n/a"
    if abs(x) >= 1e9: return f"${x/1e9:.2f}B"
    if abs(x) >= 1e6: return f"${x/1e6:.2f}M"
    if abs(x) >= 1e3: return f"${x/1e3:.1f}K"
    return f"${x:.4g}"

def resolve(token):
    return PRESETS.get(token.upper(), token)

def pool_view(p):
    a = p["attributes"]
    liq = fnum(a.get("reserve_in_usd"))
    vol = fnum((a.get("volume_usd") or {}).get("h24"))
    fdv = fnum(a.get("fdv_usd"))
    chg = a.get("price_change_percentage") or {}
    chg24, chg1 = fnum(chg.get("h24")), fnum(chg.get("h1"))
    tx = (a.get("transactions") or {}).get("h24") or {}
    buys, sells = tx.get("buys"), tx.get("sells")
    buyers, sellers = tx.get("buyers"), tx.get("sellers")
    created = a.get("pool_created_at") or ""
    age_d = None
    try:
        age_d = (datetime.now(timezone.utc) - datetime.fromisoformat(created.replace("Z", "+00:00"))).days
    except ValueError:
        pass
    flags, score = [], 100
    # Graduated, auditable deductions — every point lost names its reason.
    if liq is not None:
        if liq < 10_000: flags.append("thin liquidity (<$10K)"); score -= 35
        elif liq < 50_000: flags.append("low liquidity (<$50K)"); score -= 20
        elif liq < 100_000: flags.append("modest liquidity (<$100K)"); score -= 10
    if liq and vol is not None:
        ratio = vol / liq
        if ratio > 20: flags.append(f"volume/liquidity {ratio:.0f}x (wash/churn risk)"); score -= 20
        elif ratio > 5: flags.append(f"volume/liquidity {ratio:.1f}x (churn risk)"); score -= 10
    if liq and fdv:
        ratio = fdv / liq
        # Only an exit-risk flag when the pool itself is shallow; a deep pool
        # of a large token is not penalised for the token's total FDV.
        if ratio > 50 and liq < 100_000:
            flags.append(f"FDV/liquidity {ratio:.0f}x on a shallow pool (exit will move price)"); score -= 15
        elif ratio > 200 and liq < 500_000:
            flags.append(f"FDV/liquidity {ratio:.0f}x (thin exit vs valuation)"); score -= 8
    if age_d is not None:
        if age_d < 1: flags.append("pool under 1 day old"); score -= 20
        elif age_d < 7: flags.append(f"pool only {age_d}d old"); score -= 10
    if chg24 is not None and abs(chg24) > 100:
        flags.append(f"24h move {chg24:+.0f}% (extreme volatility)"); score -= 10
    elif chg1 is not None and abs(chg1) > 30:
        flags.append(f"1h move {chg1:+.0f}% (spiking now)"); score -= 8
    if buys and sells and (buys > 3 * max(sells, 1) or sells > 3 * max(buys, 1)):
        flags.append(f"one-sided flow {buys} buys / {sells} sells"); score -= 10
    if buyers is not None and sellers is not None and 0 < buyers + sellers < 20:
        flags.append(f"only {buyers + sellers} unique traders 24h"); score -= 8
    return {"name": a.get("name"), "address": a.get("address"),
            "price_usd": fnum(a.get("base_token_price_usd")),
            "liquidity_usd": liq, "volume_24h_usd": vol, "fdv_usd": fdv,
            "change_24h_pct": chg24, "change_1h_pct": chg1, "age_days": age_d,
            "buys_24h": buys, "sells_24h": sells, "buyers_24h": buyers, "sellers_24h": sellers,
            "risk_score": max(score, 0), "flags": flags,
            "source": f"https://www.geckoterminal.com/solana/pools/{a.get('address')}"}

def scout(new=False):
    kind = "new_pools" if new else "trending_pools"
    data = get(f"{GT}/networks/solana/{kind}?page=1")["data"]
    pools = sorted((pool_view(p) for p in data), key=lambda x: -x["risk_score"])
    sol = get(f"{CG}/simple/price?ids=solana&vs_currencies=usd&include_24hr_change=true")["solana"]
    flagged = sum(1 for p in pools if p["flags"])
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "mode": "new" if new else "trending",
            "sol_price_usd": sol["usd"], "sol_24h_change_pct": sol.get("usd_24h_change"),
            "sol_source": "CoinGecko API /simple/price",
            "summary": f"{len(pools)} pools screened, {flagged} with risk flags, "
                       f"{sum(1 for p in pools if p['risk_score'] >= 80)} scoring 80+",
            "pools": pools}

STABLE_MINTS = {PRESETS["USDC"],
                "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"}  # USDC, USDT

def verdict(total_liq, flags, mint_auth, freeze_auth, top_share, stable=False):
    """Deterministic grade from the same facts printed in the memo."""
    score, reasons = 100, []
    if stable and (mint_auth or freeze_auth):
        reasons.append("issuer-controlled stablecoin (live authority is expected, not a rug flag)")
    else:
        if mint_auth: score -= 30; reasons.append("live mint authority")
        if freeze_auth: score -= 20; reasons.append("live freeze authority")
    if total_liq < 10_000: score -= 35; reasons.append("under $10K visible liquidity")
    elif total_liq < 100_000: score -= 20; reasons.append("under $100K visible liquidity")
    elif total_liq < 500_000: score -= 8; reasons.append("under $500K visible liquidity")
    if top_share is not None and top_share > 80:
        score -= 10; reasons.append(f"{top_share:.0f}% of liquidity in one pool")
    score = max(score, 0)
    grade = "A" if score >= 90 else "B" if score >= 75 else "C" if score >= 55 else "D" if score >= 35 else "F"
    label = {"A": "clean first pass", "B": "mostly clean, check flags", "C": "caution",
             "D": "high risk", "F": "avoid until proven otherwise"}[grade]
    return {"grade": grade, "score": score, "label": label,
            "reasons": reasons or ["authorities revoked, deep visible liquidity"]}

def dd(mint):
    mint = resolve(mint)
    tok = get(f"{GT}/networks/solana/tokens/{mint}")["data"]["attributes"]
    pools = [pool_view(p) for p in get(f"{GT}/networks/solana/tokens/{mint}/pools?page=1")["data"]]
    pools.sort(key=lambda x: -(x["liquidity_usd"] or 0))
    info = rpc("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
    mint_info = (((info or {}).get("value") or {}).get("data") or {}).get("parsed", {}).get("info", {})
    supply = rpc("getTokenSupply", [mint]) or {}
    total_liq = sum(p["liquidity_usd"] or 0 for p in pools)
    top_share = (100 * (pools[0]["liquidity_usd"] or 0) / total_liq) if pools and total_liq else None
    flags = []
    stable = mint in STABLE_MINTS
    if mint_info.get("mintAuthority") and not stable: flags.append("mint authority still live (supply can inflate)")
    if mint_info.get("freezeAuthority") and not stable: flags.append("freeze authority live (accounts can be frozen)")
    if total_liq < 100_000: flags.append(f"total visible liquidity only {money(total_liq)}")
    if top_share is not None and top_share > 80:
        flags.append(f"liquidity concentrated: top pool holds {top_share:.0f}%")
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "mint": mint,
            "name": tok.get("name"), "symbol": tok.get("symbol"),
            "price_usd": fnum(tok.get("price_usd")), "fdv_usd": fnum(tok.get("fdv_usd")),
            "market_cap_usd": fnum(tok.get("market_cap_usd")),
            "total_liquidity_usd": total_liq, "top_pool_share_pct": top_share,
            "pools": pools[:5],
            "solana_rpc": {"decimals": mint_info.get("decimals"),
                           "mint_authority": mint_info.get("mintAuthority"),
                           "freeze_authority": mint_info.get("freezeAuthority"),
                           "supply_ui": (supply.get("value") or {}).get("uiAmountString")},
            "flags": flags,
            "verdict": verdict(total_liq, flags, mint_info.get("mintAuthority"),
                               mint_info.get("freezeAuthority"), top_share, stable=stable),
            "sources": [f"https://www.geckoterminal.com/solana/tokens/{mint}",
                        "Solana mainnet RPC getAccountInfo/getTokenSupply"]}

def compare(tokens):
    rows = [dd(t) for t in tokens]
    rows.sort(key=lambda r: -r["verdict"]["score"])
    return {"generated_at": datetime.now(timezone.utc).isoformat(), "tokens": rows,
            "safest": rows[0]["symbol"] if rows else None}

# --- watchlist: the agent remembers, re-checks, and alerts on change ---
def _watch_load():
    try:
        with open(WATCH_FILE) as f: return json.load(f)
    except (OSError, ValueError):
        return {}

def _watch_save(state):
    with open(WATCH_FILE, "w") as f: json.dump(state, f, indent=2)

def _snapshot(r):
    return {"symbol": r["symbol"], "price_usd": r["price_usd"],
            "total_liquidity_usd": r["total_liquidity_usd"],
            "flags": r["flags"], "grade": r["verdict"]["grade"],
            "checked_at": r["generated_at"]}

def watch(action, token=None):
    state = _watch_load()
    if action == "list":
        if not state: return "Watchlist empty. Add one: python3 app.py watch add BONK"
        return "\n".join(f"- {s['symbol']} ({m}) grade {s['grade']}, "
                         f"price {money(s['price_usd'])}, liq {money(s['total_liquidity_usd'])}, "
                         f"checked {s['checked_at']}" for m, s in state.items())
    if action == "add":
        r = dd(token); state[r["mint"]] = _snapshot(r); _watch_save(state)
        return f"Watching {r['symbol']} ({r['mint']}) — grade {r['verdict']['grade']}, " \
               f"price {money(r['price_usd'])}, liquidity {money(r['total_liquidity_usd'])}. " \
               f"Run `watch check` later; I alert on ±20% price, -30% liquidity, new flags, grade change."
    if action == "remove":
        mint = resolve(token)
        gone = state.pop(mint, None); _watch_save(state)
        return f"Removed {gone['symbol']} from watchlist." if gone else "Not on watchlist."
    if action == "check":
        if not state: return "Watchlist empty. Add one: python3 app.py watch add BONK"
        lines, alerts = [], 0
        for mint, old in list(state.items()):
            r = dd(mint); new = _snapshot(r); notes = []
            if old["price_usd"] and new["price_usd"]:
                pct = 100 * (new["price_usd"] / old["price_usd"] - 1)
                if abs(pct) >= 20: notes.append(f"price {pct:+.0f}% since last check")
            if old["total_liquidity_usd"] and new["total_liquidity_usd"] < 0.7 * old["total_liquidity_usd"]:
                notes.append(f"liquidity down to {money(new['total_liquidity_usd'])} "
                             f"from {money(old['total_liquidity_usd'])}")
            for fl in new["flags"]:
                if fl not in old["flags"]: notes.append(f"NEW FLAG: {fl}")
            if new["grade"] != old["grade"]:
                notes.append(f"grade {old['grade']} -> {new['grade']}")
            alerts += bool(notes)
            lines.append(f"{'🚨' if notes else '✅'} {new['symbol']}: grade {new['grade']}, "
                         f"price {money(new['price_usd'])}, liq {money(new['total_liquidity_usd'])}"
                         + ((" — " + "; ".join(notes)) if notes else " — no material change"))
            state[mint] = new
        _watch_save(state)
        return "\n".join(lines + [f"{alerts} alert(s). Data by CoinGecko / GeckoTerminal + Solana RPC."])
    raise UpstreamError(f"unknown watch action: {action}")

def memo_scout(r):
    title = "newest-pool" if r["mode"] == "new" else "trending-pool"
    lines = [f"# LongTail Scout — Solana {title} brief",
             f"Generated {r['generated_at']} · SOL {money(r['sol_price_usd'])} "
             f"({r['sol_24h_change_pct']:+.2f}% 24h, {r['sol_source']})",
             f"**{r['summary']}**", "",
             "| Pool | Price | Liquidity | Vol 24h | FDV | 24h | Age | Score | Flags |",
             "|---|---|---|---|---|---|---|---|---|"]
    for p in r["pools"]:
        chg = f"{p['change_24h_pct']:+.1f}%" if p["change_24h_pct"] is not None else "n/a"
        age = f"{p['age_days']}d" if p["age_days"] is not None else "n/a"
        lines.append(f"| [{p['name']}]({p['source']}) | {money(p['price_usd'])} | {money(p['liquidity_usd'])} | "
                     f"{money(p['volume_24h_usd'])} | {money(p['fdv_usd'])} | {chg} | {age} | "
                     f"{p['risk_score']}/100 | {'; '.join(p['flags']) or 'none'} |")
    lines += ["", "Score = transparent graduated rule screen (liquidity, vol/liq, FDV/liq on shallow pools,",
              "age, volatility, flow balance, unique traders). Every figure links to its GeckoTerminal",
              "(CoinGecko onchain) pool page. Not financial advice."]
    return "\n".join(lines)

def memo_dd(r):
    s, v = r["solana_rpc"], r["verdict"]
    lines = [f"# Due-diligence memo — {r['name']} ({r['symbol']})",
             f"Mint `{r['mint']}` · generated {r['generated_at']}",
             f"## Verdict: {v['grade']} ({v['score']}/100) — {v['label']}",
             f"Why: {'; '.join(v['reasons'])}.",
             f"- Price {money(r['price_usd'])} · FDV {money(r['fdv_usd'])} · market cap {money(r['market_cap_usd'])}",
             f"- Total visible DEX liquidity {money(r['total_liquidity_usd'])}"
             + (f" (top pool {r['top_pool_share_pct']:.0f}%)" if r["top_pool_share_pct"] is not None else ""),
             f"- Solana RPC: decimals {s['decimals']}, supply {s['supply_ui']}, "
             f"mint authority {s['mint_authority'] or 'revoked'}, freeze authority {s['freeze_authority'] or 'revoked'}",
             f"- Flags: {'; '.join(r['flags']) or 'none'}", "", "Top pools by liquidity:"]
    for p in r["pools"]:
        lines.append(f"- [{p['name']}]({p['source']}) liq {money(p['liquidity_usd'])}, vol24h {money(p['volume_24h_usd'])}, "
                     f"score {p['risk_score']}/100{(' — ' + '; '.join(p['flags'])) if p['flags'] else ''}")
    lines += ["", "Sources: " + " · ".join(r["sources"]), "Data by CoinGecko / GeckoTerminal. Not financial advice."]
    return "\n".join(lines)

def memo_compare(r):
    lines = ["# LongTail Scout — side-by-side due diligence",
             f"Generated {r['generated_at']} · safest first pass: **{r['safest']}**", "",
             "| Token | Verdict | Price | FDV | Liquidity | Mint auth | Freeze auth | Flags |",
             "|---|---|---|---|---|---|---|---|"]
    for t in r["tokens"]:
        s = t["solana_rpc"]
        lines.append(f"| {t['symbol']} | {t['verdict']['grade']} ({t['verdict']['score']}/100) | "
                     f"{money(t['price_usd'])} | {money(t['fdv_usd'])} | {money(t['total_liquidity_usd'])} | "
                     f"{'LIVE' if s['mint_authority'] else 'revoked'} | "
                     f"{'LIVE' if s['freeze_authority'] else 'revoked'} | {'; '.join(t['flags']) or 'none'} |")
    lines += ["", "Verdict = deterministic grade from authorities + visible liquidity + concentration,",
              "same facts as each token's full memo (`dd <mint>`). Data by CoinGecko / GeckoTerminal",
              "+ Solana RPC. Not financial advice."]
    return "\n".join(lines)

HTML = """<!doctype html><meta charset=utf-8><title>LongTail Scout</title>
<style>body{font-family:system-ui;max-width:960px;margin:2rem auto;padding:0 1rem;background:#0b0e14;color:#e6e6e6}
h1{margin-bottom:.2rem}.sub{color:#9aa7b4}input,button{font-size:1rem;padding:.55rem .8rem;border-radius:8px;
border:1px solid #2a3342;background:#151a24;color:#e6e6e6}button{cursor:pointer;background:#123524}
button:hover{background:#1a4d33}.row{display:flex;gap:.5rem;flex-wrap:wrap;margin:.8rem 0}
pre{white-space:pre-wrap;background:#151a24;padding:1rem;border-radius:8px;line-height:1.45}
a{color:#7ee787}.err{color:#ff7b72}</style><h1>🦎 LongTail Scout</h1>
<p class=sub>Solana token due-diligence agent. Every number fetched live and sourced — nothing invented.</p>
<div class=row><button onclick="go('/api/scout')">Scan trending pools</button>
<button onclick="go('/api/scout?new=1')">Scan newest pools</button></div>
<div class=row><input id=m placeholder="Mint address or BONK/JUP/SOL/USDC" size=42>
<button onclick="go('/api/dd?mint='+encodeURIComponent(m.value))">Due diligence</button></div>
<div class=row><input id=c placeholder="Compare: BONK JUP SOL" size=42>
<button onclick="go('/api/compare?tokens='+encodeURIComponent(c.value))">Compare tokens</button></div>
<pre id=out>Pick an action — the agent fetches live CoinGecko/GeckoTerminal pool data
and reads mint/freeze authority from Solana mainnet RPC.</pre>
<p><small>Data by <a href="https://www.coingecko.com">CoinGecko</a> API + GeckoTerminal onchain + Solana RPC.
Read-only, no wallet. Not financial advice.</small></p>
<script>const out=document.getElementById('out'),m=document.getElementById('m'),c=document.getElementById('c');
async function go(u){out.className='';out.textContent='Fetching live data…';
try{const r=await fetch(u);const t=await r.text();if(!r.ok)throw new Error(t);out.textContent=t}
catch(e){out.className='err';out.textContent='Upstream error (nothing guessed): '+e.message}}</script>"""

class H(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        try:
            if u.path == "/": body, ct = HTML, "text/html"
            elif u.path == "/api/scout": body, ct = memo_scout(scout(new=q.get("new", ["0"])[0] == "1")), "text/plain"
            elif u.path == "/api/dd": body, ct = memo_dd(dd(q["mint"][0])), "text/plain"
            elif u.path == "/api/compare":
                toks = [t for t in q["tokens"][0].replace(",", " ").split() if t][:5]
                if len(toks) < 2: raise UpstreamError("compare needs at least 2 tokens")
                body, ct = memo_compare(compare(toks)), "text/plain"
            else: self.send_response(404); self.end_headers(); return
            b = body.encode(); self.send_response(200)
            self.send_header("Content-Type", ct + "; charset=utf-8")
            self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
        except Exception as e:
            self.send_response(502); self.end_headers()
            self.wfile.write(f"upstream error: {e}".encode())
    def log_message(self, *a): pass

def main(argv):
    args = [a for a in argv[1:] if a != "--json"]
    as_json = "--json" in argv
    cmd = args[0] if args else "scout"
    try:
        if cmd == "scout":
            r = scout(new="--new" in args)
            print(json.dumps(r, indent=2) if as_json else memo_scout(r))
        elif cmd == "dd":
            if len(args) < 2: print("usage: python3 app.py dd <mint-address|BONK|JUP|SOL|USDC>"); return 2
            r = dd(args[1]); print(json.dumps(r, indent=2) if as_json else memo_dd(r))
        elif cmd == "compare":
            if len(args) < 3: print("usage: python3 app.py compare BONK JUP [SOL ...]"); return 2
            r = compare(args[1:6]); print(json.dumps(r, indent=2) if as_json else memo_compare(r))
        elif cmd == "watch":
            action = args[1] if len(args) > 1 else "list"
            if action in ("add", "remove") and len(args) < 3:
                print(f"usage: python3 app.py watch {action} <mint-address|BONK>"); return 2
            print(watch(action, args[2] if len(args) > 2 else None))
        elif cmd == "serve":
            port = int(args[1]) if len(args) > 1 else 8765
            print(f"LongTail Scout on http://localhost:{port}")
            HTTPServer(("0.0.0.0", port), H).serve_forever()
        else:
            print(__doc__); return 2
    except UpstreamError as e:
        print(f"error: {e}\n(nothing guessed — check connection / rate limit and retry)", file=sys.stderr)
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main(sys.argv))
