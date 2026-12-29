"""
enrich.py
=========
Turns raw per-node snapshots into per-day ENTITY COUNTS.

This script is the privacy boundary of the project. IP addresses are read
from data/raw/ (which is never committed) and are discarded immediately
after lookup. Everything written here is an aggregate count per entity per
day -- no IPs, no per-node rows, no city-level pins. Nothing downstream of
this script can reconstruct an individual node's address, so the published
dashboard is safe to make public.

Outputs (count tables are split by year, see aggstore.py):
    data/agg/counts_country/YYYY.csv   snapshot_date, entity, label, count
    data/agg/counts_asn/YYYY.csv       snapshot_date, entity, label, count
    data/agg/counts_provider/YYYY.csv  snapshot_date, entity, label, count
    data/agg/counts_category/YYYY.csv  snapshot_date, entity, label, count
    data/agg/counts_country_org/YYYY.csv  joint country x organisation counts
                                  (every pair, for the heatmap)
    data/agg/daily_summary.csv    coverage + provenance per day

Usage:
    python enrich.py --all
    python enrich.py --date 2026-12-27
    python enrich.py --all --skip-existing
"""

import argparse
import csv
import datetime as dt
import glob
import os
import sys

try:
    import maxminddb
except ImportError:
    print("maxminddb is required:  pip install maxminddb", file=sys.stderr)
    raise

import aggstore

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RAW_DIR = os.path.join(ROOT, "data", "raw")
AGG_DIR = os.path.join(ROOT, "data", "agg")
GEO_DIR = os.path.join(ROOT, "geodata")

CITY_DB = os.path.join(GEO_DIR, "GeoLite2-City.mmdb")
ASN_DB = os.path.join(GEO_DIR, "GeoLite2-ASN.mmdb")

LEVELS = ["country", "asn", "provider", "category"]

# The country x organisation heatmap needs JOINT counts, which the marginal
# per-level tables cannot provide. Every pair is kept: truncating to the
# largest pairs per day made a country's total look smaller than it is and
# inflated each operator's share of it.
JOINT_TOP_PAIRS = None

PROVIDER_KEYWORDS = {
    "cloud": [
        "amazon", "aws", "google", "microsoft", "azure",
        "alibaba", "oracle cloud", "ibm cloud", "tencent",
        "huawei cloud", "salesforce", "rackspace",
    ],
    "datacenter": [
        "hetzner", "ovh", "leaseweb", "contabo", "netcup",
        "vultr", "digitalocean", "linode", "akamai",
        "scaleway", "choopa", "serverius", "m247",
        "datacamp", "shock hosting", "softlayer",
        "sakura", "ucloud", "packet", "equinix",
        "zayo", "cogent", "lumen", "hurricane electric",
        "psychz", "frantech", "quadranet", "tzulo",
        "path network", "nexeon", "incapsula", "fastly",
        "cloudflare", "hosting", "datacenter", "data center",
        "colocation", "colo", "server", "vps", "dedicated",
    ],
    "isp": [
        "comcast", "verizon", "deutsche telekom", "dt ag",
        "bt group", "korea telecom", "kt corp", "vodafone",
        "at&t", "orange", "telefonica", "shaw", "rogers",
        "telus", "telia", "turk telekom", "rostelecom",
        "bsnl", "reliance", "charter", "spectrum",
        "cox communications", "centurylink", "t-mobile",
        "swisscom", "proximus", "kpn", "telenet",
        "unity media", "virgin media", "sky broadband",
        "bell canada", "ntt", "softbank", "kddi",
        "singtel", "celcom", "maxis", "digi telecom",
        "internet service", "broadband", "telecom",
        "telecommunications", "cable", "fiber",
    ],
    "university": [
        "university", "universite", "universidad",
        "universitat", "universidade", "college",
        "institute", "research", "academy", "cern",
        "mit ", "stanford", "education", "academic",
        "polytechnic", "escola",
    ],
}
PROVIDER_ORDER = ["cloud", "datacenter", "isp", "university"]


def classify_provider(asn_org: str) -> str:
    if not asn_org:
        return "unknown"
    low = asn_org.lower()
    for category in PROVIDER_ORDER:
        for keyword in PROVIDER_KEYWORDS[category]:
            if keyword in low:
                return category
    return "unknown"


