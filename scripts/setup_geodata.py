"""
setup_geodata.py
================
Downloads the MaxMind GeoLite2 City and ASN databases into geodata/.

The databases are NOT redistributable under MaxMind's GeoLite2 licence, so
they are gitignored and fetched at runtime instead. A free licence key is
required: https://www.maxmind.com/en/geolite2/signup

The key is never written to disk or baked into a file. It is read from the
MAXMIND_LICENSE_KEY environment variable (how CI supplies it, as a repository
secret), or prompted for without echo when run interactively.

Usage:
    python setup_geodata.py
    MAXMIND_LICENSE_KEY=... python setup_geodata.py
"""

import getpass
import io
import os
import sys
import tarfile
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
GEO_DIR = os.path.join(ROOT, "geodata")

EDITIONS = {
    "GeoLite2-City": "GeoLite2-City.mmdb",
    "GeoLite2-ASN": "GeoLite2-ASN.mmdb",
}
BASE = "https://download.maxmind.com/app/geoip_download"


def get_key() -> str:
    key = os.environ.get("MAXMIND_LICENSE_KEY", "").strip()
    if key:
        return key
    if not sys.stdin.isatty():
        print("MAXMIND_LICENSE_KEY is not set and no terminal is available.",
              file=sys.stderr)
        sys.exit(1)
    return getpass.getpass("MaxMind licence key (not echoed): ").strip()


def download(edition: str, out_name: str, key: str):
    params = urllib.parse.urlencode({
        "edition_id": edition, "license_key": key, "suffix": "tar.gz",
    })
    url = f"{BASE}?{params}"
    print(f"  {edition} ...", end=" ", flush=True)

    req = urllib.request.Request(url)
    req.add_header("User-Agent", "eth-decentralization-dashboard")
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            payload = resp.read()
    except Exception as exc:
        # Never echo the URL back -- it carries the licence key.
        print(f"FAILED ({type(exc).__name__}). Check the licence key.")
        return False

    os.makedirs(GEO_DIR, exist_ok=True)
    extracted = False
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
        for member in tar.getmembers():
            if member.name.endswith(".mmdb"):
                src = tar.extractfile(member)
                if src is None:
                    continue
                dest = os.path.join(GEO_DIR, out_name)
                with open(dest, "wb") as fh:
                    fh.write(src.read())
                extracted = True
                print(f"OK ({os.path.getsize(dest)/1e6:.1f} MB)")
                break
    if not extracted:
        print("FAILED (no .mmdb inside the archive)")
    return extracted


def main():
    key = get_key()
    if not key:
        print("No licence key given.", file=sys.stderr)
        return 1

    print("Downloading GeoLite2 databases:")
    ok = all(download(ed, name, key) for ed, name in EDITIONS.items())

    if ok:
        import datetime as dt
        try:
            import maxminddb
            for name in EDITIONS.values():
                db = maxminddb.open_database(os.path.join(GEO_DIR, name))
                built = dt.datetime.utcfromtimestamp(db.metadata().build_epoch)
                print(f"  {name}: built {built.date()}")
                db.close()
        except ImportError:
            pass
        print(f"\nReady in {GEO_DIR}")
        print("Reminder: these files must never be committed (see .gitignore).")
        return 0

    print("\nOne or more downloads failed.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
