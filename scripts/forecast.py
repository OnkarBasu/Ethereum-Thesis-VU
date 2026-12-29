"""
forecast.py
===========
Scores the 36 saved models against the most recent feature row and records
the result, then evaluates forecasts made in the past against what actually
happened.

Two things happen here, and the second is what makes the dashboard's drift
panel honest:

  1. FORWARD SCORING. Take the latest day T that has all 16 predictors,
     predict Y_{T+h} for h = 1, 7, 30, and append each prediction to
     data/agg/forecast_log.csv with the date it refers to.

  2. BACKWARD SETTLEMENT. Any logged forecast whose target_date has since
     been observed is joined to the actual value and its error computed.
     That gives a rolling record of how the models have performed in
     production, not just on the frozen holdout -- the two diverge, and the
     gap is exactly what drift means.

The naive carry-forward forecast is logged alongside every model forecast,
so live skill can be tracked the same way holdout skill was.

Usage:
    python forecast.py
"""

import datetime as dt
import os
import sys
import warnings

import numpy as np
import pandas as pd

warnings.filterwarnings("ignore")

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
AGG_DIR = os.path.join(ROOT, "data", "agg")
MODELS_DIR = os.path.join(ROOT, "models")

LEVELS = ["country", "asn", "provider"]
SERIES = ["hhi", "entropy", "gini", "nakamoto"]
LAG_KS = [1, 7, 14, 30]
HORIZONS = [1, 7, 30]

LOG_PATH = os.path.join(AGG_DIR, "forecast_log.csv")
LOG_FIELDS = [
    "run_date", "origin_date", "target_date", "level", "series", "horizon",
    "predicted", "naive", "actual", "abs_pct_err", "naive_abs_pct_err",
]


def predictor_names(level: str) -> list:
    return [f"{s}_{level}_lag{k}" for s in SERIES for k in LAG_KS]


def load_log() -> pd.DataFrame:
    if os.path.exists(LOG_PATH):
        return pd.read_csv(LOG_PATH)
    return pd.DataFrame(columns=LOG_FIELDS)


def score_forward(blocks: dict, run_date: str) -> list:
    from pycaret.regression import load_model, predict_model

    rows = []
    for level in LEVELS:
        block = blocks[level]
        preds_cols = predictor_names(level)

        # Latest row with a complete predictor set.
        complete = block.dropna(subset=preds_cols)
        if complete.empty:
            print(f"  {level}: no complete predictor row", flush=True)
            continue
        origin = complete.iloc[-1]
        origin_date = pd.to_datetime(origin["snapshot_date"])
        X = origin[preds_cols].to_frame().T.astype(float)

        for series in SERIES:
            naive_val = origin.get(f"{series}_{level}", np.nan)
            for h in HORIZONS:
                stem = os.path.join(MODELS_DIR, f"{level}_{series}_h{h}")
                if not os.path.exists(stem + ".pkl"):
                    continue
                try:
                    model = load_model(stem, verbose=False)
                    out = predict_model(model, data=X)
                    col = next(c for c in out.columns
                               if c.lower() in ("prediction_label", "label"))
                    yhat = float(out[col].iloc[0])
                except Exception as exc:
                    print(f"  {level}/{series}/h{h}: scoring failed ({exc})",
                          flush=True)
                    continue

                rows.append({
                    "run_date": run_date,
                    "origin_date": str(origin_date.date()),
                    "target_date": str((origin_date + pd.Timedelta(days=h)).date()),
                    "level": level, "series": series, "horizon": h,
                    "predicted": round(yhat, 8),
                    "naive": round(float(naive_val), 8) if pd.notna(naive_val) else "",
                    "actual": "", "abs_pct_err": "", "naive_abs_pct_err": "",
                })
    return rows


