#!/usr/bin/env python3
"""Offline unit tests for LongTail Scout scoring/verdict (no network)."""
import os, sys
os.environ["LTS_CACHE_TTL"] = "0"
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app

def pool(liq, vol, fdv, age_days=30, chg24=1.0, buys=100, sells=90, buyers=50, sellers=45):
    from datetime import datetime, timezone, timedelta
    created = (datetime.now(timezone.utc) - timedelta(days=age_days)).isoformat()
    return {"attributes": {"name": "T / SOL", "address": "Pool111", "base_token_price_usd": "1.0",
            "reserve_in_usd": str(liq), "volume_usd": {"h24": str(vol)}, "fdv_usd": str(fdv),
            "price_change_percentage": {"h24": str(chg24), "h1": "0.5"},
            "transactions": {"h24": {"buys": buys, "sells": sells, "buyers": buyers, "sellers": sellers}},
            "pool_created_at": created}}

def check(name, cond):
    print(("PASS " if cond else "FAIL ") + name)
    assert cond, name

deep = app.pool_view(pool(2_000_000, 500_000, 500_000_000))   # large token, deep pool
check("deep pool of large token not FDV-penalised", deep["risk_score"] == 100 and not deep["flags"])

thin = app.pool_view(pool(5_000, 200_000, 5_000_000, age_days=0))
check("thin new churn pool heavily flagged", thin["risk_score"] <= 30 and len(thin["flags"]) >= 3)

check("money formats", app.money(1_500_000) == "$1.50M" and app.money(None) == "n/a")
check("presets resolve", app.resolve("bonk") == app.PRESETS["BONK"])

clean = app.verdict(2_000_000, [], None, None, 40)
check("clean verdict A", clean["grade"] == "A" and clean["score"] == 100)
rug = app.verdict(5_000, ["x"], "Auth111", "Auth222", 95)
check("live authorities + thin liq = F", rug["grade"] == "F")
mid = app.verdict(50_000, [], None, None, 50)
check("mid liquidity verdict B", mid["grade"] == "B")

print("all tests passed")
