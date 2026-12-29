"""
extract_nodes.py
================
Extracts daily Ethereum discovery-node snapshots from the
ethereum/discv4-dns-lists repository.

For each UTC calendar day, the LAST commit of that day touching
all.mainnet.ethdisco.net/nodes.json is taken as that day's snapshot. Each
node's ENR (EIP-778) is base64url-decoded and RLP-parsed to recover its
IPv4 address and TCP port.

A FIXED node cap is applied to every day (default 1000). The cap is applied
after sorting by node id; node ids are hashes, so this is a deterministic
pseudo-random subsample and is therefore comparable across days. The cap
must never vary across the series or the concentration metrics computed
downstream become incomparable over time.

The pre-cap node count is recorded separately in the manifest -- it is the
only honest measure of network size, since the capped row count just
reports the cap.

No third-party dependencies: RLP and base64url are decoded with stdlib only.

COMPLETED DAYS ONLY. A day's snapshot is its LAST commit, which does not
exist until the UTC day is over: upstream commits several times a day (for
example 03:38, 09:38, 15:38, 21:38). Taking "today" would record a morning
commit as if it were the day's final state, and nothing would ever replace
it. So the current UTC day is never extracted unless --include-today is
given, and --catch-up re-extracts any day that was captured before it ended.

Usage:
    python extract_nodes.py --all                 # full backfill
    python extract_nodes.py --date 2026-12-27     # one day
    python extract_nodes.py --latest              # most recent COMPLETED day
    python extract_nodes.py --catch-up            # every completed day since
                                                  # the last one collected, plus
                                                  # repair of early captures
    python extract_nodes.py --all --skip-existing # resume a backfill
"""

import argparse
import base64
import csv
import datetime as dt
import json
import ipaddress
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
CACHE_REPO = os.path.join(ROOT, ".cache", "discv4.git")
RAW_DIR = os.path.join(ROOT, "data", "raw")
MANIFEST_PATH = os.path.join(ROOT, "data", "manifest.csv")

UPSTREAM = "https://github.com/ethereum/discv4-dns-lists"
NODES_PATH = "all.mainnet.ethdisco.net/nodes.json"
BRANCH = "master"

# Fixed for the whole series. Changing this invalidates every metric
# already computed -- a full re-extract is required if it ever changes.
NODE_CAP = 1000

DEFAULT_TCP_PORT = 30303


# --------------------------------------------------------------------------
# RLP (Recursive Length Prefix) decoding -- Ethereum's serialisation format.
# Implemented here so the extractor has no third-party dependencies.
# --------------------------------------------------------------------------

def rlp_decode_at(buf: bytes, pos: int):
    """Decode one RLP item starting at pos. Returns (item, next_pos)."""
    if pos >= len(buf):
        raise ValueError("truncated RLP")
    prefix = buf[pos]

    if prefix <= 0x7F:                       # single byte, itself
        return buf[pos:pos + 1], pos + 1

    if prefix <= 0xB7:                       # short string
        length = prefix - 0x80
        start = pos + 1
        return buf[start:start + length], start + length

    if prefix <= 0xBF:                       # long string
        len_of_len = prefix - 0xB7
        start = pos + 1
        length = int.from_bytes(buf[start:start + len_of_len], "big")
        start += len_of_len
        return buf[start:start + length], start + length

    if prefix <= 0xF7:                       # short list
        length = prefix - 0xC0
        start, end = pos + 1, pos + 1 + length
        items, cur = [], start
        while cur < end:
            item, cur = rlp_decode_at(buf, cur)
            items.append(item)
        return items, end

    # long list
    len_of_len = prefix - 0xF7
    start = pos + 1
    length = int.from_bytes(buf[start:start + len_of_len], "big")
    start += len_of_len
    end = start + length
    items, cur = [], start
    while cur < end:
        item, cur = rlp_decode_at(buf, cur)
        items.append(item)
    return items, end


