# Ethereum Network Decentralization Dashboard

A self-updating dashboard tracking how concentrated Ethereum's discovery
network is, at three infrastructure levels, with daily forecasts.

Live site: _set this once GitHub Pages is enabled_

This project is **independent of the thesis pipeline** in the parent
repository. It uses its own collection window, its own node cap and its own
feature design, and its numbers are not expected to match the thesis's.

---

## What the dashboard shows

In page order, most important first:

| Section | What it answers |
|---|---|
| **At a glance** | How many companies / countries together hold 50% of nodes, the largest single company and country share, and the size of the upstream list today. |
| **Concentration metrics today** | HHI, entropy, Gini and Nakamoto at each level, with 30-day change and sparkline. |
| **What the models expect next** | The live forecast: predicted value at +1 / +7 / +30 days against today's observed value, at all three levels, with a one-line verdict per level and an automatic "mostly reversion" warning. |
| **Who holds the network** | Top 5 countries, ASNs and organisations; share by company (top 5 vs everyone else) and by hosting type. |
| **Where the nodes are** | World map shaded by country share, with the top-10 table beside it. |
| **Country x operator** | Heatmap of each operator's share of each country's nodes. |
| **How it is changing** | Weekly share of today's top 5 countries and companies over the full history; upstream list size against the 1,000-node cap. |
| **Metric history** | Each metric over time per level, plus Lorenz curves for the latest day. |
| **Forecasts** | Holdout table (MAPE vs naive, skill, provisional tag) and 1/7/30-day forecast charts with a shaded error band. |
| **Drift** | Live accuracy, PSI, entity churn, collection provenance. |

Every chart has a hover layer and a table view or legend, and the whole page
works in light and dark mode.

## What it measures

Four metrics, each computed daily at the country, ASN and operator level:

| Metric | Range | Reading |
|---|---|---|
| **HHI** | 1/n to 1 | Sum of squared shares. Higher = more concentrated. |
| **Shannon entropy** | 0 to log2(n) | Diversity in bits. Higher = more spread out. |
| **Gini** | 0 to ~1 | Inequality of the count distribution. |
| **Nakamoto coefficient** | 1 upward | How many entities together exceed 50%. Lower = easier to capture. |

## Where the data comes from

