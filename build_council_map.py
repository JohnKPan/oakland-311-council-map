"""Build Council_map/index.html: Oakland 311 illegal-dumping tickets by council district.

Usage:
    python build_council_map.py            # use cached 311 data if < 12 h old
    python build_council_map.py --refresh  # force a fresh download

Steps:
  1. Download council district polygons (OakGIS, 2022 redistricting) -> data/council_districts.geojson
  2. Download every 311 ticket whose description is an "Illegal Dumping" type, plus the extra
     request types in OTHER_DESCRIPTIONS -> .cache/tickets.csv
  3. Assign each ticket to a district (point in polygon, 2022 boundaries)
  4. Pack tickets into compact typed arrays (gzip + base64) and inject them into template.html
"""

from __future__ import annotations

import argparse
import base64
import csv
import datetime as dt
import gzip
import io
import json
import math
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import requests
import shapely
from shapely.geometry import shape

HERE = Path(__file__).resolve().parent
CACHE = HERE / ".cache"
DATA = HERE / "data"
TEMPLATE = HERE / "template.html"
OUT = HERE / "index.html"

SOCRATA = "https://data.oaklandca.gov/resource/quth-gb8e.csv"
DATASET_PAGE = "https://data.oaklandca.gov/Infrastructure/Service-requests-received-by-the-Oakland-Call-Cent/quth-gb8e"
DISTRICTS_URL = (
    "https://services.arcgis.com/9tC74aDHuml0x5Yz/arcgis/rest/services/"
    "CouncilDistrict_2022_Revised/FeatureServer/0/query?where=1%3D1&outFields=*&outSR=4326&f=geojson"
)
WATER_URL = (
    "https://tigerweb.geo.census.gov/arcgis/rest/services/TIGERweb/Hydro/MapServer/1/query"
    "?geometry=-122.36,37.69,-122.11,37.89&geometryType=esriGeometryEnvelope&inSR=4326"
    "&spatialRel=esriSpatialRelIntersects&outFields=NAME&outSR=4326&f=geojson"
)
DISTRICTS_PAGE ="https://oakland-oakgis.opendata.arcgis.com/datasets/city-of-oakland-council-districts"
UA = {"User-Agent": "oakland-council-dumping-map/1.0"}

# Local equirectangular projection centred on Oakland (metres). Distortion is < 0.1% across the city,
# so a 250 m hex is 250 m everywhere on the map.
LAT0, LON0 = 37.80, -122.22
KX = 111_320.0 * math.cos(math.radians(LAT0))
KY = 110_574.0
EPOCH = dt.date(2013, 1, 1)

# Ticket types (index = code stored per ticket): (label, group, shown by default)
TYPES = [
    ("Debris & appliances", "dumping", True),
    ("Mattress / box spring", "dumping", True),
    ("Green waste", "dumping", True),
    ("Other dumping", "dumping", True),
    ("Abandoned vehicle", "other", False),
    ("Overflowing litter can", "other", False),
    ("Homeless encampment", "other", False),
    ("Broken litter can", "other", False),
    ("Green bag pick-up", "other", False),
]
# Non-dumping 311 request types to include, matched on the exact description (any request category)
OTHER_DESCRIPTIONS = {
    "Parking - Abandoned Vehicle": 4,
    "Parking - Abandoned Vehicle - Burned": 4,
    "Oakland Police - Abandoned Auto": 4,
    "Litter - Street Litter Container - Overflowing/Mis": 5,
    "Homeless Encampment": 6,
    "Litter - Street Litter Container - Broken": 7,
    "Litter - Green Bag Pickup": 8,
}


def type_code(desc: str) -> int:
    if desc in OTHER_DESCRIPTIONS:
        return OTHER_DESCRIPTIONS[desc]
    d = desc.lower()
    if "debris" in d:
        return 0
    if "mattress" in d:
        return 1
    if "green waste" in d:
        return 2
    # "Illegal Dumping (report from SeeClickFix)" (2013-2017 intake records) and the rarer dumping
    # descriptions all count as "Other dumping"
    return 3


def log(msg: str) -> None:
    print(msg, flush=True)


def get(url: str, params: dict | None = None, tries: int = 4) -> requests.Response:
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=UA, timeout=180)
            r.raise_for_status()
            return r
        except requests.RequestException as e:
            if i == tries - 1:
                raise
            log(f"  retry after error: {e}")
            time.sleep(3 * (i + 1))
    raise RuntimeError("unreachable")


