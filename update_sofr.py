"""Refresh the funding dashboard and calendar event study from FRED."""
import argparse
import csv
import io
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from statistics import median, quantiles
from urllib.parse import urlencode
from urllib.request import urlopen
from zipfile import ZipFile, is_zipfile

from publish_data import write_dataset

START_DATE = "2021-07-28"
SERIES = ("SOFR", "IORB", "EFFR")
OFFSETS = range(-5, 6)
OUTPUT = Path(__file__).resolve().parent / "data" / "sofr.json"


def read_observations(payload, as_of):
    # FRED groups series of different frequencies into separate CSV files.
    archive = io.BytesIO(payload)
    if is_zipfile(archive):
        with ZipFile(archive) as files:
            tables = [files.read(name) for name in files.namelist() if name.endswith(".csv")]
    else:
        tables = [payload]
    by_date = {}
    for table in tables:
        for row in csv.DictReader(io.StringIO(table.decode("utf-8-sig"))):
            day = row.get("observation_date") or row.get("DATE")
            if day and START_DATE <= day <= as_of.isoformat():
                by_date.setdefault(day, {}).update(row)

    observations = []
    for day, row in sorted(by_date.items()):
        try:
            sofr, iorb, effr = (float(row.get(series) or "") for series in SERIES)
        except ValueError:
            continue
        observations.append({
            "date": day, "sofr": sofr, "iorb": iorb, "effr": effr,
            "sofrMinusIorbBps": round((sofr - iorb) * 100, 1),
            "sofrMinusEffrBps": round((sofr - effr) * 100, 1),
        })
    return observations


def event_study(observations):
    groups = {"quarterEnd": [], "monthEnd": []}
    for index, (row, next_row) in enumerate(zip(observations, observations[1:])):
        month = row["date"][:7]
        if month == next_row["date"][:7]:
            continue
        is_quarter = int(month[-2:]) % 3 == 0
        if index < 5 or index + 5 >= len(observations):
            continue
        key = "quarterEnd" if is_quarter else "monthEnd"
        groups[key].append({
            "date": row["date"],
            "window": [observations[index + offset]["sofrMinusIorbBps"] for offset in OFFSETS],
        })

    result = {"offsets": list(OFFSETS)}
    for key, events in groups.items():
        bands = []
        for values in zip(*(event["window"] for event in events)):
            low, _, high = quantiles(values, n=4, method="inclusive") if len(values) > 1 else values * 3
            bands.append({"median": round(median(values), 2), "low": round(low, 2), "high": round(high, 2)})
        strongest = max(events, key=lambda event: event["window"][5], default=None)
        remaining = [event["window"][5] for event in events if event is not strongest]
        for event in events:
            window = event["window"]
            baseline = median(window[:5])
            spike = window[5] - baseline
            # A positive spike means +1 bp or greater above its own pre-event baseline.
            fade = (window[5] - window[10]) / spike if spike >= 1 else None
            recovery = next(
                (day for day, value in enumerate(window[6:], 1) if value <= baseline + 0.25 * spike),
                None,
            ) if fade is not None else None
            event.update({
                "baselineBps": round(baseline, 2),
                "spikeBps": round(spike, 2),
                "fadePct": round(fade * 100, 1) if fade is not None else None,
                "recoveryDays": recovery,
            })
        periods = [
            {"label": "2021–2023", **recovery_stats([event for event in events if event["date"][:4] <= "2023"])},
            {"label": "2024–2026", **recovery_stats([event for event in events if "2024" <= event["date"][:4] <= "2026"])},
        ]
        if any(event["date"][:4] > "2026" for event in events):
            periods.append({"label": "2027 onward", **recovery_stats([event for event in events if event["date"][:4] > "2026"])})
        result[key] = {
            "count": len(events),
            "firstDate": events[0]["date"] if events else None,
            "lastDate": events[-1]["date"] if events else None,
            "bands": bands,
            "dayZeroMedianWithoutLargest": round(median(remaining), 2) if remaining else None,
            "events": events,
            "recovery": recovery_stats(events),
            "periods": periods,
        }
    return result


def recovery_stats(events):
    spikes = [event for event in events if event["fadePct"] is not None]
    days = [event["recoveryDays"] for event in spikes if event["recoveryDays"] is not None]
    return {
        "eventCount": len(events),
        "spikeCount": len(spikes),
        "recoveredCount": len(days),
        "medianRecoveryDays": median(days) if days else None,
        "medianFadePct": round(median(event["fadePct"] for event in spikes), 1) if spikes else None,
    }


def build_dataset(payload, as_of):
    rows = read_observations(payload, as_of)
    if not rows:
        raise ValueError("FRED returned no dates with SOFR, IORB and EFFR; keeping the previous dataset.")
    study = event_study(rows)
    latest = rows[-1]
    window_start = (date.fromisoformat(latest["date"]) - timedelta(days=365)).isoformat()
    history = [row for row in rows if row["date"] > window_start]
    spread = latest["sofrMinusIorbBps"]
    spreads = [row["sofrMinusIorbBps"] for row in history]
    rank = sum(value <= spread for value in spreads) / len(history)
    p90 = quantiles(spreads, n=10, method="inclusive")[-1] if len(spreads) > 1 else spread
    return {
        "meta": {
            "generatedAtUtc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            "latestMarketDate": latest["date"],
            "historyStart": history[0]["date"],
        },
        "snapshot": {**latest, "sofrMinusIorbPctile": round(rank * 100, 1), "spreadP90Bps": round(p90, 2)},
        "history": history,
        "eventStudy": study,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--csv", type=Path, help="Build from a downloaded FRED CSV or ZIP archive.")
    parser.add_argument("--as-of", type=date.fromisoformat, default=datetime.now(timezone.utc).date())
    args = parser.parse_args()
    if args.csv:
        payload = args.csv.read_bytes()
    else:
        query = urlencode({"id": ",".join(SERIES), "cosd": START_DATE, "coed": args.as_of.isoformat()})
        with urlopen(f"https://fred.stlouisfed.org/graph/fredgraph.csv?{query}", timeout=30) as response:
            payload = response.read()

    dataset = build_dataset(payload, args.as_of)
    write_dataset(OUTPUT, dataset)
    print(f'SOFR research refreshed through {dataset["meta"]["latestMarketDate"]}')


if __name__ == "__main__":
    main()