def settle(log: pd.DataFrame, metrics: pd.DataFrame) -> pd.DataFrame:
    """Fill in `actual` and errors for any forecast whose target day is known."""
    if log.empty:
        return log

    actual_lookup = {}
    for _, r in metrics.iterrows():
        day = str(pd.to_datetime(r["snapshot_date"]).date())
        for level in LEVELS:
            for series in SERIES:
                col = f"{series}_{level}"
                if col in metrics.columns and pd.notna(r[col]):
                    actual_lookup[(day, level, series)] = float(r[col])

    log = log.copy()
    for c in ("actual", "abs_pct_err", "naive_abs_pct_err"):
        if c not in log.columns:
            log[c] = ""
    log["actual"] = pd.to_numeric(log["actual"], errors="coerce")

    unsettled = log["actual"].isna()
    n_settled = 0
    for i in log.index[unsettled]:
        key = (str(log.at[i, "target_date"]), log.at[i, "level"], log.at[i, "series"])
        actual = actual_lookup.get(key)
        if actual is None:
            continue
        log.at[i, "actual"] = actual
        if actual != 0:
            pred = pd.to_numeric(log.at[i, "predicted"], errors="coerce")
            if pd.notna(pred):
                log.at[i, "abs_pct_err"] = round(abs((actual - pred) / actual) * 100, 4)
            naive = pd.to_numeric(log.at[i, "naive"], errors="coerce")
            if pd.notna(naive):
                log.at[i, "naive_abs_pct_err"] = round(abs((actual - naive) / actual) * 100, 4)
        n_settled += 1

    if n_settled:
        print(f"  settled {n_settled} previously-open forecast(s)", flush=True)
    return log


def run():
    metrics_path = os.path.join(AGG_DIR, "daily_metrics.csv")
    if not os.path.exists(metrics_path):
        print(f"{metrics_path} not found. Run metrics.py first.", file=sys.stderr)
        return 1
    metrics = pd.read_csv(metrics_path)

    blocks = {}
    for lvl in LEVELS:
        p = os.path.join(AGG_DIR, f"features_{lvl}.csv")
        if not os.path.exists(p):
            print(f"{p} not found. Run features.py first.", file=sys.stderr)
            return 1
        blocks[lvl] = pd.read_csv(p)

    run_date = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

    print("Scoring forward...", flush=True)
    new_rows = score_forward(blocks, run_date)
    print(f"  produced {len(new_rows)} forecast(s)", flush=True)

    log = load_log()
    if new_rows:
        fresh = pd.DataFrame(new_rows)
        if not log.empty:
            # One forecast per (origin, level, series, horizon); re-runs replace.
            key = ["origin_date", "level", "series", "horizon"]
            merged = log.merge(fresh[key].drop_duplicates(), on=key,
                               how="left", indicator=True)
            log = merged[merged["_merge"] == "left_only"].drop(columns=["_merge"])
        log = pd.concat([log, fresh], ignore_index=True)

    print("Settling matured forecasts...", flush=True)
    log = settle(log, metrics)

    log = log.sort_values(["target_date", "level", "series", "horizon"])
    log = log[LOG_FIELDS].reset_index(drop=True)
    os.makedirs(AGG_DIR, exist_ok=True)
    log.to_csv(LOG_PATH, index=False)

    settled = log[pd.to_numeric(log["actual"], errors="coerce").notna()]
    open_fc = len(log) - len(settled)

    print("=" * 62)
    print(f"  forecasts logged  : {len(log)}")
    print(f"  settled (scored)  : {len(settled)}")
    print(f"  open (awaiting)   : {open_fc}")
    if len(settled):
        err = pd.to_numeric(settled["abs_pct_err"], errors="coerce").dropna()
        nerr = pd.to_numeric(settled["naive_abs_pct_err"], errors="coerce").dropna()
        if len(err):
            print(f"  live MAPE         : {err.mean():.3f}%")
        if len(nerr):
            print(f"  live naive MAPE   : {nerr.mean():.3f}%")
    print(f"  log               : {LOG_PATH}")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(run())