def fetch_districts() -> dict:
    DATA.mkdir(exist_ok=True)
    path = DATA / "council_districts.geojson"
    try:
        gj = get(DISTRICTS_URL).json()
        if len(gj.get("features", [])) != 7:
            raise ValueError(f"expected 7 districts, got {len(gj.get('features', []))}")
        path.write_text(json.dumps(gj), encoding="utf-8")
        log("districts: downloaded 7 polygons")
    except Exception as e:  # fall back to the committed copy
        if not path.exists():
            raise
        log(f"districts: download failed ({e}); using {path.name}")
        gj = json.loads(path.read_text(encoding="utf-8"))
    return gj


def fetch_water():
    """Census TIGER area-water polygons around Oakland, so 'per sq mi' uses land area: the district
    polygons include a lot of bay (District 3 and 7 especially)."""
    path = DATA / "bay_water.geojson"
    try:
        gj = get(WATER_URL).json()
        if not gj.get("features"):
            raise ValueError("no water features returned")
        path.write_text(json.dumps(gj), encoding="utf-8")
        log(f"water: downloaded {len(gj['features'])} polygons")
    except Exception as e:
        if not path.exists():
            raise
        log(f"water: download failed ({e}); using {path.name}")
        gj = json.loads(path.read_text(encoding="utf-8"))
    return shapely.union_all([shape(f["geometry"]).buffer(0) for f in gj["features"]])