def b64url_decode(s: str) -> bytes:
    """base64url with padding restored."""
    s = s.strip()
    pad = (-len(s)) % 4
    return base64.urlsafe_b64decode(s + "=" * pad)


def parse_enr(record: str):
    """
    Decode an ENR text record into {key: value_bytes}.

    ENR content is an RLP list: [signature, seq, k1, v1, k2, v2, ...].
    Returns None if the record cannot be decoded.
    """
    if not record:
        return None
    if record.startswith("enr:"):
        record = record[4:]
    try:
        raw = b64url_decode(record)
        items, _ = rlp_decode_at(raw, 0)
    except Exception:
        return None
    if not isinstance(items, list) or len(items) < 2:
        return None

    kv = {}
    # pairs start after signature and seq
    for i in range(2, len(items) - 1, 2):
        key, val = items[i], items[i + 1]
        if isinstance(key, (bytes, bytearray)):
            kv[bytes(key)] = val
    return kv


def enr_to_endpoint(record: str):
    """
    Returns (ip_str, tcp_port) for a public IPv4 node, else None.

    Filters, in order: decode failure, no IPv4 'ip' key, malformed length,
    non-public address (private/loopback/link-local/reserved).
    """
    kv = parse_enr(record)
    if kv is None:
        return None

    ip_bytes = kv.get(b"ip")
    if not isinstance(ip_bytes, (bytes, bytearray)) or len(ip_bytes) != 4:
        return None

    try:
        addr = ipaddress.IPv4Address(bytes(ip_bytes))
    except Exception:
        return None
    if not addr.is_global:
        return None

    port_bytes = kv.get(b"tcp")
    if isinstance(port_bytes, (bytes, bytearray)) and len(port_bytes) > 0:
        port = int.from_bytes(bytes(port_bytes), "big")
    else:
        port = DEFAULT_TCP_PORT
    if not (0 < port < 65536):
        port = DEFAULT_TCP_PORT

    return str(addr), port


# --------------------------------------------------------------------------
# Git access
# --------------------------------------------------------------------------

def run_git(args, binary=False):
    result = subprocess.run(
        ["git", "--git-dir", CACHE_REPO] + args,
        capture_output=True, check=True,
    )
    return result.stdout if binary else result.stdout.decode("utf-8", "replace")


def ensure_repo():
    if os.path.isdir(CACHE_REPO):
        return
    os.makedirs(os.path.dirname(CACHE_REPO), exist_ok=True)
    print(f"Cloning {UPSTREAM} (one-off, this is large)...", flush=True)
    subprocess.run(
        ["git", "clone", "--bare", "--single-branch", "--branch", BRANCH,
         UPSTREAM, CACHE_REPO],
        check=True,
    )


def update_repo():
    print("Fetching latest commits...", flush=True)
    run_git(["fetch", "origin", f"{BRANCH}:{BRANCH}", "--force"])


def commits_by_day() -> dict:
    """
    Map UTC date -> sha of the LAST commit that day touching nodes.json.

    git log is newest-first, so the first sha seen for a date is that date's
    final commit; later (older) shas for the same date are ignored.
    """
    out = run_git(["log", "--format=%H %ct", BRANCH, "--", NODES_PATH])
    chosen = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) != 2:
            continue
        sha, ts = parts[0], int(parts[1])
        day = dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")
        if day not in chosen:
            chosen[day] = sha
    return chosen




# --------------------------------------------------------------------------
# HTTPS access (no clone needed)
#
# The daily job only ever needs one snapshot, so cloning a multi-gigabyte
# history for it would be absurd. This path asks the GitHub API for the last
# commit of a given UTC day and fetches that blob over HTTPS. It is also a
# usable fallback for backfill when disk is tight, at the cost of two
# requests per day and GitHub's rate limit (60/hour unauthenticated, 5000
# with GITHUB_TOKEN set).
# --------------------------------------------------------------------------

