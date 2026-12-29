"""
features.py
===========
Builds the forecasting feature matrix -- one block per infrastructure level.

Design (fixed; changing it invalidates every trained model):

  PREDICTORS: 16 per level = 4 series x 4 lags
      series : hhi, entropy, gini, nakamoto   (that level's own metrics)
      lags k : 1, 7, 14, 30 days

    All four targets at a level share the same 16 predictors, so a model for
    HHI also sees that level's entropy, Gini and Nakamoto history. There are
    NO exogenous inputs -- no ETH price, no volatility, no jurisdictional
    risk weights. The network is forecast from its own history only.

  TARGETS: Y_{t+h} for h in 1, 7, 30, for each of the 4 series.

  Row t holds lags observed up to and including day t and the target at
  t+h, so a row is only usable once day t+h has been observed.

  REGIME BOUNDARY. On 2026-08-20 the upstream project changed what goes
  into the published node list, not merely how long it is: the same 1,000
  nodes now resolve to roughly 30% more distinct operators, and HHI fell
  about 30% at ASN and operator level overnight. That is a change in the
  measuring instrument, not in the network. Training across it anchors a
  model to levels that no longer exist -- when we tried, 31 of 36 cells
  lost to naive carry-forward, because naive absorbs a level shift for
  free. Only days from REGIME_START onward are used for modelling. The
  full history is still computed and displayed; it is just not fitted.

Outputs one CSV per level:
    data/agg/features_country.csv
    data/agg/features_asn.csv
    data/agg/features_provider.csv

Usage:
    python features.py
"""

import os
import sys

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
AGG_DIR = os.path.join(ROOT, "data", "agg")
METRICS_PATH = os.path.join(AGG_DIR, "daily_metrics.csv")

LEVELS = ["country", "asn", "provider"]

# First day of the current collection regime. Everything before this is
# displayed but never modelled. See the note above.
REGIME_START = "2026-08-20"
SERIES = ["hhi", "entropy", "gini", "nakamoto"]
LAG_KS = [1, 7, 14, 30]
HORIZONS = [1, 7, 30]

N_PREDICTORS = len(SERIES) * len(LAG_KS)   # 16


def predictor_names(level: str) -> list:
    return [f"{s}_{level}_lag{k}" for s in SERIES for k in LAG_KS]


def target_name(series: str, level: str, h: int) -> str:
    return f"y_{series}_{level}_h{h}"


def build_level(df: pd.DataFrame, level: str) -> pd.DataFrame:
    """
    df must be sorted by snapshot_date with one row per day.

    Gaps matter: shift(k) counts ROWS, not days. The series is reindexed to a
    continuous daily calendar first so that a missing day produces NaN lags
    rather than silently pulling a value from k rows earlier.
    """
    out = pd.DataFrame({"snapshot_date": df["snapshot_date"]})

    for s in SERIES:
        col = f"{s}_{level}"
        if col not in df.columns:
            raise KeyError(f"{col} missing from daily_metrics.csv")
        out[col] = df[col].astype(float)

    for s in SERIES:
        for k in LAG_KS:
            out[f"{s}_{level}_lag{k}"] = out[f"{s}_{level}"].shift(k)

    for s in SERIES:
        for h in HORIZONS:
            out[target_name(s, level, h)] = out[f"{s}_{level}"].shift(-h)

    return out


def run():
    if not os.path.exists(METRICS_PATH):
        print(f"{METRICS_PATH} not found. Run metrics.py first.", file=sys.stderr)
        return 1

    metrics = pd.read_csv(METRICS_PATH)
    metrics["snapshot_date"] = pd.to_datetime(metrics["snapshot_date"])
    metrics = metrics.sort_values("snapshot_date").reset_index(drop=True)

    n_all = len(metrics)
    metrics = metrics[metrics["snapshot_date"] >= pd.Timestamp(REGIME_START)]
    metrics = metrics.reset_index(drop=True)
    if metrics.empty:
        print(f"No days at or after REGIME_START {REGIME_START}.", file=sys.stderr)
        return 1

    # Reindex onto a gap-free daily calendar so lags are true day offsets.
    full_index = pd.date_range(metrics["snapshot_date"].min(),
                               metrics["snapshot_date"].max(), freq="D")
    n_missing = len(full_index) - len(metrics)
    metrics = (metrics.set_index("snapshot_date")
                      .reindex(full_index)
                      .rename_axis("snapshot_date")
                      .reset_index())

    print("=" * 62)
    print("  FEATURE MATRICES")
    print("=" * 62)
    print(f"  regime start  : {REGIME_START} "
          f"({n_all - len(full_index) if n_all > len(full_index) else n_all} earlier "
          f"days displayed but not modelled)")
    print(f"  calendar span : {full_index[0].date()} -> {full_index[-1].date()} "
          f"({len(full_index)} days)")
    print(f"  missing days  : {n_missing}")
    print(f"  predictors    : {N_PREDICTORS} per level "
          f"({len(SERIES)} series x {len(LAG_KS)} lags)")
    print(f"  horizons      : {HORIZONS}")
    print()

    for level in LEVELS:
        block = build_level(metrics, level)
        path = os.path.join(AGG_DIR, f"features_{level}.csv")
        block.to_csv(path, index=False)

        preds = predictor_names(level)
        print(f"  --- {level} ---")
        for h in HORIZONS:
            tgts = [target_name(s, level, h) for s in SERIES]
            usable = block.dropna(subset=preds + tgts)
            print(f"     h={h:<3} usable training rows: {len(usable)}")
        print(f"     saved: {path}")

    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(run())
