#!/usr/bin/env python3
"""
SignalLedger Deep Quantitative Data Pipeline
Generates modular JSON datasets in ./data/:
  - data/flagship.json : Term structure, CLOB price history, TLT/SPY options IV & PDF,
                         Vasicek 2,000-path Monte Carlo, CLOB orderbook depth & slippage,
                         event-window analysis, and 5D Macro Regime Scorecard.
  - data/macro.json    : CPI, TIPS, precious metals + 60-day rolling OLS Beta/R^2 & Z-Score.
"""

import json
import math
import os
import re
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pathlib import Path

import numpy as np
import requests

from fred_data import download_fred, fred_rows
from publish_data import write_dataset

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)

AS_OF = datetime.now(ZoneInfo("America/New_York")).date().isoformat()

HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) SignalLedger/2.0"}


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def safe_float(val, default=None):
    try:
        if val is None or (isinstance(val, float) and math.isnan(val)):
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def percentile_rank(series: list[float], val: float | None) -> float | None:
    if not series or val is None:
        return None
    arr = np.asarray(series, dtype=float)
    return round(float(np.mean(arr <= val) * 100.0), 1)


def fetch_fred_group(series, limit=365):
    start = (date.fromisoformat(AS_OF) - timedelta(days=1461)).isoformat()
    grouped = {key: {} for key in series}
    for row in fred_rows(download_fred(series.values(), start, AS_OF)):
        day = row.get("observation_date") or row.get("DATE")
        if not day or not start <= day <= AS_OF:
            continue
        for key, series_id in series.items():
            value = safe_float(row.get(series_id))
            if value is not None and math.isfinite(value):
                grouped[key][day] = value
    return {
        key: [{"date": day, "value": value} for day, value in sorted(values.items())[-limit:]]
        for key, values in grouped.items()
    }