API_COMMITS = "https://api.github.com/repos/ethereum/discv4-dns-lists/commits"
RAW_BASE = "https://raw.githubusercontent.com/ethereum/discv4-dns-lists"


def _http_get(url: str, accept: str = "application/vnd.github+json"):
    import urllib.request
    req = urllib.request.Request(url)
    req.add_header("Accept", accept)
    # A generic client name: never identify the user to a third party.
    req.add_header("User-Agent", "eth-decentralization-dashboard")
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=60) as resp:
        return resp.read()


def api_sha_for_day(day: str):
    """Last commit touching nodes.json on `day` (UTC), or None."""
    url = (f"{API_COMMITS}?path={NODES_PATH}"
           f"&until={day}T23:59:59Z&per_page=1")
    try:
        data = json.loads(_http_get(url).decode("utf-8"))
    except Exception as exc:
        print(f"  {day}: API error ({exc})", flush=True)
        return None
    if not isinstance(data, list) or not data:
        return None
    commit = data[0]
    committed = commit.get("commit", {}).get("committer", {}).get("date", "")
    if not committed.startswith(day):
        return None          # nothing was committed that day
    return commit.get("sha")


def api_latest_day():
    """The most recent day that has a snapshot, plus its sha."""
    try:
        data = json.loads(_http_get(f"{API_COMMITS}?path={NODES_PATH}&per_page=1")
                          .decode("utf-8"))
    except Exception as exc:
        print(f"API error: {exc}", file=sys.stderr)
        return None, None
    if not isinstance(data, list) or not data:
        return None, None
    commit = data[0]
    committed = commit["commit"]["committer"]["date"]
    return committed[:10], commit["sha"]


def api_blob(sha: str) -> bytes:
    return _http_get(f"{RAW_BASE}/{sha}/{NODES_PATH}", accept="application/json")


# --------------------------------------------------------------------------
# Extraction
# --------------------------------------------------------------------------

def extract_day(day: str, sha: str, cap: int, blob: bytes = None):
    """
    Returns (rows, nodes_before_cap, n_total_records, n_decode_fail,
             n_no_ipv4, n_non_public).
    """
    try:
        if blob is None:
            blob = run_git(["show", f"{sha}:{NODES_PATH}"], binary=True)
        payload = json.loads(blob.decode("utf-8", "replace"))
    except Exception as exc:
        print(f"  {day}: cannot read snapshot ({exc})", flush=True)
        return None

    if not isinstance(payload, dict):
        print(f"  {day}: unexpected JSON shape", flush=True)
        return None

    n_total = len(payload)
    n_decode_fail = n_no_ipv4 = n_non_public = 0
    seen = set()
    rows = []

    for node_id, info in payload.items():
        record = (info or {}).get("record") if isinstance(info, dict) else None
        kv = parse_enr(record) if record else None
        if kv is None:
            n_decode_fail += 1
            continue

        ip_bytes = kv.get(b"ip")
        if not isinstance(ip_bytes, (bytes, bytearray)) or len(ip_bytes) != 4:
            n_no_ipv4 += 1
            continue

        endpoint = enr_to_endpoint(record)
        if endpoint is None:
            n_non_public += 1
            continue

        ip, port = endpoint
        key = (node_id, ip, port)
        if key in seen:
            continue
        seen.add(key)
        rows.append((node_id, ip, port))

    nodes_before_cap = len(rows)

    # Deterministic subsample: sort by node id (a hash), keep first `cap`.
    rows.sort(key=lambda r: r[0])
    if cap and cap > 0:
        rows = rows[:cap]

    return (rows, nodes_before_cap, n_total, n_decode_fail, n_no_ipv4,
            n_non_public)


def write_day(day: str, rows):
    os.makedirs(RAW_DIR, exist_ok=True)
    path = os.path.join(RAW_DIR, f"{day}.csv")
    tmp = path + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["node_id", "ip", "tcp_port", "snapshot_date"])
        for node_id, ip, port in rows:
            writer.writerow([node_id, ip, port, day])
    os.replace(tmp, path)
    return path


