"""
train.py
========
Trains one PyCaret model per (level, series, horizon) -- 36 in total:

    3 levels (country, asn, provider)
  x 4 series (hhi, entropy, gini, nakamoto)
  x 3 horizons (h = 1, 7, 30)

Each model sees the 16 predictors of its own level (4 series x 4 lags at
1, 7, 14 and 30 days). Only the current collection regime is fitted -- see
the REGIME BOUNDARY note in features.py.
PyCaret's compare_models sweeps its default catalogue of ~20 regressors
under expanding-window time-series cross-validation and keeps the best by
MAPE. No exogenous inputs.

For every cell the script records:
  * the winning algorithm and its holdout MAPE
  * the naive carry-forward MAPE (predict Y_{t+h} with Y_t)
  * skill = (naive - model) / naive, the fraction of naive error removed.
    Negative skill means the model is worse than doing nothing, which is a
    real and reportable outcome at short horizons.

The chosen model is then refitted on train+holdout so that live forecasts
use every observation available.

Outputs:
    models/<level>_<series>_h<h>.pkl
    data/agg/model_results.csv
    data/agg/holdout_predictions.csv

Usage:
    python train.py                 # all 36
    python train.py --level asn     # one level
    python train.py --horizon 1     # one horizon
"""

import argparse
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

HOLDOUT_FRACTION = 0.20
CV_FOLDS_MAX = 5
SESSION_ID = 42
MIN_TRAIN_ROWS = 60


def predictor_names(level: str) -> list:
    return [f"{s}_{level}_lag{k}" for s in SERIES for k in LAG_KS]


def compute_mape(actual, predicted) -> float:
    actual = np.asarray(actual, dtype=float)
    predicted = np.asarray(predicted, dtype=float)
    mask = actual != 0
    if not mask.any():
        return float("nan")
    return float(np.mean(np.abs((actual[mask] - predicted[mask]) / actual[mask])) * 100)


def chronological_split(df: pd.DataFrame, frac: float = HOLDOUT_FRACTION):
    n = len(df)
    n_holdout = max(1, int(round(n * frac)))
    return (df.iloc[: n - n_holdout].reset_index(drop=True),
            df.iloc[n - n_holdout:].reset_index(drop=True))


