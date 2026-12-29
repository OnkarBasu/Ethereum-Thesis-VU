"""
export.py
=========
Assembles every JSON file the static dashboard reads. Nothing here touches
raw data -- it consumes only the aggregates produced by enrich.py,
metrics.py, train.py and forecast.py, so the published output contains no
IP addresses and no per-node rows.

Writes into docs/data/:
    meta.json       build time, coverage, provenance, cap, data quality
    kpi.json        current value + 30-day delta for 12 metric/level pairs
    eda.json        top-5 tables, country x organisation heatmap, categories,
                    company + hosting-type composition, country shares for
                    the world map, Lorenz curves
    trends.json     weekly share of the top 5 countries and organisations
    series.json     full metric history per level (for the charts)
    forecasts.json  holdout results, live forecasts, naive skill
    drift.json      live accuracy, PSI, entity churn, provenance drift

Usage:
    python export.py
"""

import datetime as dt
import json
import os
import sys

import numpy as np
import pandas as pd

import aggstore

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
AGG_DIR = os.path.join(ROOT, "data", "agg")
OUT_DIR = os.path.join(ROOT, "docs", "data")

LEVELS = ["country", "asn", "provider"]
SERIES = ["hhi", "entropy", "gini", "nakamoto"]
HORIZONS = [1, 7, 30]

# Kept in step with features.REGIME_START. Days before this are published and
# charted but never modelled -- upstream changed the composition of the node
# list on this date, so metrics either side are not comparable.
REGIME_START = "2026-08-20"

TOP_N = 5
# Tall segmented bar: at most 6 parts, so the top 5 plus "Other".
COMPOSITION_PARTS = 5
LORENZ_POINTS = 120
HEATMAP_COUNTRIES = 8
HEATMAP_ORGS = 8
RECENT_WINDOW = 30
CHURN_WINDOW = 7


def jsonable(x):
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (np.floating,)):
        return None if np.isnan(x) else round(float(x), 6)
    if isinstance(x, (np.bool_,)):
        return bool(x)
    if pd.isna(x) if np.isscalar(x) else False:
        return None
    return x


def write_json(name: str, payload):
    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, name)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, default=jsonable, separators=(",", ":"))
    size = os.path.getsize(path)
    print(f"  {name:<18} {size/1024:8.1f} KB")
    return path


def read_csv(name: str, required=True):
    path = os.path.join(AGG_DIR, name)
    if not os.path.exists(path):
        if required:
            print(f"{path} not found.", file=sys.stderr)
            sys.exit(1)
        return None
    return pd.read_csv(path)


# --------------------------------------------------------------------------
# Drift measures
# --------------------------------------------------------------------------