class GeoLookup:
    """Caches lookups -- the same IPs recur across consecutive days."""

    def __init__(self, city_path: str, asn_path: str):
        for p in (city_path, asn_path):
            if not os.path.exists(p):
                raise FileNotFoundError(
                    f"{p} not found. Run setup_geodata.py (needs a MaxMind licence key)."
                )
        self.city = maxminddb.open_database(city_path)
        self.asn = maxminddb.open_database(asn_path)
        self._cache = {}

    @property
    def builds(self):
        return (
            dt.datetime.utcfromtimestamp(self.city.metadata().build_epoch).strftime("%Y-%m-%d"),
            dt.datetime.utcfromtimestamp(self.asn.metadata().build_epoch).strftime("%Y-%m-%d"),
        )

    def lookup(self, ip: str):
        """Returns (country_iso, country_name, asn, asn_org). Never raises."""
        hit = self._cache.get(ip)
        if hit is not None:
            return hit

        country_iso = country_name = asn = asn_org = ""
        try:
            rec = self.city.get(ip)
            if rec:
                c = rec.get("country") or rec.get("registered_country") or {}
                country_iso = c.get("iso_code") or ""
                country_name = (c.get("names") or {}).get("en") or ""
        except Exception:
            pass
        try:
            rec = self.asn.get(ip)
            if rec:
                num = rec.get("autonomous_system_number")
                if num:
                    asn = f"AS{num}"
                asn_org = rec.get("autonomous_system_organization") or ""
        except Exception:
            pass

        hit = (country_iso, country_name, asn, asn_org)
        self._cache[ip] = hit
        return hit

    def close(self):
        self.city.close()
        self.asn.close()


def enrich_day(path: str, geo: GeoLookup):
    """
    Reads one raw day file and returns per-level Counter-like dicts plus
    coverage statistics. IPs are not retained.
    """
    counts = {lvl: {} for lvl in LEVELS}
    labels = {lvl: {} for lvl in LEVELS}
    joint = {}
    n_rows = n_country = n_asn = 0

    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            ip = (row.get("ip") or "").strip()
            if not ip:
                continue
            n_rows += 1
            country_iso, country_name, asn, asn_org = geo.lookup(ip)

            if country_iso:
                n_country += 1
                counts["country"][country_iso] = counts["country"].get(country_iso, 0) + 1
                labels["country"][country_iso] = country_name or country_iso
            if asn:
                n_asn += 1
                counts["asn"][asn] = counts["asn"].get(asn, 0) + 1
                labels["asn"][asn] = asn_org or asn
            if asn_org:
                counts["provider"][asn_org] = counts["provider"].get(asn_org, 0) + 1
                labels["provider"][asn_org] = asn_org

            if country_iso and asn_org:
                key = (country_iso, asn_org)
                joint[key] = joint.get(key, 0) + 1

            cat = classify_provider(asn_org)
            counts["category"][cat] = counts["category"].get(cat, 0) + 1
            labels["category"][cat] = cat

    stats = {
        "nodes": n_rows,
        "pct_country_resolved": round(100.0 * n_country / n_rows, 2) if n_rows else 0.0,
        "pct_asn_resolved": round(100.0 * n_asn / n_rows, 2) if n_rows else 0.0,
    }
    top_joint = sorted(joint.items(), key=lambda kv: (-kv[1], kv[0]))
    if JOINT_TOP_PAIRS:
        top_joint = top_joint[:JOINT_TOP_PAIRS]
    return counts, labels, stats, top_joint


# --------------------------------------------------------------------------
# Incremental CSV stores, keyed by snapshot_date
# --------------------------------------------------------------------------

COUNT_FIELDS = ["snapshot_date", "entity", "label", "count"]
JOINT_FIELDS = ["snapshot_date", "country", "org", "count"]
JOINT_TABLE = "counts_country_org"
SUMMARY_FIELDS = [
    "snapshot_date", "nodes", "nodes_before_cap", "cap",
    "n_countries", "n_asns", "n_providers",
    "pct_country_resolved", "pct_asn_resolved",
    "maxmind_city_build", "maxmind_asn_build", "enriched_at", "commit_sha",
]


def counts_table(level: str) -> str:
    return f"counts_{level}"


def load_existing_dates(path: str) -> set:
    if not os.path.exists(path):
        return set()
    with open(path, newline="", encoding="utf-8") as fh:
        return {r["snapshot_date"] for r in csv.DictReader(fh)}


def load_rows(path: str, fields: list) -> list:
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as fh:
        return [{k: r.get(k, "") for k in fields} for r in csv.DictReader(fh)]


def write_rows(path: str, fields: list, rows: list):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    os.replace(tmp, path)