MANIFEST_FIELDS = [
    "snapshot_date", "commit_sha", "nodes_written", "nodes_before_cap",
    "cap", "records_in_file", "decode_failures", "no_ipv4", "non_public",
    "extracted_at",
]


def load_manifest() -> dict:
    if not os.path.exists(MANIFEST_PATH):
        return {}
    with open(MANIFEST_PATH, newline="", encoding="utf-8") as fh:
        return {r["snapshot_date"]: r for r in csv.DictReader(fh)}


def save_manifest(manifest: dict):
    os.makedirs(os.path.dirname(MANIFEST_PATH), exist_ok=True)
    tmp = MANIFEST_PATH + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=MANIFEST_FIELDS)
        writer.writeheader()
        for day in sorted(manifest):
            writer.writerow(manifest[day])
    os.replace(tmp, MANIFEST_PATH)


def utc_today() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")


def captured_early(row: dict) -> bool:
    """True if the manifest row was extracted before its UTC day had ended,
    so the commit it used may not have been that day's last."""
    return str(row.get("extracted_at", ""))[:10] <= str(row.get("snapshot_date", ""))


def catch_up_days(manifest: dict, yesterday: str) -> list:
    """Completed days after the newest collected one, plus early captures."""
    days = set()
    if manifest:
        start = dt.date.fromisoformat(max(manifest)) + dt.timedelta(days=1)
        end = dt.date.fromisoformat(yesterday)
        while start <= end:
            days.add(start.isoformat())
            start += dt.timedelta(days=1)
    days |= {d for d, r in manifest.items() if d <= yesterday and captured_early(r)}
    return sorted(days)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    group = ap.add_mutually_exclusive_group(required=True)
    group.add_argument("--all", action="store_true", help="every available day")
    group.add_argument("--latest", action="store_true",
                       help="most recent completed day only")
    group.add_argument("--catch-up", action="store_true",
                       help="every completed day after the newest one collected, "
                            "plus any day captured before it ended")
    group.add_argument("--date", help="a single UTC day, YYYY-MM-DD")
    ap.add_argument("--start-date", help="lower bound for --all")
    ap.add_argument("--end-date", help="upper bound for --all")
    ap.add_argument("--cap", type=int, default=NODE_CAP,
                    help=f"fixed node cap per day (default {NODE_CAP})")
    ap.add_argument("--skip-existing", action="store_true",
                    help="leave days already written untouched")
    ap.add_argument("--include-today", action="store_true",
                    help="also extract the current UTC day (its last commit may "
                         "not exist yet; for testing only)")
    ap.add_argument("--no-fetch", action="store_true",
                    help="do not contact the remote (use the cached clone as-is)")
    ap.add_argument("--source", choices=["clone", "api"], default="clone",
                    help="clone = local bare mirror (fast for bulk backfill); "
                         "api = fetch over HTTPS, no multi-GB clone (use this "
                         "in CI for the daily run)")
    args = ap.parse_args()

    if args.cap != NODE_CAP:
        print(f"WARNING: cap={args.cap} differs from the series cap {NODE_CAP}. "
              f"Mixing caps makes metrics incomparable across days.", flush=True)

    use_api = args.source == "api"
    today = utc_today()
    yesterday = (dt.date.fromisoformat(today) - dt.timedelta(days=1)).isoformat()
    last_allowed = today if args.include_today else yesterday
    manifest = load_manifest()

    if args.catch_up:
        if not manifest:
            print("--catch-up needs an existing manifest; run --all first.",
                  file=sys.stderr)
            return 1
        catch = catch_up_days(manifest, last_allowed)
        print(f"Catch-up: {len(catch)} day(s) "
              f"({', '.join(catch[:6])}{' ...' if len(catch) > 6 else ''})", flush=True)
        if not catch:
            print("Nothing to do: every completed day is already collected.")
            return 0

    if use_api:
        day_to_sha = {}
        if args.catch_up:
            days = catch
        elif args.latest:
            days = [last_allowed]
            print(f"Latest completed day: {last_allowed}", flush=True)
        elif args.date:
            sha = api_sha_for_day(args.date)
            if not sha:
                print(f"No snapshot for {args.date}", file=sys.stderr)
                return 1
            days = [args.date]
            day_to_sha[args.date] = sha
        else:
            if not (args.start_date and args.end_date):
                print("--all with --source api needs --start-date and --end-date",
                      file=sys.stderr)
                return 1
            start = dt.date.fromisoformat(args.start_date)
            end = dt.date.fromisoformat(args.end_date)
            days = [(start + dt.timedelta(days=i)).isoformat()
                    for i in range((end - start).days + 1)]
            print(f"Resolving {len(days)} day(s) via the GitHub API...", flush=True)
    else:
        ensure_repo()
        if not args.no_fetch:
            update_repo()

        day_to_sha = commits_by_day()
        if not day_to_sha:
            print("No commits found for " + NODES_PATH, file=sys.stderr)
            return 1

        all_days = sorted(d for d in day_to_sha if d <= last_allowed)
        print(f"Snapshots available: {len(all_days)} completed days "
              f"({all_days[0]} -> {all_days[-1]})", flush=True)

        if args.catch_up:
            days = [d for d in catch if d in day_to_sha]
        elif args.latest:
            days = [all_days[-1]]
        elif args.date:
            if args.date not in day_to_sha:
                print(f"No snapshot for {args.date}", file=sys.stderr)
                return 1
            days = [args.date]
        else:
            days = all_days
            if args.start_date:
                days = [d for d in days if d >= args.start_date]
            if args.end_date:
                days = [d for d in days if d <= args.end_date]

    if args.date and args.date > last_allowed:
        print(f"{args.date} has not ended yet (UTC); its last commit may not exist. "
              f"Use --include-today to force it.", file=sys.stderr)
        return 1
    days = [d for d in days if d <= last_allowed]

    written = skipped = failed = 0

    for i, day in enumerate(days, 1):
        out_path = os.path.join(RAW_DIR, f"{day}.csv")
        if args.skip_existing and os.path.exists(out_path) and day in manifest:
            skipped += 1
            continue

        blob = None
        sha = day_to_sha.get(day)
        if use_api:
            if sha is None:
                sha = api_sha_for_day(day)
                if sha is None:
                    failed += 1
                    continue
                day_to_sha[day] = sha
            try:
                blob = api_blob(sha)
            except Exception as exc:
                print(f"  {day}: blob fetch failed ({exc})", flush=True)
                failed += 1
                continue

        result = extract_day(day, sha, args.cap, blob=blob)
        if result is None:
            failed += 1
            continue

        rows, before_cap, n_total, n_fail, n_noip, n_nonpub = result
        write_day(day, rows)
        manifest[day] = {
            "snapshot_date": day,
            "commit_sha": sha,
            "nodes_written": len(rows),
            "nodes_before_cap": before_cap,
            "cap": args.cap,
            "records_in_file": n_total,
            "decode_failures": n_fail,
            "no_ipv4": n_noip,
            "non_public": n_nonpub,
            "extracted_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        written += 1

        if written % 50 == 0 or len(days) <= 10:
            print(f"  [{i}/{len(days)}] {day}: {len(rows)} rows "
                  f"(pre-cap {before_cap}, file had {n_total})", flush=True)
        if written % 100 == 0:
            save_manifest(manifest)

    save_manifest(manifest)
    print("=" * 62)
    print(f"  written {written} | skipped {skipped} | failed {failed}")
    print(f"  raw CSVs  : {RAW_DIR}")
    print(f"  manifest  : {MANIFEST_PATH}")
    print("=" * 62)
    return 0


if __name__ == "__main__":
    sys.exit(main())