def population_stability_index(base: np.ndarray, recent: np.ndarray,
                               n_bins: int = None) -> float:
    """
    PSI between a baseline and a recent sample of the same quantity.

    Bin edges come from the baseline's quantiles, so each baseline bin holds
    ~1/n_bins of its mass. PSI sums (r - b) * ln(r / b) across bins.
    Rule of thumb: < 0.1 stable, 0.1-0.25 moderate shift, > 0.25 major shift.

    Two details matter a great deal at the sample sizes here, and getting
    either wrong makes the statistic useless:

    1. BIN COUNT MUST FOLLOW SAMPLE SIZE. A 30-day recent window spread over
       10 bins leaves several bins empty by chance alone. We use roughly ten
       observations per bin, clamped to 3..10 bins.

    2. EMPTY BINS NEED PRINCIPLED SMOOTHING, NOT A TINY FLOOR. Substituting
       something like 1e-6 for a zero makes one empty bin contribute
       (0 - 0.1) * ln(1e-6 / 0.1) ~ +1.15 on its own, so three empty bins
       manufacture a PSI of 3.5 out of nothing. Additive (Laplace) smoothing
       of half a count per bin keeps an empty bin's contribution
       proportionate to how much data there actually is.
    """
    base = np.asarray(base, dtype=float)
    base = base[~np.isnan(base)]
    recent = np.asarray(recent, dtype=float)
    recent = recent[~np.isnan(recent)]
    if len(recent) == 0 or len(base) == 0:
        return float("nan")

    if n_bins is None:
        n_bins = int(np.clip(len(recent) // 10, 3, 10))
    if len(base) < n_bins:
        return float("nan")

    edges = np.unique(np.quantile(base, np.linspace(0, 1, n_bins + 1)))
    if len(edges) < 3:
        return 0.0
    edges[0], edges[-1] = -np.inf, np.inf

    b_counts, _ = np.histogram(base, bins=edges)
    r_counts, _ = np.histogram(recent, bins=edges)

    k = len(b_counts)
    alpha = 0.5
    b_pct = (b_counts + alpha) / (b_counts.sum() + alpha * k)
    r_pct = (r_counts + alpha) / (r_counts.sum() + alpha * k)
    return float(np.sum((r_pct - b_pct) * np.log(r_pct / b_pct)))


def psi_null_thresholds(base: np.ndarray, n_recent: int, n_draws: int = 200,
                        seed: int = 7):
    """
    Thresholds for "is this PSI big?", calibrated to THIS series and THIS
    sample size.

    The textbook 0.1 / 0.25 bands assume thousands of observations. Against a
    30-day window they are far too tight: resampling the baseline against
    itself clears 0.1 about a quarter of the time, so a fixed band would call
    pure noise "moderate drift" and the panel would cry wolf daily.

    Instead we draw `n_draws` windows of size n_recent from the baseline
    itself -- where, by construction, there is no drift -- and read the
    thresholds off that null distribution. A PSI above the 90th percentile is
    a shift bigger than nine in ten no-drift days would produce; above the
    99th, bigger than ninety-nine in a hundred.
    """
    base = np.asarray(base, dtype=float)
    base = base[~np.isnan(base)]
    if len(base) < 20 or n_recent <= 0:
        return None
    rng = np.random.default_rng(seed)
    draws = []
    for _ in range(n_draws):
        idx = rng.choice(len(base), size=n_recent, replace=True)
        v = population_stability_index(base, base[idx])
        if not np.isnan(v):
            draws.append(v)
    if len(draws) < 20:
        return None
    return {
        "moderate": float(np.quantile(draws, 0.90)),
        "major": float(np.quantile(draws, 0.99)),
    }


def entity_churn(counts: pd.DataFrame, days: list) -> dict:
    """Entities appearing/disappearing between the last two CHURN_WINDOWs."""
    if len(days) < CHURN_WINDOW * 2:
        return {"arrived": [], "departed": [], "n_arrived": 0, "n_departed": 0}

    recent_days = set(days[-CHURN_WINDOW:])
    prior_days = set(days[-CHURN_WINDOW * 2:-CHURN_WINDOW])

    recent = counts[counts["snapshot_date"].isin(recent_days)]
    prior = counts[counts["snapshot_date"].isin(prior_days)]

    recent_share = recent.groupby(["entity", "label"])["count"].sum()
    prior_set = set(prior["entity"])
    recent_set = set(recent["entity"])

    arrived = []
    for (ent, label), n in recent_share.sort_values(ascending=False).items():
        if ent not in prior_set:
            arrived.append({"entity": ent, "label": label, "nodes": int(n)})
        if len(arrived) >= 10:
            break

    prior_share = prior.groupby(["entity", "label"])["count"].sum()
    departed = []
    for (ent, label), n in prior_share.sort_values(ascending=False).items():
        if ent not in recent_set:
            departed.append({"entity": ent, "label": label, "nodes": int(n)})
        if len(departed) >= 10:
            break

    return {
        "arrived": arrived, "departed": departed,
        "n_arrived": len(recent_set - prior_set),
        "n_departed": len(prior_set - recent_set),
    }


# --------------------------------------------------------------------------
# Builders
# --------------------------------------------------------------------------

def build_meta(metrics, summary, manifest):
    last = summary.iloc[-1]
    recent = summary.tail(RECENT_WINDOW)
    caps = summary["cap"].dropna().unique().tolist()
    first_day = str(metrics["snapshot_date"].iloc[0])
    last_day = str(metrics["snapshot_date"].iloc[-1])
    calendar_days = (dt.date.fromisoformat(last_day) - dt.date.fromisoformat(first_day)).days + 1
    man_last = manifest.get(last_day, {}) if manifest else {}
    return {
        "data_through": last_day,
        "calendar_days": calendar_days,
        "coverage_pct": round(100.0 * len(metrics) / calendar_days, 1),
        "records_in_file_latest": jsonable(pd.to_numeric(man_last.get("records_in_file"), errors="coerce")),
        "commit_latest": str(man_last.get("commit_sha", ""))[:10],
        "window_first_day": str(metrics["snapshot_date"].iloc[-RECENT_WINDOW]) if len(metrics) >= RECENT_WINDOW else first_day,
        "generated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "first_day": str(metrics["snapshot_date"].iloc[0]),
        "last_day": str(metrics["snapshot_date"].iloc[-1]),
        "n_days": int(len(metrics)),
        "node_cap": jsonable(last.get("cap")),
        "caps_seen": [jsonable(c) for c in caps],
        "nodes_latest": jsonable(last.get("nodes")),
        "nodes_before_cap_latest": jsonable(last.get("nodes_before_cap")),
        "pct_country_resolved": jsonable(recent["pct_country_resolved"].mean()),
        "pct_asn_resolved": jsonable(recent["pct_asn_resolved"].mean()),
        "maxmind_city_build": str(last.get("maxmind_city_build", "")),
        "maxmind_asn_build": str(last.get("maxmind_asn_build", "")),
        "n_predictors": 16,
        "lags": [1, 7, 14, 30],
        "regime_start": REGIME_START,
        "n_days_modelled": int((metrics["snapshot_date"].astype(str) >= REGIME_START).sum()),
        "regime_note": ("On " + REGIME_START + " the upstream project changed which "
                        "nodes it publishes: the same 1,000 nodes now resolve to about "
                        "30% more distinct operators. Metrics before and after are not "
                        "comparable, so only the later period is used for modelling."),
        "horizons": HORIZONS,
        "levels": LEVELS,
        "series": SERIES,
        "privacy_note": ("Published data contains aggregate entity counts only. "
                         "No IP addresses or per-node records are included."),
        "weak_series": [{
            "level": "country", "series": "gini",
            "note": ("Country-level Gini is driven by the tail of one- and two-node "
                     "countries, which a 1,000-node sample truncates erratically. "
                     "Against a 3,000-node sample over 336 shared days it correlates "
                     "only 0.41, where every other series correlates 0.82-0.99. "
                     "Read it with more caution than the others."),
        }],
    }


def build_kpi(metrics):
    out = []
    for level in LEVELS:
        for series in SERIES:
            col = f"{series}_{level}"
            if col not in metrics.columns:
                continue
            s = metrics[col].dropna()
            if s.empty:
                continue
            current = float(s.iloc[-1])
            # Compare with the value 30 CALENDAR days earlier (or the nearest
            # observed day before it), not 30 rows earlier: upstream skipped
            # some days, and a row offset would then reach further back.
            dates = pd.to_datetime(metrics.loc[s.index, "snapshot_date"])
            target = dates.iloc[-1] - pd.Timedelta(days=RECENT_WINDOW)
            earlier = s[dates.values <= target.to_datetime64()]
            prior = float(earlier.iloc[-1]) if len(earlier) else float(s.iloc[0])
            delta_pct = ((current - prior) / prior * 100.0) if prior else None
            out.append({
                "level": level, "series": series,
                "current": round(current, 6),
                "prior_30d": round(prior, 6),
                "delta_pct": round(delta_pct, 2) if delta_pct is not None else None,
                "spark": [round(float(v), 6) for v in s.tail(RECENT_WINDOW).tolist()],
            })
    return out


def top_table(counts: pd.DataFrame, days: set, n: int = TOP_N):
    recent = counts[counts["snapshot_date"].isin(days)]
    total = recent["count"].sum()
    if total == 0:
        return []
    agg = (recent.groupby(["entity", "label"])["count"].sum()
                 .sort_values(ascending=False).head(n))
    return [{"entity": e, "label": l, "nodes": int(v),
             "share_pct": round(100.0 * v / total, 3)}
            for (e, l), v in agg.items()]



def build_heatmap(joint: pd.DataFrame, counts_country: pd.DataFrame, days_recent: set):
    """
    Country x organisation heatmap.

    Cells are the share of THAT COUNTRY's nodes held by that organisation,
    which is the framing that exposes concentration hidden by geography: a
    country can look like an independent jurisdiction while one operator
    runs most of the machines inside it.
    """
    if joint is None or joint.empty:
        return None

    recent = joint[joint["snapshot_date"].isin(days_recent)]
    if recent.empty:
        return None

    # Denominators come from the full per-country counts, not from the joint
    # table: a node with a country but no resolvable organisation is still one
    # of that country's nodes.
    cc = counts_country[counts_country["snapshot_date"].isin(days_recent)]
    by_country = cc.groupby("entity")["count"].sum().sort_values(ascending=False)
    countries = by_country.head(HEATMAP_COUNTRIES).index.tolist()

    sub = recent[recent["country"].isin(countries)]
    by_org = sub.groupby("org")["count"].sum().sort_values(ascending=False)
    orgs = by_org.head(HEATMAP_ORGS).index.tolist()

    cells = []
    for country in countries:
        country_total = float(by_country[country])
        for org in orgs:
            v = sub[(sub["country"] == country) & (sub["org"] == org)]["count"].sum()
            cells.append({
                "country": country, "org": org,
                "nodes": int(v),
                "share_of_country_pct": (round(100.0 * float(v) / country_total, 2)
                                         if country_total else 0.0),
            })

    # Operators present in more than one of the displayed countries -- the
    # cross-border concentration the heatmap is there to reveal.
    spread = (sub.groupby("org")["country"].nunique().sort_values(ascending=False))
    multi = [{"org": o, "n_countries": int(n)} for o, n in spread.items() if n > 1][:10]

    grand_total = float(cc["count"].sum())
    multi_orgs = set(spread[spread > 1].index)
    multi_share = float(recent[recent["org"].isin(multi_orgs)]["count"].sum())

    return {
        "countries": countries,
        "orgs": orgs,
        "cells": cells,
        "multi_country_orgs": multi,
        "multi_country_share_pct": (round(100.0 * multi_share / grand_total, 2)
                                    if grand_total else 0.0),
    }


def build_composition(counts: pd.DataFrame, days: set, n: int = COMPOSITION_PARTS):
    """Top n entities plus one 'Other' part, summing to 100%."""
    recent = counts[counts["snapshot_date"].isin(days)]
    total = float(recent["count"].sum())
    if total == 0:
        return []
    agg = (recent.groupby(["entity", "label"])["count"].sum()
                 .sort_values(ascending=False))
    parts = [{"entity": e, "label": l, "nodes": int(v),
              "share_pct": round(100.0 * v / total, 3)}
             for (e, l), v in agg.head(n).items()]
    rest = float(agg.iloc[n:].sum())
    if rest > 0:
        parts.append({"entity": "__other__", "label": f"Other ({len(agg) - n})",
                      "nodes": int(rest), "share_pct": round(100.0 * rest / total, 3),
                      "other": True})
    return parts


def build_map(counts_country: pd.DataFrame, days: set):
    """Every country's share of node-days over the window, keyed by ISO-2."""
    recent = counts_country[counts_country["snapshot_date"].isin(days)]
    total = float(recent["count"].sum())
    if total == 0:
        return {}
    agg = (recent.groupby(["entity", "label"])["count"].sum()
                 .sort_values(ascending=False))
    return {e: {"label": l, "nodes": int(v),
                "share_pct": round(100.0 * v / total, 3), "rank": i + 1}
            for i, ((e, l), v) in enumerate(agg.items())}


def build_lorenz(counts_by_level, day):
    """
    Lorenz curve per level for the latest day: entities sorted smallest
    first, cumulative share of entities (x) against cumulative share of
    nodes (y). The further below the diagonal, the higher that level's Gini.
    """
    out = {}
    for level in LEVELS:
        c = counts_by_level[level]
        v = np.sort(c.loc[c["snapshot_date"] == day, "count"].to_numpy(dtype=float))
        if len(v) < 2 or v.sum() == 0:
            continue
        y = np.concatenate([[0.0], np.cumsum(v) / v.sum()])
        x = np.linspace(0.0, 1.0, len(y))
        if len(y) > LORENZ_POINTS:
            idx = np.unique(np.linspace(0, len(y) - 1, LORENZ_POINTS).round().astype(int))
            x, y = x[idx], y[idx]
        # Share held by the largest 10% of entities: the curve's headline.
        k = max(1, int(round(len(v) * 0.10)))
        out[level] = {"x": [round(float(a), 4) for a in x],
                      "y": [round(float(b), 4) for b in y],
                      "n_entities": int(len(v)),
                      "top10pct_share": round(100.0 * float(v[-k:].sum() / v.sum()), 2)}
    return {"day": str(day), "levels": out}


def build_trends(counts_by_level, days_recent):
    """
    Weekly share of the current top 5 countries and organisations.

    The top 5 are fixed by the recent window, so each line follows the same
    entity across the whole history and colour follows the entity, not its
    rank in a given week. A week's value is the mean of its daily shares;
    daily values are too noisy at 1,000 nodes to read as a trend.
    """
    out = {}
    for level in ("country", "provider"):
        c = counts_by_level[level]
        tops = top_table(c, days_recent)
        keys = [t["entity"] for t in tops]
        daily_total = c.groupby("snapshot_date")["count"].sum()
        sub = c[c["entity"].isin(keys)]
        share = (sub.pivot_table(index="snapshot_date", columns="entity",
                                 values="count", aggfunc="sum")
                    .reindex(daily_total.index).fillna(0.0))
        share = share.div(daily_total, axis=0) * 100.0
        share.index = pd.to_datetime(share.index)
        resampler = share.resample("W-MON", label="left", closed="left")
        weekly = resampler.mean()
        # A week with only a day or two observed (the current part-week, or a
        # stretch where upstream skipped days) is too noisy to plot as a trend.
        weekly = weekly[resampler.size() >= 4]
        weekly = weekly.dropna(how="all")
        out.setdefault("weeks", [d.strftime("%Y-%m-%d") for d in weekly.index])
        out[level] = [{"entity": t["entity"], "label": t["label"],
                       "values": [None if pd.isna(v) else round(float(v), 3)
                                  for v in weekly.get(t["entity"],
                                                      pd.Series(index=weekly.index)).tolist()]}
                      for t in tops]
    return out


def build_eda(counts_by_level, category_counts, joint, days_recent):
    eda = {"window_days": len(days_recent), "top": {}}
    for level in LEVELS:
        eda["top"][level] = top_table(counts_by_level[level], days_recent)

    if category_counts is not None:
        recent = category_counts[category_counts["snapshot_date"].isin(days_recent)]
        total = recent["count"].sum()
        agg = recent.groupby("entity")["count"].sum().sort_values(ascending=False)
        eda["categories"] = [
            {"category": k, "nodes": int(v),
             "share_pct": round(100.0 * v / total, 3) if total else 0.0}
            for k, v in agg.items()
        ]

    eda["heatmap"] = build_heatmap(joint, counts_by_level["country"], days_recent)

    eda["composition"] = {
        "provider": build_composition(counts_by_level["provider"], days_recent),
        "category": (build_composition(category_counts, days_recent, n=5)
                     if category_counts is not None else []),
    }
    eda["map"] = build_map(counts_by_level["country"], days_recent)
    eda["lorenz"] = build_lorenz(counts_by_level, max(days_recent))
    return eda


def build_series(metrics):
    out = {"dates": [str(d) for d in metrics["snapshot_date"].tolist()]}
    for level in LEVELS:
        for series in SERIES:
            col = f"{series}_{level}"
            if col in metrics.columns:
                out[col] = [jsonable(v) for v in metrics[col].tolist()]
    for col in ("nodes", "nodes_before_cap", "n_country", "n_asn", "n_provider"):
        if col in metrics.columns:
            out[col] = [jsonable(v) for v in metrics[col].tolist()]
    return out


def error_band_pct(holdout_preds):
    """Per-cell empirical error band: the 80th percentile of absolute percentage
    error over that cell's own holdout days.

    Preferred to the mean (MAPE) because a band should cover most days, not the
    average day -- MAPE is pulled down by the quiet middle of the distribution.
    """
    band = {}
    if holdout_preds is None or holdout_preds.empty:
        return band
    hp = holdout_preds.copy()
    for c in ("actual", "predicted"):
        hp[c] = pd.to_numeric(hp[c], errors="coerce")
    hp = hp.dropna(subset=["actual", "predicted"])
    hp = hp[hp["actual"] != 0]
    if hp.empty:
        return band
    hp["ape"] = (hp["predicted"] - hp["actual"]).abs() / hp["actual"].abs() * 100.0
    for (lvl, ser, h), grp in hp.groupby(["level", "series", "horizon"]):
        band[(lvl, ser, int(h))] = round(float(np.percentile(grp["ape"], 80)), 4)
    return band


def build_forecasts(results, log, metrics, holdout_preds=None):
    table, quality = [], {}
    if results is not None:
        for _, r in results.iterrows():
            if r.get("status") != "ok":
                continue
            h = int(r["horizon"])
            n_hold = jsonable(r.get("n_holdout"))
            # Provisional when the holdout is shorter than two horizon lengths.
            # Forecasts made h days out from consecutive origins share almost
            # all of their input, so n overlapping points carry far less
            # independent evidence than n days suggests: at h = 30 a 14-day
            # holdout has not yet seen one clean horizon's worth of error.
            provisional = bool(n_hold is not None and n_hold < 2 * h)
            row = {
                "level": r["level"], "series": r["series"],
                "horizon": h,
                "algorithm": r.get("algorithm", ""),
                "mape": jsonable(r.get("mape")),
                "mape_naive": jsonable(r.get("mape_naive")),
                "skill_pct": jsonable(r.get("skill_pct")),
                "n_train": jsonable(r.get("n_train")),
                "n_holdout": n_hold,
                "holdout_start": str(r.get("holdout_start", "")),
                "holdout_end": str(r.get("holdout_end", "")),
                "provisional": provisional,
            }
            table.append(row)
            quality[(r["level"], r["series"], h)] = row

    band = error_band_pct(holdout_preds)

    # Latest observed value per level/series: the anchor the outlook reads from,
    # plus where that value sits inside the recent distribution. Without the
    # percentile a reader cannot tell a forecast trend from plain reversion: if
    # the last observed day was an outlier, every model will predict a move back
    # toward normal and that is not a finding about the network.
    current, pctile, median_90 = {}, {}, {}
    if metrics is not None and len(metrics):
        m = metrics.sort_values("snapshot_date")
        last = m.iloc[-1]
        recent = m[m["snapshot_date"].astype(str) >= REGIME_START].tail(90)
        for lvl in LEVELS:
            for ser in SERIES:
                col = f"{ser}_{lvl}"
                if col not in m.columns:
                    continue
                cur = jsonable(last[col])
                current[(lvl, ser)] = cur
                hist = pd.to_numeric(recent[col], errors="coerce").dropna()
                if cur is not None and len(hist) >= 20:
                    pctile[(lvl, ser)] = round(
                        float((hist.values < cur).mean() * 100.0), 1)
                    median_90[(lvl, ser)] = jsonable(float(hist.median()))

    live = []
    if log is not None and not log.empty:
        open_fc = log[pd.to_numeric(log["actual"], errors="coerce").isna()]
        latest_origin = open_fc["origin_date"].max() if not open_fc.empty else None
        if latest_origin:
            for _, r in open_fc[open_fc["origin_date"] == latest_origin].iterrows():
                h = int(r["horizon"])
                key = (r["level"], r["series"], h)
                q = quality.get(key, {})
                cur = current.get((r["level"], r["series"]))
                pred = jsonable(pd.to_numeric(r["predicted"], errors="coerce"))
                naive = jsonable(pd.to_numeric(r["naive"], errors="coerce"))
                band_pct = band.get(key, q.get("mape"))
                rec = {
                    "level": r["level"], "series": r["series"], "horizon": h,
                    "origin_date": str(r["origin_date"]),
                    "target_date": str(r["target_date"]),
                    "predicted": pred,
                    "naive": naive,
                    "current": cur,
                    "algorithm": q.get("algorithm", ""),
                    "mape": q.get("mape"),
                    "n_holdout": q.get("n_holdout"),
                    "band_pct": band_pct,
                    "provisional": bool(q.get("provisional", False)),
                    "current_pctile": pctile.get((r["level"], r["series"])),
                    "median_90d": median_90.get((r["level"], r["series"])),
                }
                if pred is not None and band_pct is not None:
                    w = abs(pred) * float(band_pct) / 100.0
                    rec["band_lo"] = round(pred - w, 6)
                    rec["band_hi"] = round(pred + w, 6)
                if pred is not None and cur:
                    rec["change_pct"] = round((pred - cur) / abs(cur) * 100.0, 2)
                live.append(rec)
    return {"holdout": table, "live": live}


def build_drift(metrics, counts_by_level, summary, log, results):
    drift = {}

    # 1. Live accuracy -- settled forecasts, rolling.
    live_acc = []
    if log is not None and not log.empty:
        settled = log.copy()
        settled["actual"] = pd.to_numeric(settled["actual"], errors="coerce")
        settled["abs_pct_err"] = pd.to_numeric(settled["abs_pct_err"], errors="coerce")
        settled["naive_abs_pct_err"] = pd.to_numeric(settled["naive_abs_pct_err"],
                                                     errors="coerce")
        settled = settled.dropna(subset=["abs_pct_err"])
        for (level, series, h), grp in settled.groupby(["level", "series", "horizon"]):
            grp = grp.sort_values("target_date")
            holdout_mape = None
            if results is not None:
                m = results[(results["level"] == level) &
                            (results["series"] == series) &
                            (results["horizon"] == h)]
                if len(m):
                    holdout_mape = jsonable(m.iloc[0].get("mape"))
            live_acc.append({
                "level": level, "series": series, "horizon": int(h),
                "n_settled": int(len(grp)),
                "live_mape": round(float(grp["abs_pct_err"].mean()), 4),
                "live_mape_30d": round(float(grp["abs_pct_err"].tail(30).mean()), 4),
                "live_naive_mape": (round(float(grp["naive_abs_pct_err"].mean()), 4)
                                    if grp["naive_abs_pct_err"].notna().any() else None),
                "holdout_mape": holdout_mape,
                "dates": [str(d) for d in grp["target_date"].tail(90).tolist()],
                "errors": [round(float(v), 4) for v in grp["abs_pct_err"].tail(90).tolist()],
            })
    drift["live_accuracy"] = live_acc

    # Forecasts that have not reached their target date yet. Without this the
    # live-accuracy panel is simply blank on a fresh deployment, which reads as
    # broken rather than as "not due yet".
    pending = []
    if log is not None and not log.empty:
        open_fc = log[pd.to_numeric(log["actual"], errors="coerce").isna()]
        if not open_fc.empty:
            for h, grp in open_fc.groupby("horizon"):
                pending.append({
                    "horizon": int(h),
                    "n_open": int(len(grp)),
                    "first_settles": str(grp["target_date"].min()),
                })
    drift["live_accuracy_pending"] = sorted(pending, key=lambda r: r["horizon"])

    # 2. PSI on each level's four base series: recent 30d vs the rest of the
    #    MODELLED window. The baseline deliberately excludes everything before
    #    the regime break -- including it would just re-detect that break every
    #    day forever and drown out the shifts the panel exists to catch.
    psi = []
    modelled = metrics[metrics["snapshot_date"].astype(str) >= REGIME_START]
    for level in LEVELS:
        for series in SERIES:
            col = f"{series}_{level}"
            if col not in modelled.columns:
                continue
            s = modelled[col].dropna()
            if len(s) < RECENT_WINDOW * 3:
                continue
            base, recent = s.iloc[:-RECENT_WINDOW].values, s.iloc[-RECENT_WINDOW:].values
            val = population_stability_index(base, recent)
            if np.isnan(val):
                continue
            thr = psi_null_thresholds(base, len(recent))
            t_mod, t_maj = (0.1, 0.25) if thr is None else (thr["moderate"],
                                                            thr["major"])
            # A near-constant series (country Nakamoto is almost always 2 or 3)
            # yields PSI 0 AND a null distribution of 0, which would make every
            # strict comparison fall through to "major". Fall back to the fixed
            # bands when the calibrated null is degenerate, and compare with <=
            # so an exactly-zero PSI reads as stable rather than as drift.
            if t_maj <= 0:
                t_mod, t_maj = 0.1, 0.25
            band = ("stable" if val <= t_mod
                    else ("moderate" if val <= t_maj else "major"))
            psi.append({"level": level, "series": series,
                        "psi": round(val, 4), "band": band,
                        "threshold_moderate": round(t_mod, 4),
                        "threshold_major": round(t_maj, 4)})
    drift["psi"] = psi
    drift["psi_baseline"] = {
        "from": REGIME_START,
        "n_baseline_days": max(len(modelled) - RECENT_WINDOW, 0),
        "n_recent_days": min(RECENT_WINDOW, len(modelled)),
        "thresholds": ("calibrated per series by resampling the baseline "
                       "against itself; 'moderate' is the 90th percentile of "
                       "that no-drift null, 'major' the 99th"),
    }

    # 3. Entity churn per level.
    churn = {}
    for level in LEVELS:
        counts = counts_by_level[level]
        days = sorted(counts["snapshot_date"].unique().tolist())
        churn[level] = entity_churn(counts, days)
    drift["churn"] = churn

    # 4. Provenance / data-quality drift.
    recent = summary.tail(RECENT_WINDOW)
    drift["provenance"] = {
        "dates": [str(d) for d in summary["snapshot_date"].tail(90).tolist()],
        "pct_asn_resolved": [jsonable(v) for v in summary["pct_asn_resolved"].tail(90).tolist()],
        "pct_country_resolved": [jsonable(v) for v in summary["pct_country_resolved"].tail(90).tolist()],
        "nodes": [jsonable(v) for v in summary["nodes"].tail(90).tolist()],
        "nodes_before_cap": [jsonable(v) for v in summary["nodes_before_cap"].tail(90).tolist()],
        "maxmind_builds_seen": sorted(
            {str(v) for v in summary["maxmind_asn_build"].dropna().unique()}
        ),
        "asn_resolved_mean_30d": jsonable(recent["pct_asn_resolved"].mean()),
        "cap_binding": bool(
            pd.to_numeric(recent["nodes_before_cap"], errors="coerce").gt(
                pd.to_numeric(recent["cap"], errors="coerce")).any()
        ),
    }
    return drift


def run():
    metrics = read_csv("daily_metrics.csv")
    summary = read_csv("daily_summary.csv")
    results = read_csv("model_results.csv", required=False)
    log = read_csv("forecast_log.csv", required=False)
    holdout_preds = read_csv("holdout_predictions.csv", required=False)
    category_counts = aggstore.read_df("counts_category", required=False)
    joint = aggstore.read_df("counts_country_org", required=False)

    counts_by_level = {}
    for lvl in LEVELS:
        counts_by_level[lvl] = aggstore.read_df(f"counts_{lvl}")

    metrics = metrics.sort_values("snapshot_date").reset_index(drop=True)
    summary = summary.sort_values("snapshot_date").reset_index(drop=True)

    all_days = sorted(metrics["snapshot_date"].tolist())
    days_recent = set(all_days[-RECENT_WINDOW:])

    print("=" * 62)
    print("  DASHBOARD EXPORT")
    print("=" * 62)
    manifest = {}
    man_path = os.path.join(ROOT, "data", "manifest.csv")
    if os.path.exists(man_path):
        manifest = {r["snapshot_date"]: r for _, r in
                    pd.read_csv(man_path, dtype=str).iterrows()}
    write_json("meta.json", build_meta(metrics, summary, manifest))
    write_json("kpi.json", build_kpi(metrics))
    write_json("eda.json", build_eda(counts_by_level, category_counts, joint, days_recent))
    write_json("trends.json", build_trends(counts_by_level, days_recent))
    write_json("series.json", build_series(metrics))
    write_json("forecasts.json",
               build_forecasts(results, log, metrics, holdout_preds))
    write_json("drift.json", build_drift(metrics, counts_by_level, summary, log, results))
    print("=" * 62)
    print(f"  days covered : {len(metrics)}  "
          f"({all_days[0]} -> {all_days[-1]})")
    print(f"  output       : {OUT_DIR}")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(run())