One snapshot per UTC day, taken from the **last commit of that day** to
`all.mainnet.ethdisco.net/nodes.json` in
[`ethereum/discv4-dns-lists`](https://github.com/ethereum/discv4-dns-lists).

Each node's ENR ([EIP-778](https://eips.ethereum.org/EIPS/eip-778)) is
base64url-decoded and RLP-parsed to recover its IPv4 address and TCP port.
Nodes that fail to decode, carry no IPv4 address, or sit on a non-public
address are dropped, as are duplicate `(node id, ip, port)` triples.

### Two things about the data that shape everything else

**1. A fixed cap, for comparability.** Upstream publishes a fixed-size list,
and that size changed: 3,000 records per day until 2026-08-15, 1,000 from
2026-08-25. Concentration metrics depend on how many nodes are observed, so
this project applies **one cap of 1,000 nodes to every day** of the history.
The cap is applied after sorting by node id; node ids are hashes, so it is a
deterministic pseudo-random subsample, consistent day to day. The uncapped
count is kept as `nodes_before_cap`, the only honest measure of list size.

Validated against the thesis's 3,000-node series over 336 shared days: HHI
correlates 0.95-0.99, entropy 0.95-0.99, ASN and operator Gini 0.99. Sample
HHI sits slightly high and entropy slightly low, exactly as sampling theory
predicts, and the bias is constant because n is constant.

One exception worth knowing: **country-level Gini correlates only 0.41**. It
is driven by the tail of one- and two-node countries, which a 1,000-node
sample truncates erratically. The dashboard flags it as lower-confidence.

**2. A regime break on 2026-08-20 -- and the cap does NOT fix it.**

The cap equalises sample *size*. It does not equalise sample *composition*,
and upstream changed the composition too. Comparing full list to full list:

| | nodes | distinct operators | HHI (ASN) |
|---|---|---|---|
| Before, full list | 3,000 | 308-367 | 0.086-0.100 |
| Before, our 1,000 sample | 1,000 | 159-187 | 0.092-0.109 |
| **After, full list** | **1,000** | **211-232** | **0.061-0.078** |

A smaller sample should show *higher* HHI and *fewer* operators. The newer
list does the opposite -- the same 1,000 nodes resolve to ~30% more distinct
operators. That is a change in the measuring instrument, not in the network.
HHI fell ~30% and the Nakamoto coefficient rose 52-65% overnight.

So **modelling never crosses that boundary**. `features.REGIME_START` pins it
at 2026-08-20; earlier days are computed, published and charted, but not
fitted. Training across it was tried and 31 of 36 cells lost to naive
carry-forward, because naive absorbs a level shift for free while a fitted
model stays anchored to levels that no longer exist.

## Forecasting

PyCaret's `compare_models` sweeps ~20 regressors per cell under
expanding-window time-series cross-validation and keeps the best by MAPE.

* **16 predictors per level** = that level's 4 metrics x lags {1, 7, 14, 30}.
  The tiers are short because the modelled window starts at the regime break;
  a 90-day lag would leave too few rows to fit.
* **No exogenous inputs.** No ETH price, no volatility, no jurisdictional
  risk weights. The network is forecast from its own history alone.
* **3 horizons**: 1, 7 and 30 days ahead.
* 3 levels x 4 metrics x 3 horizons = **36 models**.

Every cell is reported against a **naive carry-forward baseline** (predict
`Y_{t+h}` with `Y_t`). Skill is the share of naive error removed; where it is
negative the model is beaten by assuming nothing changes, and the dashboard
says so rather than hiding it.

### How a forecast is qualified on the page

Three guards stop a prediction from being read as more than it is.

* **Error band.** The shaded ribbon and the tooltip range are the 80th
  percentile of that cell's own absolute percentage error on its holdout days
  -- not a confidence interval. The 80th percentile is used rather than the
  mean (MAPE) because a band should cover most days, not the average day.
* **Provisional tag.** A cell is tagged provisional when its holdout is
  shorter than two horizon lengths. Forecasts made `h` days out from
  consecutive origins share nearly all of their input, so overlapping points
  carry far less independent evidence than their count suggests. At present
  this flags every `h = 30` cell (14 holdout days) and nothing else; the tag
  clears itself as the holdout grows.
* **Reversion check.** Each verdict card compares today's observed value with
  the median of the last 90 days. If the majority of the predicted moves head
  back toward that median, the card says "mostly reversion" and names how
  unusual today was. This matters: on 2026-12-28 the ASN and operator levels
  sat at the 3rd-8th percentile for concentration, so every model predicted a
  rise, and reporting that as a concentrating trend would have been wrong.

A move is only called material -- bold arrow, and counted in the verdict --
when it is larger than that cell's own error band. Smaller moves are shown in
grey, because the holdout cannot distinguish them from noise.

## Drift

The dashboard separates four things that all get called "drift":

| Panel | Question |
|---|---|
| **Live accuracy vs holdout** | Do production forecasts still match holdout performance? |
| **PSI** | Have the input distributions moved? (<0.1 stable, >0.25 major) |
| **Entity churn** | Which ASNs and operators arrived or left this week? |
| **Provenance** | Is a metric jump a network change or a GeoLite2 rebuild? |

The live-accuracy panel is what makes the "live" claim real: `forecast.py`
logs every forecast with the date it refers to, then settles it against the
actual value once that day arrives.

## Privacy

IP addresses are personal data under GDPR.

* `enrich.py` is the privacy boundary. It reads IPs from `data/raw/`, looks
  them up, and writes **aggregate entity counts only**.
* `data/raw/` and `geodata/` are gitignored and never committed.
* Both CI workflows fail the build if an IP-shaped string appears anywhere in
  publishable output.
* The published site contains no IPs, no per-node records and no map pins.

GeoLite2 databases are not redistributable, so they are downloaded at runtime
from a `MAXMIND_LICENSE_KEY` repository secret.

---

## Setup

```bash
pip install -r requirements.txt

# Free key: https://www.maxmind.com/en/geolite2/signup
python scripts/setup_geodata.py
```

### Backfill the full history

```bash
# One-off bare clone (~9 GB) for bulk extraction
python scripts/extract_nodes.py --all

python scripts/enrich.py   --all
python scripts/metrics.py
python scripts/features.py
python scripts/train.py            # 36 PyCaret sweeps; slow
python scripts/forecast.py
python scripts/export.py
```

### Daily increment (what CI runs)

A day's snapshot is the **last** commit of that UTC day, and that commit does
not exist until the day is over (upstream commits several times a day). So
the pipeline only ever collects completed days: `--catch-up` takes every
completed day after the newest one in `data/manifest.csv`, and re-takes any
day that was captured before it ended. `enrich.py --skip-existing` treats a
day as done only if it was enriched from the commit the manifest records, so
a re-taken day is re-enriched automatically. The newest day on the dashboard
is therefore always yesterday (UTC) or earlier.

No clone needed -- the API path fetches a single blob:

```bash
python scripts/extract_nodes.py --catch-up --source api
python scripts/enrich.py --all --skip-existing
python scripts/metrics.py && python scripts/features.py
python scripts/forecast.py && python scripts/export.py
```

### Preview the site

```bash
python -m http.server -d docs 8000
```

## Pipeline

```
extract_nodes.py   upstream -> data/raw/YYYY-MM-DD.csv        (IPs; gitignored)
      |
enrich.py          MaxMind lookup -> data/agg/counts_*/YYYY.csv  <-- IPs stop here
      |
metrics.py         -> data/agg/daily_metrics.csv
      |
features.py        -> data/agg/features_<level>.csv           (16 predictors)
      |
train.py           -> models/*.pkl + model_results.csv        (weekly)
forecast.py        -> forecast_log.csv                        (daily, + settlement)
export.py          -> docs/data/*.json
```

The five count tables (`counts_country`, `counts_asn`, `counts_provider`,
`counts_category`, `counts_country_org`) are stored **one file per year**
through `scripts/aggstore.py`. As single files they were up to 26 MB each, and
the daily commit would have added a fresh copy to the repository history every
day. Split by year, a daily run changes only the current year's file; earlier
years are left byte-for-byte untouched, so git records nothing for them.

`docs/data/world.json` is the map geometry (Natural Earth 1:50m, public
domain, Equal Earth projection, 41 KB). It is built once by
`scripts/build_world.py` and committed; the daily pipeline never touches it.

## Deploying

1. Push to a **new** repository -- not one that has ever contained raw data.
2. Add `MAXMIND_LICENSE_KEY` under Settings -> Secrets -> Actions.
3. Settings -> Pages -> Source: **GitHub Actions**.
4. Run **Daily update** manually once, then **Weekly retrain**.

GitHub disables scheduled workflows after 60 days of repository inactivity;
the daily commit keeps them alive.

## Limitations

* The published list is a sample of the discovery network, not a census.
* Node counts reflect reachable discovery records -- not validators, not stake.
  A large operator share is a hosting-concentration finding, not a consensus one.
* Geolocation is MaxMind's best guess; VPN and anycast addresses mislocate.
* Provider categories come from keyword matching on AS organisation names, so
  the "unknown" bucket is real and is shown rather than redistributed.
* Calendar coverage is ~94% over the full history -- upstream did not commit
  every single day. The modelled window since the regime break has no gaps.
* The modelled window is short (it began on 2026-08-20) and grows by a day at
  a time. Holdout figures at h=30 rest on few observations; treat them as
  provisional and watch the live-accuracy panel, which is the real test.