def fetch_tickets(refresh: bool) -> Path:
    CACHE.mkdir(exist_ok=True)
    path = CACHE / "tickets.csv"
    if path.exists() and not refresh and time.time() - path.stat().st_mtime < 12 * 3600:
        log(f"311: using cache {path.name}")
        return path
    quoted = ",".join("'" + d.replace("'", "''") + "'" for d in OTHER_DESCRIPTIONS)
    where = f"upper(description) like '%ILLEGAL DUMPING%' OR description in ({quoted})"
    page, offset, rows = 50_000, 0, []
    header = None
    while True:
        r = get(SOCRATA, {
            "$select": "requestid,datetimeinit,srx,sry,description",
            "$where": where,
            "$order": "requestid",
            "$limit": page,
            "$offset": offset,
        })
        reader = csv.reader(io.StringIO(r.text))
        h = next(reader)
        header = header or h
        chunk = list(reader)
        rows.extend(chunk)
        log(f"311: {len(rows):,} rows")
        if len(chunk) < page:
            break
        offset += page
    tmp = path.with_suffix(".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    tmp.replace(path)
    return path


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--refresh", action="store_true", help="re-download 311 data even if cached")
    args = ap.parse_args()

    gj = fetch_districts()
    feats = sorted(gj["features"], key=lambda f: int(f["properties"]["NAME"]))
    polys = [shape(f["geometry"]) for f in feats]
    water = fetch_water()

    csv_path = fetch_tickets(args.refresh)
    with csv_path.open(encoding="utf-8") as f:
        rd = csv.DictReader(f)
        recs = list(rd)
    total = len(recs)

    seen = set()
    days, lons, lats, types, rids = [], [], [], [], []
    no_loc = dupes = bad_date = 0
    for r in recs:
        rid = r["requestid"]
        if rid in seen:
            dupes += 1
            continue
        seen.add(rid)
        desc = r["description"]
        if desc not in OTHER_DESCRIPTIONS and "illegal dumping" not in desc.lower():
            continue  # a type no longer in the list (e.g. from an older cache)
        try:
            d = dt.date.fromisoformat(r["datetimeinit"][:10])
        except ValueError:
            bad_date += 1
            continue
        try:
            lon, lat = float(r["srx"]), float(r["sry"])
        except ValueError:
            no_loc += 1
            continue
        if not (37.68 < lat < 37.90 and -122.38 < lon < -122.10):
            no_loc += 1
            continue
        days.append((d - EPOCH).days)
        lons.append(lon)
        lats.append(lat)
        types.append(type_code(desc))
        rids.append(int(rid))

    lon = np.array(lons)
    lat = np.array(lats)
    day = np.array(days, dtype=np.int32)
    typ = np.array(types, dtype=np.uint8)
    rid = np.array(rids, dtype=np.int64)
    if day.min() < 0 or day.max() > 65535:
        sys.exit("day index out of uint16 range")

    # District assignment: inside a polygon, else nearest district within 150 m (snapped to a shoreline
    # or edge street), else 0 = outside city districts.
    dist = np.zeros(len(lon), dtype=np.uint8)
    for i, p in enumerate(polys):
        dist[shapely.contains_xy(p, lon, lat) & (dist == 0)] = i + 1
    x = (lon - LON0) * KX
    y = (lat - LAT0) * KY
    proj = [shapely.transform(p, lambda c: np.column_stack(((c[:, 0] - LON0) * KX, (c[:, 1] - LAT0) * KY))) for p in polys]
    out_idx = np.nonzero(dist == 0)[0]
    if len(out_idx):
        pts = shapely.points(x[out_idx], y[out_idx])
        dmat = np.stack([shapely.distance(p, pts) for p in proj])
        nearest = dmat.argmin(axis=0)
        ok = dmat.min(axis=0) <= 150
        dist[out_idx[ok]] = nearest[ok] + 1
    outside = int((dist == 0).sum())

    order = np.argsort(day, kind="stable")
    day, x, y, typ, dist, rid = day[order], x[order], y[order], typ[order], dist[order], rid[order]
    # request IDs rise roughly with time, so store them as differences from the previous ticket
    rid_delta = np.diff(rid, prepend=0)
    if np.abs(rid_delta).max() >= 2**31:
        sys.exit("request id delta out of int32 range")
    xi = np.round(x).astype("<i2")
    yi = np.round(y).astype("<i2")

    blob = b"".join([
        rid_delta.astype("<i4").tobytes(),
        day.astype("<u2").tobytes(),
        xi.tobytes(),
        yi.tobytes(),
        typ.tobytes(),
        dist.tobytes(),
    ])
    b64 = base64.b64encode(gzip.compress(blob, 9)).decode("ascii")

    districts = []
    to_m = lambda c: np.column_stack(((c[:, 0] - LON0) * KX, (c[:, 1] - LAT0) * KY))
    for f, p, pp in zip(feats, polys, proj):
        rp = p.representative_point()
        pr = f["properties"]
        land = shapely.transform(p.difference(water), to_m)
        districts.append({
            "id": int(pr["NAME"]),
            "member": pr.get("CouncilMem") or "",
            "url": pr.get("URL") or "",
            "area_sqmi": round(land.area / 2_589_988.11, 3),
            "total_area_sqmi": round(pp.area / 2_589_988.11, 3),
            "label": [round(rp.y, 5), round(rp.x, 5)],
        })

    def rnd(c):
        return [rnd(v) for v in c] if isinstance(c[0], list) else [round(c[0], 6), round(c[1], 6)]

    outline = {"type": "FeatureCollection", "features": [
        {"type": "Feature", "properties": {"id": int(f["properties"]["NAME"])},
         "geometry": {"type": f["geometry"]["type"], "coordinates": rnd(f["geometry"]["coordinates"])}}
        for f in feats
    ]}

    first = EPOCH + dt.timedelta(days=int(day.min()))
    last = EPOCH + dt.timedelta(days=int(day.max()))
    meta = {
        "n": int(len(day)),
        "epoch": EPOCH.isoformat(),
        "first": first.isoformat(),
        "last": last.isoformat(),
        "built": dt.datetime.now(ZoneInfo("America/Los_Angeles")).strftime("%Y-%m-%d %H:%M %Z"),
        "lat0": LAT0, "lon0": LON0, "kx": KX, "ky": KY,
        "types": [t[0] for t in TYPES],
        "typeGroups": [t[1] for t in TYPES],
        "typeDefaults": [t[2] for t in TYPES],
        "districts": districts,
        "outside": outside,
        "noLocation": no_loc,
        "fetched": total,
        "sources": {"tickets": DATASET_PAGE, "districts": DISTRICTS_PAGE},
    }

    html = TEMPLATE.read_text(encoding="utf-8")
    html = html.replace("/*__META__*/null", json.dumps(meta, separators=(",", ":")))
    html = html.replace("/*__DISTRICTS__*/null", json.dumps(outline, separators=(",", ":")))
    html = html.replace("__TICKETS_B64__", b64)
    OUT.write_text(html, encoding="utf-8")

    log(f"tickets fetched {total:,}; mapped {len(day):,}; no/invalid location {no_loc:,}; "
        f"duplicates {dupes:,}; bad dates {bad_date:,}")
    log(f"outside all districts: {outside:,}; per district: "
        + ", ".join(f"D{i}={int((dist == i).sum()):,}" for i in range(1, 8)))
    log(f"date range {first} .. {last}")
    log("per type: " + ", ".join(f"{t[0]}={int((typ == i).sum()):,}" for i, t in enumerate(TYPES)))
    log("land sq mi: " + ", ".join(f"D{d['id']}={d['area_sqmi']:.2f}" for d in districts))
    log(f"wrote {OUT} ({OUT.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