def load_manifest() -> dict:
    p = os.path.join(ROOT, "data", "manifest.csv")
    if not os.path.exists(p):
        return {}
    with open(p, newline="", encoding="utf-8") as fh:
        return {r["snapshot_date"]: r for r in csv.DictReader(fh)}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--all", action="store_true")
    g.add_argument("--date")
    g.add_argument("--latest", action="store_true")
    ap.add_argument("--skip-existing", action="store_true")
    args = ap.parse_args()

    raw_files = sorted(glob.glob(os.path.join(RAW_DIR, "*.csv")))
    if not raw_files:
        # data/raw is gitignored, so a CI checkout always starts with it empty
        # and extract_nodes.py only writes days that are genuinely new. On any
        # day when upstream has published nothing since the last run -- which
        # is ordinary, not exceptional -- there is simply nothing to enrich,
        # and the rest of the pipeline must still run off the committed
        # aggregates. Failing here turned a quiet day into a red build and
        # blocked the deploy.
        #
        # A store that has never been built is a different matter: that means
        # the backfill never ran, and continuing would publish an empty site.
        if all(aggstore.exists(counts_table(lvl)) for lvl in LEVELS):
            print(f"No new raw snapshots in {RAW_DIR}; the aggregate store is "
                  f"already populated, so there is nothing to enrich.")
            return 0
        print(f"No raw snapshots in {RAW_DIR} and no aggregate store to fall "
              f"back on. Run extract_nodes.py first.", file=sys.stderr)
        return 1

    if args.date:
        raw_files = [f for f in raw_files
                     if os.path.basename(f)[:-4] == args.date]
        if not raw_files:
            print(f"No raw snapshot for {args.date}", file=sys.stderr)
            return 1
    elif args.latest:
        raw_files = raw_files[-1:]

    geo = GeoLookup(CITY_DB, ASN_DB)
    city_build, asn_build = geo.builds
    print(f"MaxMind builds: city={city_build} asn={asn_build}", flush=True)

    manifest = load_manifest()

    # Load current stores, indexed so a re-run replaces a day cleanly.
    stores = {lvl: aggstore.load_rows(counts_table(lvl), COUNT_FIELDS) for lvl in LEVELS}
    joint_store = aggstore.load_rows(JOINT_TABLE, JOINT_FIELDS)
    summary = load_rows(os.path.join(AGG_DIR, "daily_summary.csv"), SUMMARY_FIELDS)
    # A day counts as done only if it was enriched from the commit the
    # manifest now records. When extract_nodes.py repairs a day that was
    # captured before it ended, the sha changes and the day is redone.
    done = {r["snapshot_date"] for r in summary
            if r.get("commit_sha")
            and r["commit_sha"] == manifest.get(r["snapshot_date"], {}).get("commit_sha")}

    targets = []
    for f in raw_files:
        day = os.path.basename(f)[:-4]
        if args.skip_existing and day in done:
            continue
        targets.append((day, f))

    if not targets:
        print("Nothing to do (all days already enriched).")
        geo.close()
        return 0

    print(f"Enriching {len(targets)} day(s)...", flush=True)
    touched = {day for day, _ in targets}

    # Drop the days being rebuilt, then append fresh rows.
    for lvl in LEVELS:
        stores[lvl] = [r for r in stores[lvl] if r["snapshot_date"] not in touched]
    summary = [r for r in summary if r["snapshot_date"] not in touched]
    joint_store = [r for r in joint_store if r["snapshot_date"] not in touched]

    for i, (day, path) in enumerate(targets, 1):
        counts, labels, stats, top_joint = enrich_day(path, geo)
        for (country, org), n in top_joint:
            joint_store.append({"snapshot_date": day, "country": country,
                                "org": org, "count": n})

        for lvl in LEVELS:
            for entity, n in sorted(counts[lvl].items(), key=lambda kv: (-kv[1], kv[0])):
                stores[lvl].append({
                    "snapshot_date": day,
                    "entity": entity,
                    "label": labels[lvl].get(entity, entity),
                    "count": n,
                })

        man = manifest.get(day, {})
        summary.append({
            "snapshot_date": day,
            "nodes": stats["nodes"],
            "nodes_before_cap": man.get("nodes_before_cap", ""),
            "cap": man.get("cap", ""),
            "n_countries": len(counts["country"]),
            "n_asns": len(counts["asn"]),
            "n_providers": len(counts["provider"]),
            "pct_country_resolved": stats["pct_country_resolved"],
            "pct_asn_resolved": stats["pct_asn_resolved"],
            "maxmind_city_build": city_build,
            "maxmind_asn_build": asn_build,
            "enriched_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "commit_sha": man.get("commit_sha", ""),
        })

        if i % 100 == 0 or len(targets) <= 5:
            print(f"  [{i}/{len(targets)}] {day}: {stats['nodes']} nodes, "
                  f"{len(counts['country'])} countries, {len(counts['asn'])} ASNs, "
                  f"{len(counts['provider'])} providers", flush=True)

    geo.close()

    for lvl in LEVELS:
        stores[lvl].sort(key=lambda r: (r["snapshot_date"], -int(r["count"]), r["entity"]))
        aggstore.write_rows(counts_table(lvl), COUNT_FIELDS, stores[lvl])
    summary.sort(key=lambda r: r["snapshot_date"])
    write_rows(os.path.join(AGG_DIR, "daily_summary.csv"), SUMMARY_FIELDS, summary)
    joint_store.sort(key=lambda r: (r["snapshot_date"], -int(r["count"]),
                                    r["country"], r["org"]))
    aggstore.write_rows(JOINT_TABLE, JOINT_FIELDS, joint_store)

    print("=" * 62)
    print(f"  days enriched : {len(targets)}")
    print(f"  total days    : {len(summary)}")
    for lvl in LEVELS:
        print(f"  counts_{lvl:<9}: {len(stores[lvl]):>8} rows")
    print(f"  country_org    : {len(joint_store):>8} rows")
    print(f"  NOTE: no IP addresses are written by this script.")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