def train_cell(level: str, series: str, h: int, block: pd.DataFrame):
    from pycaret.regression import (setup, compare_models, predict_model,
                                    finalize_model, save_model, pull)

    preds_cols = predictor_names(level)
    label = f"y_{series}_{level}_h{h}"
    naive_col = f"{series}_{level}"          # Y_t -- the carry-forward forecast

    needed = preds_cols + [label, naive_col, "snapshot_date"]
    data = block.dropna(subset=preds_cols + [label, naive_col])[needed]
    data = data.reset_index(drop=True)

    if len(data) < MIN_TRAIN_ROWS:
        return None, {"status": "skipped_insufficient_rows", "n_rows": len(data)}

    train_df, holdout_df = chronological_split(data)
    fold_n = max(2, min(CV_FOLDS_MAX, len(train_df) // 4))

    setup(
        data=train_df[preds_cols + [label]],
        target=label,
        session_id=SESSION_ID,
        fold_strategy="timeseries",
        fold=fold_n,
        data_split_shuffle=False,
        fold_shuffle=False,
        train_size=0.8,
        verbose=False,
        html=False,
        n_jobs=1,
    )
    best = compare_models(sort="MAPE", n_select=1, verbose=False)

    # compare_models leaves its leaderboard in pull(); the display name lives in
    # the "Model" column, with the estimator abbreviation as the index.
    algo_name = None
    try:
        lb = pull()
        if lb is not None and len(lb):
            if "Model" in lb.columns:
                algo_name = str(lb.iloc[0]["Model"])
            else:
                algo_name = str(lb.index[0])
    except Exception:
        pass
    if not algo_name:
        algo_name = type(best).__name__

    scored = predict_model(best, data=holdout_df[preds_cols + [label]])
    pred_col = next(c for c in scored.columns
                    if c.lower() in ("prediction_label", "label"))

    actual = holdout_df[label].values
    model_pred = scored[pred_col].values
    naive_pred = holdout_df[naive_col].values

    mape_model = compute_mape(actual, model_pred)
    mape_naive = compute_mape(actual, naive_pred)
    skill = ((mape_naive - mape_model) / mape_naive * 100.0
             if mape_naive and not np.isnan(mape_naive) else float("nan"))

    # Refit on train+holdout so live forecasts use everything available.
    final = finalize_model(best)
    os.makedirs(MODELS_DIR, exist_ok=True)
    stem = os.path.join(MODELS_DIR, f"{level}_{series}_h{h}")
    save_model(final, stem, verbose=False)

    holdout_rows = pd.DataFrame({
        "level": level, "series": series, "horizon": h,
        "snapshot_date": holdout_df["snapshot_date"].values,
        "actual": actual, "predicted": model_pred, "naive": naive_pred,
    })

    info = {
        "status": "ok",
        "algorithm": algo_name,
        "n_rows": len(data),
        "n_train": len(train_df),
        "n_holdout": len(holdout_df),
        "mape": round(mape_model, 4),
        "mape_naive": round(mape_naive, 4),
        "skill_pct": round(skill, 2),
        "holdout_start": str(pd.to_datetime(holdout_df["snapshot_date"].iloc[0]).date()),
        "holdout_end": str(pd.to_datetime(holdout_df["snapshot_date"].iloc[-1]).date()),
    }
    return holdout_rows, info


def run():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--level", choices=LEVELS)
    ap.add_argument("--series", choices=SERIES)
    ap.add_argument("--horizon", type=int, choices=HORIZONS)
    args = ap.parse_args()

    levels = [args.level] if args.level else LEVELS
    series_list = [args.series] if args.series else SERIES
    horizons = [args.horizon] if args.horizon else HORIZONS

    blocks = {}
    for lvl in levels:
        path = os.path.join(AGG_DIR, f"features_{lvl}.csv")
        if not os.path.exists(path):
            print(f"{path} not found. Run features.py first.", file=sys.stderr)
            return 1
        blocks[lvl] = pd.read_csv(path)

    results, holdouts = [], []
    total = len(levels) * len(series_list) * len(horizons)
    n = 0
    started = dt.datetime.now()

    for lvl in levels:
        for s in series_list:
            for h in horizons:
                n += 1
                print(f"[{n}/{total}] {lvl}/{s}/h={h} ...", flush=True)
                try:
                    rows, info = train_cell(lvl, s, h, blocks[lvl])
                except Exception as exc:
                    print(f"    FAILED: {exc}", flush=True)
                    info = {"status": f"error: {type(exc).__name__}: {exc}"}
                    rows = None

                rec = {"level": lvl, "series": s, "horizon": h}
                rec.update(info)
                results.append(rec)
                if rows is not None:
                    holdouts.append(rows)

                if info.get("status") == "ok":
                    print(f"    {info['algorithm']}  MAPE {info['mape']}%  "
                          f"naive {info['mape_naive']}%  skill {info['skill_pct']}%",
                          flush=True)

    os.makedirs(AGG_DIR, exist_ok=True)
    res_df = pd.DataFrame(results)
    res_df["trained_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    res_path = os.path.join(AGG_DIR, "model_results.csv")

    if os.path.exists(res_path) and total < 36:
        old = pd.read_csv(res_path)
        key = ["level", "series", "horizon"]
        old = old.merge(res_df[key], on=key, how="left", indicator=True)
        old = old[old["_merge"] == "left_only"].drop(columns=["_merge"])
        res_df = pd.concat([old, res_df], ignore_index=True)
    res_df = res_df.sort_values(["level", "series", "horizon"]).reset_index(drop=True)
    res_df.to_csv(res_path, index=False)

    if holdouts:
        hdf = pd.concat(holdouts, ignore_index=True)
        hpath = os.path.join(AGG_DIR, "holdout_predictions.csv")
        if os.path.exists(hpath) and total < 36:
            old = pd.read_csv(hpath)
            key = ["level", "series", "horizon"]
            old = old.merge(hdf[key].drop_duplicates(), on=key, how="left", indicator=True)
            old = old[old["_merge"] == "left_only"].drop(columns=["_merge"])
            hdf = pd.concat([old, hdf], ignore_index=True)
        hdf.to_csv(hpath, index=False)

    elapsed = (dt.datetime.now() - started).total_seconds()
    ok = res_df[res_df["status"] == "ok"] if "status" in res_df else res_df
    print("=" * 62)
    print(f"  trained {len(ok)}/{len(res_df)} cells in {elapsed/60:.1f} min")
    if len(ok):
        print(f"  mean MAPE  : {ok['mape'].mean():.3f}%")
        print(f"  beat naive : {(ok['skill_pct'] > 0).sum()}/{len(ok)} cells")
    print(f"  results    : {res_path}")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(run())