def fetch_yahoo_history(symbol: str, range_str: str = "1y", interval: str = "1d") -> list[dict]:
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{urllib.parse.quote(symbol)}?range={range_str}&interval={interval}"
    )
    resp = requests.get(url, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    res = resp.json()["chart"]["result"][0]
    ts_list = res.get("timestamp", [])
    closes = res["indicators"]["quote"][0].get("close", [])
    out = []
    for ts, c in zip(ts_list, closes):
        if c is None:
            continue
        dt = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")
        out.append({"date": dt, "value": round(float(c), 4)})
    return [row for row in out if row["date"] <= AS_OF]


def get_yahoo_session():
    sess = requests.Session()
    sess.headers.update({"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"})
    sess.get("https://fc.yahoo.com", timeout=10)
    crumb = sess.get("https://query1.finance.yahoo.com/v1/test/getcrumb", timeout=10).text.strip()
    return sess, crumb


def fetch_options_analytics(sess, crumb: str, symbol: str, r_free: float = 0.04) -> dict:
    """Fetch Yahoo options chain, extract the IV smile, moneyness-wing skew proxy, and Breeden-Litzenberger PDF."""
    url = f"https://query2.finance.yahoo.com/v7/finance/options/{symbol}?crumb={urllib.parse.quote(crumb)}"
    resp = sess.get(url, timeout=15)
    resp.raise_for_status()
    res = resp.json()["optionChain"]["result"][0]
    spot = safe_float(res["quote"].get("regularMarketPrice"))
    exps = res.get("expirationDates", [])
    now_ts = datetime.now(timezone.utc).timestamp()

    # Pick expiration closest to 35-75 days out for smooth PDF
    target_exp = exps[0] if exps else None
    for exp_ts in exps:
        days = (exp_ts - now_ts) / 86400.0
        if 28 <= days <= 75:
            target_exp = exp_ts
            break

    if target_exp and target_exp != exps[0]:
        resp2 = sess.get(f"{url}&date={target_exp}", timeout=15)
        if resp2.status_code == 200:
            res = resp2.json()["optionChain"]["result"][0]

    opt_block = res["options"][0]
    exp_date = datetime.fromtimestamp(opt_block["expirationDate"], tz=timezone.utc).strftime("%Y-%m-%d")
    dte = max(1.0, (opt_block["expirationDate"] - now_ts) / 86400.0)
    T = dte / 365.0

    calls = opt_block.get("calls", [])
    puts = opt_block.get("puts", [])

    # Build IV smile around +/- 18% of spot
    smile = []
    call_map = {}
    for c in calls:
        k = safe_float(c.get("strike"))
        iv = safe_float(c.get("impliedVolatility"))
        bid = safe_float(c.get("bid"), 0.0)
        ask = safe_float(c.get("ask"), 0.0)
        mid = (bid + ask) / 2.0 if 0 < bid <= ask else 0.0
        if k and spot and 0.82 * spot <= k <= 1.18 * spot and mid > 0:
            call_map[k] = {"strike": k, "mid": mid, "iv": iv}

    put_map = {}
    for p in puts:
        k = safe_float(p.get("strike"))
        iv = safe_float(p.get("impliedVolatility"))
        if k and spot and 0.82 * spot <= k <= 1.18 * spot and iv and iv > 0.01:
            put_map[k] = iv

    all_strikes = sorted(set(call_map.keys()) | set(put_map.keys()))
    for k in all_strikes:
        c_iv = call_map[k]["iv"] if k in call_map and call_map[k]["iv"] and call_map[k]["iv"] > 0.01 else None
        p_iv = put_map.get(k)
        # Use OTM option IV (puts below spot, calls above spot)
        otm_iv = p_iv if (k < spot and p_iv) else (c_iv if c_iv else p_iv)
        if otm_iv and 0.02 < otm_iv < 1.5:
            smile.append({
                "strike": k,
                "moneyness": round(k / spot, 4),
                "ivPct": round(otm_iv * 100.0, 2),
            })

    # Wing skew proxy: mean IV at 90–95% minus mean IV at 105–110% moneyness.
    put_wing = [x["ivPct"] for x in smile if 0.90 <= x["moneyness"] <= 0.95]
    call_wing = [x["ivPct"] for x in smile if 1.05 <= x["moneyness"] <= 1.10]
    atm_pts = [x["ivPct"] for x in smile if 0.985 <= x["moneyness"] <= 1.015]
    atm_iv = round(float(np.mean(atm_pts)), 2) if atm_pts else None
    skew_25d = round(float(np.mean(put_wing) - np.mean(call_wing)), 2) if (put_wing and call_wing) else None

    # Breeden-Litzenberger PDF from smoothed call prices across uniform-ish strikes
    c_strikes = sorted(call_map.keys())
    pdf_points = []
    if len(c_strikes) >= 7:
        ks = np.array(c_strikes, dtype=float)
        mids = np.array([call_map[k]["mid"] for k in c_strikes], dtype=float)
        # Smooth call prices slightly with 3-point weighted average to suppress bid-ask noise
        smooth_mids = mids.copy()
        for i in range(1, len(mids) - 1):
            smooth_mids[i] = 0.25 * mids[i - 1] + 0.5 * mids[i] + 0.25 * mids[i + 1]

        raw_pdf = []
        for i in range(1, len(ks) - 1):
            dk1 = ks[i] - ks[i - 1]
            dk2 = ks[i + 1] - ks[i]
            if dk1 <= 0 or dk2 <= 0:
                continue
            # Finite difference second derivative on non-uniform grid
            d2c = 2.0 * (
                (smooth_mids[i + 1] - smooth_mids[i]) / dk2 - (smooth_mids[i] - smooth_mids[i - 1]) / dk1
            ) / (dk1 + dk2)
            dens = max(0.0, math.exp(r_free * T) * d2c)
            raw_pdf.append((ks[i], dens))

        if raw_pdf:
            # Account for unequal strike spacing, then normalize the displayed strike-window mass.
            widths = np.diff(ks, n=1)
            weights = [density * (widths[i] + widths[i + 1]) / 2 for i, (_, density) in enumerate(raw_pdf)]
            denom = sum(weights)
            if denom > 0:
                for (k, _), weight in zip(raw_pdf, weights):
                    pdf_points.append({
                        "strike": float(k),
                        "retPct": round((k / spot - 1.0) * 100.0, 2),
                        "densityPct": round((weight / denom) * 100.0, 2),
                    })

    return {
        "asOf": AS_OF,
        "symbol": symbol,
        "spot": round(spot, 2) if spot else None,
        "expiration": exp_date,
        "dte": round(dte, 1),
        "atmIvPct": atm_iv,
        "skew25dPct": skew_25d,
        "smile": smile,
        "impliedPdf": pdf_points,
    }


def fetch_clob_history(token_id: str) -> dict[str, float]:
    out = {}
    params = {"token_id": token_id, "interval": "max"}
    try:
        while True:
            resp = requests.get("https://data-api.polymarket.com/v2/prices-history",
                                params=params, headers=HEADERS, timeout=20)
            resp.raise_for_status()
            page = resp.json()
            for point in page["data"]:
                day = datetime.fromtimestamp(point["timestamp"], tz=timezone.utc).date().isoformat()
                price = safe_float(point["price"])
                if day <= AS_OF and price is not None and 0 <= price <= 1:
                    out[day] = round(price, 4)
            cursor = page.get("pagination", {}).get("next_cursor")
            if not cursor or cursor == params.get("cursor"):
                break
            params["cursor"] = cursor
    except (requests.RequestException, KeyError, ValueError) as exc:
        print(f"[warn] Polymarket V2 history unavailable: {exc}")
    return out


def fetch_clob_orderbook_metrics(token_id: str, label: str) -> dict | None:
    url = f"https://clob.polymarket.com/book?token_id={token_id}"
    resp = requests.get(url, headers=HEADERS, timeout=12)
    resp.raise_for_status()
    book = resp.json()
    bids = sorted(
        [(float(b["price"]), float(b["size"])) for b in book.get("bids", []) if float(b["size"]) > 0],
        key=lambda x: x[0],
        reverse=True,
    )
    asks = sorted(
        [(float(a["price"]), float(a["size"])) for a in book.get("asks", []) if float(a["size"]) > 0],
        key=lambda x: x[0],
    )
    if not bids or not asks:
        return None
    best_bid, best_ask = bids[0][0], asks[0][0]
    mid = (best_bid + best_ask) / 2.0
    spread_bps = round((best_ask - best_bid) * 10000.0, 1)

    def calc_slippage_bps(levels: list[tuple[float, float]], target_usd: float, side: str) -> float | None:
        rem = target_usd
        cost = 0.0
        shares = 0.0
        for px, sz in levels:
            lvl_usd = px * sz
            take_usd = min(rem, lvl_usd)
            take_sh = take_usd / px if px > 0 else 0.0
            cost += take_usd
            shares += take_sh
            rem -= take_usd
            if rem <= 1e-6:
                break
        if shares <= 0 or rem > 1e-6:
            return None  # Insufficient book depth
        vwap = cost / shares
        slip = (vwap - mid) if side == "buy" else (mid - vwap)
        return round(max(0.0, slip * 10000.0), 1)

    def depth_within_bps(levels: list[tuple[float, float]], bps: float, side: str) -> float:
        limit = mid + bps / 10000.0 if side == "buy" else mid - bps / 10000.0
        tot = 0.0
        for px, sz in levels:
            if (side == "buy" and px <= limit) or (side == "sell" and px >= limit):
                tot += px * sz
        return round(tot, 2)

    return {
        "label": label,
        "bestBid": round(best_bid, 4),
        "bestAsk": round(best_ask, 4),
        "mid": round(mid, 4),
        "spreadBps": spread_bps,
        "bidDepth100bps": depth_within_bps(bids, 100, "sell"),
        "askDepth100bps": depth_within_bps(asks, 100, "buy"),
        "slippage5kBuyBps": calc_slippage_bps(asks, 5000, "buy"),
        "slippage25kBuyBps": calc_slippage_bps(asks, 25000, "buy"),
        "slippage100kBuyBps": calc_slippage_bps(asks, 100000, "buy"),
        "topBids": [{"price": round(p, 4), "usd": round(p * s, 1)} for p, s in bids[:8]],
        "topAsks": [{"price": round(p, 4), "usd": round(p * s, 1)} for p, s in asks[:8]],
    }


def fit_vasicek_and_mc(yields: list[float], targets: list[dict], n_paths: int = 2000, horizon_days: int = 252) -> dict:
    """Calibrate Vasicek AR(1) on daily 10Y Treasury yields and simulate 12M forward paths."""
    y = np.asarray(yields[-252:], dtype=float)
    dt = 1.0 / 252.0
    y_t = y[:-1]
    y_next = y[1:]

    # OLS: y_{t+1} = a + b * y_t + eps
    b, _ = np.polyfit(y_t, y_next, 1)
    b = float(np.clip(b, 0.85, 0.998))
    kappa = -math.log(b) / dt
    a = float(np.mean(y_next - b * y_t))
    theta = float(np.clip(a / (1.0 - b), 2.5, 6.5))
    resid = y_next - (theta * (1.0 - b) + b * y_t)
    sigma_eps = float(np.std(resid, ddof=1))
    sigma = sigma_eps * math.sqrt(2.0 * kappa / (1.0 - b * b))

    rng = np.random.default_rng(seed=534)
    paths = np.zeros((n_paths, horizon_days + 1), dtype=float)
    paths[:, 0] = y[-1]
    exp_k = math.exp(-kappa * dt)
    sd_step = sigma * math.sqrt((1.0 - exp_k * exp_k) / (2.0 * kappa))

    for t in range(1, horizon_days + 1):
        z = rng.standard_normal(n_paths)
        paths[:, t] = paths[:, t - 1] * exp_k + theta * (1.0 - exp_k) + sd_step * z

    # Empirical first-passage probabilities on the daily simulated yield grid.
    for target in targets:
        strike = target["strikePct"]
        if strike is None:
            continue
        crossings = paths >= strike if target["direction"] == "High" else paths <= strike
        passed = np.logical_or.accumulate(crossings, axis=1)
        target["historicalHitProbabilityByDay"] = np.round(passed.mean(axis=0), 4).tolist()

    # Monthly checkpoints M0..M12
    step_indices = [int(round(m * horizon_days / 12.0)) for m in range(13)]
    fan_chart = []
    for m, idx in enumerate(step_indices):
        col = paths[:, idx]
        fan_chart.append({
            "month": f"M{m}",
            "p10": round(float(np.percentile(col, 10)), 3),
            "p25": round(float(np.percentile(col, 25)), 3),
            "p50": round(float(np.percentile(col, 50)), 3),
            "p75": round(float(np.percentile(col, 75)), 3),
            "p90": round(float(np.percentile(col, 90)), 3),
        })

    terminal = paths[:, -1]
    var95_high = round(float(np.percentile(terminal, 95)), 3)
    cvar95_high = round(float(np.mean(terminal[terminal >= np.percentile(terminal, 95)])), 3)
    var95_low = round(float(np.percentile(terminal, 5)), 3)

    # Terminal yield histogram (bins from 3.0% to 6.5% by 0.25%)
    first_bin = math.floor(float(np.min(terminal)) * 4) / 4
    last_bin = math.floor(float(np.max(terminal)) * 4) / 4 + 0.25
    bins = np.arange(first_bin, last_bin + 0.125, 0.25)
    hist, edges = np.histogram(terminal, bins=bins)
    terminal_pdf = [
        {"bin": f"{edges[i]:.2f}%–{edges[i+1]:.2f}%", "mid": round((edges[i] + edges[i + 1]) / 2.0, 3), "probPct": round(float(hist[i] / n_paths * 100.0), 2)}
        for i in range(len(hist))
    ]

    return {
        "params": {
            "spot": round(float(y[-1]), 3),
            "kappa": round(kappa, 3),
            "theta": round(theta, 3),
            "sigma": round(sigma, 3),
            "halfLifeDays": round(math.log(2) / kappa * 252.0, 1),
        },
        "riskMetrics": {
            "p05Yield": var95_low,
            "p95Yield": var95_high,
            "cvar95High": cvar95_high,
            "probAbove500": round(float(np.mean(terminal >= 5.0) * 100.0), 1),
            "probBelow425": round(float(np.mean(terminal <= 4.25) * 100.0), 1),
        },
        "fanChart": fan_chart,
        "terminalPdf": terminal_pdf,
    }


def align_series(series_list: list[list[dict]]) -> tuple[list[str], list[list[float]]]:
    maps = [{pt["date"]: pt["value"] for pt in s} for s in series_list]
    common = sorted(set.intersection(*(set(m.keys()) for m in maps))) if maps else []
    return common, [[m[d] for d in common] for m in maps]


def main():
    # --- 1. Fetch FRED series ---
    fred_ids = {
        "sofr": "SOFR",
        "effr": "EFFR",
        "iorb": "IORB",
        "onrrp": "RRPONTSYD",
        "dgs3mo": "DGS3MO",
        "dgs2": "DGS2",
        "dgs5": "DGS5",
        "dgs10": "DGS10",
        "dgs30": "DGS30",
        "t10yie": "T10YIE",
        "tips10": "DFII10",
        "hy_oas": "BAMLH0A0HYM2",
        "vix": "VIXCLS",
        "cpi": "CPIAUCSL",
    }
    groups = [
        ("sofr", "iorb", "effr", "onrrp"),
        ("dgs3mo", "dgs2", "dgs5", "dgs10", "dgs30"),
        ("t10yie", "tips10", "hy_oas", "vix", "cpi"),
    ]
    fred = {key: [] for key in fred_ids}
    with ThreadPoolExecutor(max_workers=len(groups)) as executor:
        requests_by_group = {
            keys: executor.submit(fetch_fred_group, {key: fred_ids[key] for key in keys})
            for keys in groups
        }
        for keys, future in requests_by_group.items():
            try:
                result = future.result()
                fred.update(result)
                print("[data] FRED:", ", ".join(f"{key}={len(values)}" for key, values in result.items()))
            except Exception as exc:
                print(f"[warn] FRED batch {', '.join(keys)}: {exc}")
    if not all(fred[key] for key in groups[1]):
        raise RuntimeError("A required Treasury series is unavailable; retaining the previous study data.")

    # --- 2. Fetch Yahoo histories ---
    yf_syms = {
        "zq": "ZQ=F",
        "tnx": "^TNX",
        "irx": "^IRX",
        "spy": "SPY",
        "qqq": "QQQ",
        "tlt": "TLT",
        "gld": "GLD",
        "gdx": "GDX",
        "slv": "SLV",
        "vix": "^VIX",
    }
    yf = {}
    for k, sym in yf_syms.items():
        try:
            yf[k] = fetch_yahoo_history(sym, range_str="2y" if k in ("spy", "gld", "gdx", "slv") else "1y", interval="1d")
        except Exception as exc:
            print(f"[warn] Yahoo {sym}: {exc}")
            yf[k] = []

    # --- 3. Fetch Options Chains (TLT & SPY) ---
    flagship_path = Path(DATA_DIR, "flagship.json")
    previous_flagship = json.loads(flagship_path.read_text()) if flagship_path.exists() else {}
    options_data = {}
    try:
        sess, crumb = get_yahoo_session()
        for sym in ["TLT", "SPY"]:
            try:
                options_data[sym.lower()] = fetch_options_analytics(sess, crumb, sym)
            except Exception as exc:
                print(f"[warn] Options {sym}: {exc}")
    except Exception as exc:
        print(f"[warn] Yahoo crumb session: {exc}")

    for key, option in previous_flagship.get("options", {}).items():
        if key not in options_data and option:
            old_date = option.get("asOf") or previous_flagship.get("meta", {}).get("latestMarketDate")
            options_data[key] = {**option, "asOf": old_date, "carriedForward": True}

    # --- 4. Fetch Polymarket Gamma + CLOB History + CLOB Orderbooks ---
    events_by_slug = {}
    for tag in ["fed-rates", "economy", "fed"]:
        try:
            evs = requests.get(
                f"https://gamma-api.polymarket.com/events?active=true&closed=false&limit=40&tag_slug={tag}",
                headers=HEADERS,
                timeout=15,
            ).json()
            for ev in evs:
                if ev.get("slug"):
                    events_by_slug[ev["slug"]] = ev
        except Exception as exc:
            print(f"[warn] Polymarket {tag}: {exc}")

    # Direct search catches low-volume recession and Treasury contracts omitted from tag pages.
    for query in ("US recession", "10-year treasury yield", "Fed rate cuts"):
        try:
            resp = requests.get("https://gamma-api.polymarket.com/public-search",
                                params={"q": query, "limit_per_type": 20}, headers=HEADERS, timeout=12)
            resp.raise_for_status()
            for ev in resp.json().get("events") or []:
                if ev.get("slug") and not ev.get("closed") and ev.get("active", True):
                    events_by_slug[ev["slug"]] = ev
        except (requests.RequestException, ValueError) as exc:
            print(f"[warn] Polymarket search {query}: {exc}")

    all_events = list(events_by_slug.values())

    def find_ev(keywords, nearest_twelve_months=False):
        candidates = []
        today = datetime.fromisoformat(AS_OF).date()
        for ev in all_events:
            title = re.sub(r"u\.s\.", "us", (ev.get("title") or "").lower())
            end = (ev.get("endDate") or "")[:10]
            if not all(term in title for term in keywords) or end < AS_OF or ev.get("closed"):
                continue
            horizon = abs((datetime.fromisoformat(end).date() - today).days - 365)
            volume = safe_float(ev.get("volume"), 0)
            candidates.append((horizon if nearest_twelve_months else 0, -volume, ev))
        return min(candidates, key=lambda item: item[:2])[2] if candidates else None

    def parse_price(m):
        raw = m.get("outcomePrices")
        if isinstance(raw, str):
            raw = json.loads(raw)
        return safe_float(raw[0]) if isinstance(raw, list) and raw else None

    def get_yes_token(m):
        raw = m.get("clobTokenIds")
        if isinstance(raw, str):
            raw = json.loads(raw)
        return raw[0] if isinstance(raw, list) and raw else None

    # 4a. Fed rate cuts buckets + CLOB history for 0 bps (hold)
    fed_cuts_ev = find_ev(["how many fed rate cuts"])
    fed_cuts_buckets = []
    expected_cuts_bps = None
    hold_token_id = None
    if fed_cuts_ev:
        wbps, tp = 0.0, 0.0
        for m in fed_cuts_ev.get("markets", []):
            lbl = m.get("groupItemTitle") or m.get("question") or ""
            p = parse_price(m)
            if p is None:
                continue
            if re.search(r"\b0\s*bps\b", lbl, re.IGNORECASE) and not hold_token_id:
                hold_token_id = get_yes_token(m)
            bps_m = re.search(r"(\d+)\s*bps", lbl, re.IGNORECASE)
            bps_v = int(bps_m.group(1)) if bps_m else None
            if bps_v is not None:
                wbps += p * bps_v
                tp += p
            fed_cuts_buckets.append({
                "label": lbl,
                "prob": round(p, 4),
                "bps": bps_v,
                "spreadBps": round((safe_float(m.get("spread"), 0.0) or 0.0) * 10000, 1),
                "volume24h": round(safe_float(m.get("volume24hr"), 0.0), 2),
                "tokenId": get_yes_token(m),
            })
        if tp > 0.5:
            expected_cuts_bps = round(wbps / tp, 2)

    # 4b. Recession market + CLOB history
    rec_ev = find_ev(["us recession"], nearest_twelve_months=True)
    rec_market = None
    rec_token_id = None
    if rec_ev and rec_ev.get("markets"):
        m = rec_ev["markets"][0]
        rec_token_id = get_yes_token(m)
        rec_market = {
            "title": rec_ev.get("title"),
            "prob": parse_price(m),
            "endDate": (m.get("endDate") or rec_ev.get("endDate") or "")[:10],
            "slug": rec_ev.get("slug"),
            "asOf": AS_OF,
            "bestBid": safe_float(m.get("bestBid")),
            "bestAsk": safe_float(m.get("bestAsk")),
            "spreadBps": round((safe_float(m.get("spread"), 0.0) or 0.0) * 10000, 1),
            "volumeTotal": round(safe_float(rec_ev.get("volume"), 0.0), 0),
            "volume24h": round(safe_float(m.get("volume24hr"), 0.0), 2),
        }

    # 4c. CLOB histories aligned with DGS2 & Probit
    rec_hist_map = fetch_clob_history(rec_token_id) if rec_token_id else {}
    previous_market = previous_flagship.get("polymarket", {}).get("recessionMarket") or {}
    if rec_market and previous_market.get("slug") == rec_market["slug"]:
        prior_prices = {
            row["date"]: row["polyRecessionPct"] / 100
            for row in previous_flagship.get("crossHistory", []) if row["polyRecessionPct"] is not None
        }
        rec_hist_map = {**prior_prices, **rec_hist_map}
    hold_hist_map = fetch_clob_history(hold_token_id) if hold_token_id else {}

    # 4d. 10Y Treasury targets
    tnx_high_ev = find_ev(["10-year treasury yield go"])
    tnx_low_ev = find_ev(["10-year treasury yield get"])
    treasury_targets = []
    for direction, ev in [("High", tnx_high_ev), ("Low", tnx_low_ev)]:
        if not ev:
            continue
        for m in ev.get("markets", []):
            lbl = m.get("groupItemTitle") or m.get("question") or ""
            p = parse_price(m)
            if p is None:
                continue
            nm = re.search(r"(\d+(?:\.\d+)?)\s*%", lbl)
            treasury_targets.append({
                "direction": direction,
                "endDate": (m.get("endDate") or ev.get("endDate") or "")[:10],
                "question": m.get("question") or ev.get("title"),
                "bestBid": safe_float(m.get("bestBid")),
                "bestAsk": safe_float(m.get("bestAsk")),
                "label": lbl,
                "strikePct": float(nm.group(1)) if nm else None,
                "prob": round(p, 4),
                "spreadBps": round((safe_float(m.get("spread"), 0.0) or 0.0) * 10000, 1),
                "volume24h": round(safe_float(m.get("volume24hr"), 0.0), 2),
                "tokenId": get_yes_token(m),
            })

    # 4e. Microstructure Top 20 + Deep Orderbook (/book) for top 4 liquid macro contracts
    micro_top = []
    for ev in all_events:
        ev_t = ev.get("title") or ""
        for m in ev.get("markets", []):
            p = parse_price(m)
            sp = safe_float(m.get("spread"))
            v24 = safe_float(m.get("volume24hr"), 0.0)
            if p is not None and sp is not None and v24 > 50:
                sub = m.get("groupItemTitle") or ""
                name = f"{ev_t} ({sub})" if sub and sub.lower() not in ev_t.lower() else ev_t
                micro_top.append({
                    "name": name[:72],
                    "prob": round(p, 4),
                    "spreadBps": round(sp * 10000, 1),
                    "volume24h": round(v24, 2),
                    "liquidity": round(safe_float(m.get("liquidity"), 0.0), 2),
                    "tokenId": get_yes_token(m),
                })
    micro_top.sort(key=lambda x: x["volume24h"], reverse=True)

    orderbook_depths = []
    for item in micro_top[:5]:
        if item.get("tokenId"):
            try:
                ob = fetch_clob_orderbook_metrics(item["tokenId"], item["name"])
                if ob:
                    orderbook_depths.append(ob)
            except Exception as exc:
                print(f"[warn] CLOB book {item['name']}: {exc}")

    # --- 5. Quantitative Snapshot & Models ---
    def latest(s):
        return s[-1]["value"] if s else None

    sofr_now = latest(fred["sofr"])
    effr_now = latest(fred["effr"])
    iorb_now = latest(fred["iorb"])
    onrrp_now = latest(fred["onrrp"])
    dgs3mo_now = latest(fred["dgs3mo"]) or latest(yf["irx"])
    dgs2_now = latest(fred["dgs2"])
    dgs5_now = latest(fred["dgs5"])
    dgs10_now = latest(fred["dgs10"]) or latest(yf["tnx"])
    dgs30_now = latest(fred["dgs30"])
    t10yie_now = latest(fred["t10yie"])
    tips10_now = latest(fred["tips10"])
    hy_oas_now = latest(fred["hy_oas"])
    vix_now = latest(yf["vix"]) or latest(fred["vix"])
    zq_now = latest(yf["zq"])
    zq_implied_rate = round(100.0 - zq_now, 4) if zq_now is not None else None
    ff_move_bps = round((zq_implied_rate - effr_now) * 100, 1) if (zq_implied_rate and effr_now) else None

    spread_2s10s = round((dgs10_now - dgs2_now) * 100, 1) if (dgs10_now and dgs2_now) else None
    spread_10y3m = round(dgs10_now - dgs3mo_now, 4) if (dgs10_now is not None and dgs3mo_now is not None) else None
    probit_rec = round(norm_cdf(-0.6045 - 0.7374 * spread_10y3m), 4) if spread_10y3m is not None else None

    # Treasury spot curve snapshots (Today, 1M ago, 3M ago)
    yc_dates, yc_vals = align_series([fred["dgs3mo"], fred["dgs2"], fred["dgs5"], fred["dgs10"], fred["dgs30"]])
    spot_curve_snapshots = {}
    if yc_dates:
        for label, offset in [("today", -1), ("1mAgo", -22), ("3mAgo", -65)]:
            idx = offset if abs(offset) <= len(yc_dates) else 0
            spot_curve_snapshots[label] = {
                "date": yc_dates[idx],
                "rates": [yc_vals[i][idx] for i in range(5)],
            }

    # Vasicek Monte Carlo on 10Y Treasury Yield
    dgs10_vals = [pt["value"] for pt in fred["dgs10"]] or [pt["value"] for pt in yf["tnx"]]
    vasicek_mc = fit_vasicek_and_mc(dgs10_vals, treasury_targets) if len(dgs10_vals) > 60 else {}

    # Cross-market historical basis & rolling correlation (last 90 aligned days)
    hist_dates, hist_vals = align_series([fred["dgs2"], fred["dgs10"], fred["dgs3mo"]])
    cross_history = []
    basis_series = []
    for d, y2, y10, y3m in zip(hist_dates[-120:], hist_vals[0][-120:], hist_vals[1][-120:], hist_vals[2][-120:]):
        pr = round(norm_cdf(-0.6045 - 0.7374 * (y10 - y3m)) * 100.0, 2)
        p_rec = rec_hist_map.get(d)
        p_hold = hold_hist_map.get(d)
        p_rec_pct = round(p_rec * 100.0, 2) if p_rec is not None else None
        basis = round(pr - p_rec_pct, 2) if p_rec_pct is not None else None
        if basis is not None:
            basis_series.append(basis)
        cross_history.append({
            "date": d,
            "dgs2": y2,
            "dgs10": y10,
            "spread2s10sBps": round((y10 - y2) * 100.0, 1),
            "probitPct": pr,
            "polyRecessionPct": p_rec_pct,
            "polyHoldPct": round(p_hold * 100.0, 2) if p_hold is not None else None,
            "basisPct": basis,
        })

    # Basis Z-score & 30d rolling correlation between DGS2 and Poly Hold Prob
    basis_z = None
    prior_basis = basis_series[-91:-1]
    if len(prior_basis) >= 20 and np.std(prior_basis, ddof=1) > 0:
        basis_z = round(float((basis_series[-1] - np.mean(prior_basis)) / np.std(prior_basis, ddof=1)), 2)

    # Event Study: Top 6 largest |ΔDGS2| days in last 120d (proxy for FOMC/CPI/NFP macro shocks)
    event_study = []
    if len(cross_history) > 10:
        moves = []
        for i in range(2, len(cross_history) - 2):
            dy2 = (cross_history[i]["dgs2"] - cross_history[i - 1]["dgs2"]) * 100.0
            moves.append((abs(dy2), i, dy2))
        moves.sort(reverse=True)
        chosen_idx = []
        for _, idx, dy2 in moves:
            if all(abs(idx - c) >= 5 for c in chosen_idx):
                chosen_idx.append(idx)
            if len(chosen_idx) >= 6:
                break
        chosen_idx.sort()
        for idx in chosen_idx:
            row = cross_history[idx]
            pre_rec = cross_history[idx - 1]["polyRecessionPct"]
            post_rec = cross_history[idx + 1]["polyRecessionPct"]
            d_poly_rec = round(post_rec - pre_rec, 2) if (pre_rec is not None and post_rec is not None) else None
            dy2_bps = round((row["dgs2"] - cross_history[idx - 1]["dgs2"]) * 100.0, 1)
            event_study.append({
                "date": row["date"],
                "dgs2MoveBps": dy2_bps,
                "polyRecMovePct": d_poly_rec,
                "spread2s10sBps": row["spread2s10sBps"],
            })

    # 5D Macro Regime Scorecard (0-100)
    hy_hist = [pt["value"] for pt in fred["hy_oas"]]
    tips_hist = [pt["value"] for pt in fred["tips10"]]
    sofr_iorb_hist = []
    ov_dates, ov_vals = align_series([fred["sofr"], fred["effr"], fred["iorb"]])
    for s_v, e_v, i_v in zip(ov_vals[0], ov_vals[1], ov_vals[2]):
        sofr_iorb_hist.append(round((s_v - i_v) * 100.0, 1))

    # Each score is a descriptive, bounded transformation of its own input.
    def score(value):
        return round(max(0.0, min(100.0, value)), 1) if value is not None else None

    score_policy_align = score(100 - abs(ff_move_bps) * 2 if ff_move_bps is not None else None)
    score_macro_growth = score(100 - probit_rec * 180 if probit_rec is not None else None)
    cur_sofr_iorb = sofr_iorb_hist[-1] if sofr_iorb_hist else None
    score_liquidity = score(75 - cur_sofr_iorb * 4 if cur_sofr_iorb is not None else None)
    cur_hy_pct = percentile_rank(hy_hist, hy_oas_now)
    score_credit = score(100 - cur_hy_pct if cur_hy_pct is not None else None)
    cpi_vals = fred["cpi"]
    cpi_yoy_now = round((cpi_vals[-1]["value"] / cpi_vals[-13]["value"] - 1.0) * 100.0, 2) if len(cpi_vals) >= 13 else None
    score_inflation_anchor = score(
        100 - abs(cpi_yoy_now - t10yie_now) * 30 if cpi_yoy_now is not None and t10yie_now is not None else None
    )

    if not hist_dates:
        raise RuntimeError("No matching Treasury observations; the previous flagship dataset was retained.")
    latest_mkt_date = hist_dates[-1]
    generated_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    flagship_json = {
        "meta": {"generatedAtUtc": generated_utc, "latestMarketDate": latest_mkt_date,
                 "lastPairedDate": next((row["date"] for row in reversed(cross_history) if row["basisPct"] is not None), None),
                 "optionsSource": "Yahoo Finance", "recessionModel": "Daily approximation of the NY Fed monthly yield-curve model",
                 "predictionMarketDate": AS_OF, "fundingDate": ov_dates[-1] if ov_dates else None},
        "snapshot": {
            "sofr": sofr_now,
            "effr": effr_now,
            "iorb": iorb_now,
            "onRrpBn": onrrp_now,
            "zqImpliedRate": zq_implied_rate,
            "ffImpliedMoveBps": ff_move_bps,
            "dgs10": dgs10_now,
            "dgs2": dgs2_now,
            "dgs3mo": dgs3mo_now,
            "spread2s10sBps": spread_2s10s,
            "spread10y3mBps": round(spread_10y3m * 100, 1) if spread_10y3m is not None else None,
            "probitRecessionProb": probit_rec,
            "tips10": tips10_now,
            "breakeven10": t10yie_now,
            "hyOasPct": hy_oas_now,
            "hyOasPercentile": cur_hy_pct,
            "vix": vix_now,
            "cpiYoYPct": cpi_yoy_now,
            "basisZScore": basis_z,
            "sofrMinusIorbBps": cur_sofr_iorb,
        },
        "polymarket": {
            "fedCutsEvent": {
                "title": fed_cuts_ev.get("title") if fed_cuts_ev else "Fed Rate Cuts",
                "endDate": (fed_cuts_ev.get("endDate") or "")[:10] if fed_cuts_ev else None,
                "volumeTotal": round(safe_float(fed_cuts_ev.get("volume"), 0.0), 0) if fed_cuts_ev else 0,
                "expectedCutsBps": expected_cuts_bps,
                "buckets": fed_cuts_buckets[:8],
            },
            "recessionMarket": rec_market,
            "treasuryTargets": treasury_targets,
            "microstructureTop": [{k: v for k, v in x.items() if k != "tokenId"} for x in micro_top[:20]],
            "orderbookDepths": orderbook_depths,
        },
        "termStructure": {
            "tenors": ["3M", "2Y", "5Y", "10Y", "30Y"],
            "snapshots": spot_curve_snapshots,
        },
        "options": options_data,
        "vasicekMc": vasicek_mc,
        "crossHistory": cross_history,
        "eventStudy": event_study,
        "scorecard": {
            "policyAlignment": score_policy_align,
            "macroGrowth": score_macro_growth,
            "fundingLiquidity": score_liquidity,
            "creditAppetite": score_credit,
            "inflationAnchor": score_inflation_anchor,
        },
    }

    # --- 6. Cross-asset data and out-of-sample OLS residuals ---
    m_dates, m_vals = align_series([yf["spy"], yf["gld"], yf["gdx"], yf["slv"], fred["tips10"], fred["t10yie"]])
    metals_series = []
    rolling_reg = []
    if len(m_dates) > 60:
        spy, gld, gdx, slv, tips, breakeven = (np.asarray(series, dtype=float) for series in m_vals)
        tips_diffs = np.diff(tips) * 100
        gld_returns = np.diff(np.log(gld)) * 100
        gdx_returns = np.diff(np.log(gdx)) * 100
        forecast_errors = []
        for i in range(59, len(tips_diffs)):
            x = tips_diffs[i - 59:i + 1]
            y = gld_returns[i - 59:i + 1]
            if np.std(x) <= 1e-6 or np.std(y) <= 1e-6:
                forecast_errors.clear()
                continue
            beta, alpha = np.polyfit(x, y, 1)
            gdx_beta, _ = np.polyfit(x, gdx_returns[i - 59:i + 1], 1)
            residual_z = None
            residual_cumulative = None
            if len(forecast_errors) >= 120:
                baseline = np.asarray(forecast_errors[-120:-60])
                recent = np.asarray(forecast_errors[-60:])
                residual_cumulative = round(float(np.sum(recent)), 3)
                scale = np.std(baseline, ddof=1) * math.sqrt(60)
                if scale > 1e-6:
                    residual_z = round(float(np.sum(recent - np.mean(baseline)) / scale), 3)
            rolling_reg.append({
                "date": m_dates[i + 1],
                "betaGldPer10bpsTips": round(float(beta * 10), 3),
                "betaGdxPer10bpsTips": round(float(gdx_beta * 10), 3),
                "rSquared": round(float(np.corrcoef(x, y)[0, 1] ** 2), 3),
                "residZ": residual_z,
                "residual60dPct": residual_cumulative,
            })
            if i + 1 < len(tips_diffs):
                forecast_errors.append(gld_returns[i + 1] - (alpha + beta * tips_diffs[i + 1]))
        for i, d in enumerate(m_dates):
            metals_series.append({
                "date": d,
                "spyIdx": round(float(spy[i] / spy[0] * 100), 4),
                "gldIdx": round(float(gld[i] / gld[0] * 100), 4),
                "gdxIdx": round(float(gdx[i] / gdx[0] * 100), 4),
                "slvIdx": round(float(slv[i] / slv[0] * 100), 4),
                "gldSlvRatio": round(float(gld[i] / slv[i]), 2),
                "gdxGldRatio": round(float(gdx[i] / gld[i]), 4),
                "tips10": float(tips[i]),
                "breakeven10": float(breakeven[i]),
            })

    cpi_yoy_series = [
        {"date": cpi_vals[i]["date"], "yoyPct": round((cpi_vals[i]["value"] / cpi_vals[i - 12]["value"] - 1.0) * 100.0, 2)}
        for i in range(12, len(cpi_vals))
        if cpi_vals[i - 12]["value"] > 0
    ]

    macro_json = {
        "meta": {"generatedAtUtc": generated_utc, "latestMarketDate": m_dates[-1] if m_dates else None,
                 "cpiDate": cpi_vals[-1]["date"] if cpi_vals else None,
                 "tipsDate": fred["tips10"][-1]["date"] if fred["tips10"] else None,
                 "breakevenDate": fred["t10yie"][-1]["date"] if fred["t10yie"] else None},
        "snapshot": {
            "cpiYoYPct": cpi_yoy_now,
            "tips10": tips10_now,
            "tips10Pctile": percentile_rank(tips_hist, tips10_now),
            "breakeven10": t10yie_now,
            "gldLatest": latest(yf["gld"]),
            "gdxLatest": latest(yf["gdx"]),
            "slvLatest": latest(yf["slv"]),
            "rollingBetaLatest": rolling_reg[-1]["betaGldPer10bpsTips"] if rolling_reg else None,
            "rollingGdxBetaLatest": rolling_reg[-1]["betaGdxPer10bpsTips"] if rolling_reg else None,
            "residual60dPct": rolling_reg[-1]["residual60dPct"] if rolling_reg else None,
            "rollingR2Latest": rolling_reg[-1]["rSquared"] if rolling_reg else None,
            "residZLatest": rolling_reg[-1]["residZ"] if rolling_reg else None,
        },
        "series": metals_series[-270:],
        "rollingRegression": rolling_reg[-260:],
        "cpiYoY": cpi_yoy_series[-36:],
    }
    write_dataset(flagship_path, flagship_json)
    if not metals_series:
        raise RuntimeError("Cross-asset prices or real yields unavailable; the previous macro dataset was retained.")
    write_dataset(Path(DATA_DIR, "macro.json"), macro_json)

    print(f"Successfully generated data/flagship.json and data/macro.json (date: {latest_mkt_date})")


if __name__ == "__main__":
    main()
