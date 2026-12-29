"""
metrics.py
==========
Computes daily decentralization metrics from the entity counts produced by
enrich.py, at three infrastructure levels:

    country   -- where nodes sit geographically (MaxMind country)
    asn       -- which autonomous system routes them (MaxMind ASN)
    provider  -- which organisation operates that AS (MaxMind ASN org)

Four metrics per level:

    HHI       Herfindahl-Hirschman Index, sum of squared shares. 1/n (even
              spread) to 1 (one entity holds everything). Higher = more
              concentrated.
    entropy   Shannon entropy in bits. 0 (one entity) to log2(n) (even
              spread). Higher = more diverse.
    gini      Gini coefficient of the count distribution, 0 (equal) to
              ~1 (maximally unequal).
    nakamoto  Smallest number of entities that together hold more than 50%.
              Lower = easier to capture.

No exogenous inputs. ETH price/volatility and jurisdictional risk weights
are deliberately excluded -- the dashboard forecasts the network from its
own history only.

Days whose node count is materially below the series cap belong to a
different sampling regime and are excluded, because entropy and Gini both
depend on how many entities were observed.

Usage:
    python metrics.py
"""

import csv
import os
import sys
from collections import defaultdict

import numpy as np
import pandas as pd

import aggstore

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
AGG_DIR = os.path.join(ROOT, "data", "agg")
METRICS_PATH = os.path.join(AGG_DIR, "daily_metrics.csv")

LEVELS = ["country", "asn", "provider"]
METRIC_NAMES = ["hhi", "entropy", "gini", "nakamoto"]

# The series cap is 1000. Upstream published 3000 records/day until
# 2026-08-15 and 1000 from 2026-08-25, so after filtering to public IPv4 a
# capped day yields ~1000 and a post-change day yields ~990-1000. Anything
# well below that is a partial snapshot and is dropped.
MIN_NODES_PER_DAY = 900


def compute_hhi(counts: np.ndarray) -> float:
    total = counts.sum()
    if total == 0:
        return np.nan
    shares = counts / total
    return float(np.sum(shares ** 2))


def compute_entropy(counts: np.ndarray) -> float:
    total = counts.sum()
    if total == 0:
        return np.nan
    nonzero = counts[counts > 0]
    shares = nonzero / total
    entropy = -np.sum(shares * np.log2(shares))
    return 0.0 if entropy == 0.0 else float(entropy)


def compute_gini(counts: np.ndarray) -> float:
    n = len(counts)
    if n == 0:
        return np.nan
    x_bar = counts.mean()
    if x_bar == 0:
        return np.nan
    # Sorted formulation: O(n log n) instead of an O(n^2) pairwise matrix.
    x = np.sort(counts)
    idx = np.arange(1, n + 1)
    return float((2.0 * np.sum(idx * x)) / (n * np.sum(x)) - (n + 1.0) / n)


def compute_nakamoto(counts: np.ndarray, threshold: float = 0.5) -> int:
    total = counts.sum()
    if total == 0:
        return np.nan
    desc = np.sort(counts)[::-1]
    cumulative = np.cumsum(desc)
    return int(np.argmax(cumulative > threshold * total) + 1)


def load_counts(level: str) -> dict:
    """snapshot_date -> np.ndarray of entity counts."""
    name = f"counts_{level}"
    if not aggstore.exists(name):
        raise FileNotFoundError(f"{aggstore.table_dir(name)} not found. Run enrich.py first.")

    by_day = defaultdict(list)
    for row in aggstore.iter_rows(name):
        by_day[row["snapshot_date"]].append(int(row["count"]))
    return {day: np.asarray(v, dtype=float) for day, v in by_day.items()}


def run():
    summary_path = os.path.join(AGG_DIR, "daily_summary.csv")
    if not os.path.exists(summary_path):
        print(f"{summary_path} not found. Run enrich.py first.", file=sys.stderr)
        return 1
    summary = pd.read_csv(summary_path)

    level_counts = {lvl: load_counts(lvl) for lvl in LEVELS}
    days = sorted(set.intersection(*(set(level_counts[lvl]) for lvl in LEVELS)))
    print(f"Days with counts at all three levels: {len(days)}")

    records = []
    for day in days:
        row = {"snapshot_date": day}
        for lvl in LEVELS:
            counts = level_counts[lvl][day]
            row[f"n_{lvl}"] = int(len(counts))
            row[f"hhi_{lvl}"] = round(compute_hhi(counts), 8)
            row[f"entropy_{lvl}"] = round(compute_entropy(counts), 8)
            row[f"gini_{lvl}"] = round(compute_gini(counts), 8)
            row[f"nakamoto_{lvl}"] = compute_nakamoto(counts)
        records.append(row)

    df = pd.DataFrame(records)
    df = df.merge(
        summary[["snapshot_date", "nodes", "nodes_before_cap",
                 "pct_country_resolved", "pct_asn_resolved",
                 "maxmind_asn_build"]],
        on="snapshot_date", how="left",
    )

    n_before = len(df)
    df["usable"] = df["nodes"] >= MIN_NODES_PER_DAY
    dropped = df[~df["usable"]]
    if len(dropped):
        print(f"\nDropping {len(dropped)} day(s) below {MIN_NODES_PER_DAY} nodes:")
        for _, r in dropped.head(20).iterrows():
            print(f"   {r['snapshot_date']}  nodes={int(r['nodes'])}")
        if len(dropped) > 20:
            print(f"   ... and {len(dropped) - 20} more")

    df = df[df["usable"]].drop(columns=["usable"]).reset_index(drop=True)

    os.makedirs(AGG_DIR, exist_ok=True)
    df.to_csv(METRICS_PATH, index=False)

    print("=" * 62)
    print("  DAILY METRICS")
    print("=" * 62)
    print(f"  days in      : {n_before}")
    print(f"  days kept    : {len(df)}")
    if len(df):
        print(f"  range        : {df['snapshot_date'].iloc[0]} -> {df['snapshot_date'].iloc[-1]}")
        print(f"  nodes/day    : min {int(df['nodes'].min())} max {int(df['nodes'].max())}")
        print()
        for lvl in LEVELS:
            print(f"  --- {lvl} ---")
            print(f"     entities  mean {df[f'n_{lvl}'].mean():8.1f}")
            for m in METRIC_NAMES:
                col = f"{m}_{lvl}"
                print(f"     {m:<9} mean {df[col].mean():8.4f}   "
                      f"min {df[col].min():8.4f}   max {df[col].max():8.4f}")
    print(f"\n  saved to     : {METRICS_PATH}")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(run())
