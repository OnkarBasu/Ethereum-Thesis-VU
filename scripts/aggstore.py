"""
aggstore.py
===========
Storage for the large per-day count tables, partitioned by year.

    data/agg/counts_asn/2020.csv
    data/agg/counts_asn/2021.csv
    ...

Why: the daily job rewrites these tables, and as single files they are tens
of MB each (counts_provider alone was 26 MB). Every daily commit would then
add a new multi-MB version to the repository's history. Split by year, a
daily run changes only the current year's file; past years are written back
byte-for-byte identical, so git records no change for them at all.

Readers see one table, exactly as before. A legacy single-file table
(data/agg/counts_asn.csv) is still read if no partitions exist yet, and is
removed the first time the table is written in partitioned form.
"""

import csv
import glob
import io
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
AGG_DIR = os.path.join(ROOT, "data", "agg")


def table_dir(name: str) -> str:
    return os.path.join(AGG_DIR, name)


def legacy_path(name: str) -> str:
    return os.path.join(AGG_DIR, f"{name}.csv")


def partition_paths(name: str) -> list:
    return sorted(glob.glob(os.path.join(table_dir(name), "[0-9][0-9][0-9][0-9].csv")))


def exists(name: str) -> bool:
    return bool(partition_paths(name)) or os.path.exists(legacy_path(name))


def source_paths(name: str) -> list:
    """Files holding the table, oldest year first."""
    parts = partition_paths(name)
    if parts:
        return parts
    legacy = legacy_path(name)
    return [legacy] if os.path.exists(legacy) else []


def iter_rows(name: str):
    """Yield every row of the table as a dict, oldest year first."""
    for path in source_paths(name):
        with open(path, newline="", encoding="utf-8") as fh:
            yield from csv.DictReader(fh)


def load_rows(name: str, fields: list) -> list:
    return [{k: r.get(k, "") for k in fields} for r in iter_rows(name)]


def read_df(name: str, required: bool = True):
    """The whole table as one pandas DataFrame (None if absent and optional)."""
    import pandas as pd
    paths = source_paths(name)
    if not paths:
        if required:
            raise FileNotFoundError(
                f"{table_dir(name)} not found. Run enrich.py first.")
        return None
    frames = [pd.read_csv(p) for p in paths]
    return pd.concat(frames, ignore_index=True) if len(frames) > 1 else frames[0]


def _render(fields: list, rows: list) -> bytes:
    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=fields, lineterminator="\r\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8")


def write_rows(name: str, fields: list, rows: list):
    """
    Write the table split by the year of snapshot_date. Rows must already be
    in their final order. A year file whose content is unchanged is not
    rewritten, so its bytes and timestamp stay as they were.
    """
    by_year = {}
    for r in rows:
        by_year.setdefault(str(r["snapshot_date"])[:4], []).append(r)

    d = table_dir(name)
    os.makedirs(d, exist_ok=True)
    written = set()
    for year, year_rows in by_year.items():
        path = os.path.join(d, f"{year}.csv")
        data = _render(fields, year_rows)
        written.add(path)
        if os.path.exists(path):
            with open(path, "rb") as fh:
                if fh.read() == data:
                    continue
        tmp = path + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)

    # A year that no longer has rows (only possible after a manual purge).
    for path in partition_paths(name):
        if path not in written:
            os.remove(path)

    legacy = legacy_path(name)
    if os.path.exists(legacy):
        os.remove(legacy)
