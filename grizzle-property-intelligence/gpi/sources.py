"""Load parcels from NC OneMap or a CSV file into one common record shape."""
import csv
import io
import json
import re
import urllib.parse
import urllib.request
import zipfile
from datetime import date, datetime, timedelta
from xml.etree.ElementTree import iterparse

FIELDS = ("county", "parcel_id", "owner", "owner2", "mail_address", "mail_city", "mail_state",
          "mail_zip", "site_address", "site_city", "land_value", "improvement_value",
          "total_value", "use", "year_built", "sale_date", "acres",
          "sale_price", "valid_sale", "subdivision")

# Accepted column names, NC OneMap's first, compared with punctuation and case removed.
ALIASES = {
    "county": ["cntyname", "county"],
    "parcel_id": ["parno", "parcelid", "parcelnumber", "pin", "altparno"],
    "owner": ["ownname", "owner", "ownername", "owner1"],
    "owner2": ["ownname2", "owner2", "ownername2"],
    "mail_address": ["mailadd", "mailaddress", "mailingaddress", "owneraddress"],
    "mail_city": ["mcity", "mailcity", "ownercity"],
    "mail_state": ["mstate", "mailstate", "ownerstate"],
    "mail_zip": ["mzip", "mailzip", "ownerzip"],
    "site_address": ["siteadd", "siteaddress", "propertyaddress", "physicaladdress"],
    "site_city": ["scity", "sitecity", "propertycity"],
    "land_value": ["landval", "landvalue"],
    "improvement_value": ["improvval", "improvementvalue", "buildingvalue"],
    "total_value": ["parval", "totalvalue", "assessedvalue", "taxvalue"],
    "use": ["parusedesc", "landuse", "use", "propertyuse"],
    "year_built": ["structyear", "yearbuilt"],
    "sale_date": ["saledate", "saledatetx", "lastsaledate", "deeddate"],
    "acres": ["gisacres", "acres", "acreage"],
    "sale_price": ["saleprice", "lastsaleprice"],
    "valid_sale": ["validsale"],
    "subdivision": ["subdivisionname"],
}


def number(value):
    try:
        return float(re.sub(r"[$,\s]", "", str(value)))
    except ValueError:
        return None


def parse_date(value):
    """Return an ISO date, or None when it is missing or a placeholder."""
    if value in (None, ""):
        return None
    text = str(value).strip()
    parsed = None
    if re.fullmatch(r"-?\d{9,}(\.0)?", text):  # ArcGIS epoch milliseconds
        parsed = date(1970, 1, 1) + timedelta(milliseconds=float(text))
    else:
        text = re.split(r"[T ]", text)[0]
        for fmt in ("%Y-%m-%d", "%m/%d/%Y", "%Y/%m/%d", "%Y%m%d"):
            try:
                parsed = datetime.strptime(text, fmt).date()
                break
            except ValueError:
                pass
    # 1900-01-01 and similar are "unknown" fillers, not a century of ownership.
    if not parsed or parsed.year <= 1900 or parsed > date.today():
        return None
    return parsed.isoformat()


def normalize(raw, default_county=None):
    """Map one source row to a parcel dict, or None if it has no parcel number."""
    row = {re.sub(r"[^a-z0-9]", "", str(k).lower()): v for k, v in raw.items()}

    def pick(field):
        for name in ALIASES[field]:
            value = row.get(name)
            if value is not None and str(value).strip() not in ("", "None", "<Null>"):
                return value
        return None

    out = {f: pick(f) for f in FIELDS}
    for f in ("land_value", "improvement_value", "total_value", "acres", "sale_price"):
        out[f] = number(out[f])
    if out["total_value"] is None and None not in (out["land_value"], out["improvement_value"]):
        out["total_value"] = out["land_value"] + out["improvement_value"]
    year = number(out["year_built"])
    out["year_built"] = int(year) if year and 1700 <= year <= date.today().year else None
    out["sale_date"] = next((d for d in (parse_date(row.get(n)) for n in ALIASES["sale_date"]) if d), None)
    for f in FIELDS:
        if isinstance(out[f], str) and f != "sale_date":
            out[f] = " ".join(out[f].split())
    out["county"] = str(out["county"] or default_county or "").title()
    out["parcel_id"] = str(out["parcel_id"] or "")
    return out if out["parcel_id"] and out["county"] else None


def _xlsx_rows(data):
    """Yield dicts from the first sheet of an .xlsx file, using only the standard library."""
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"

    def text(node):
        return "".join(t.text or "" for t in node.iter(ns + "t"))

    with zipfile.ZipFile(io.BytesIO(data)) as book:
        shared = []
        if "xl/sharedStrings.xml" in book.namelist():
            for _, node in iterparse(book.open("xl/sharedStrings.xml")):
                if node.tag == ns + "si":
                    shared.append(text(node))
                    node.clear()
        header = None
        for _, node in iterparse(book.open("xl/worksheets/sheet1.xml")):
            if node.tag != ns + "row":
                continue
            row = {}
            for cell in node:
                column = re.match("[A-Z]+", cell.get("r")).group()
                value = cell.find(ns + "v")
                if cell.get("t") == "inlineStr":
                    row[column] = text(cell)
                elif value is not None:
                    row[column] = shared[int(value.text)] if cell.get("t") == "s" else value.text
            node.clear()
            if header is None:
                header = row
            else:
                yield {name: row.get(column) for column, name in header.items()}


def currituck_sales(data):
    """Read deed dates, prices and extra owners from Currituck County's public parcel file."""
    out = {}
    for row in _xlsx_rows(data):
        missing = {"C_PARID", "SALE_DATE", "SALE_PRICE", "QUALIFIED1"} - row.keys()
        if missing:
            raise RuntimeError(f"The county file layout changed; missing {sorted(missing)}")
        out[(row["C_PARID"] or "").strip()] = {
            "sale_date": parse_date(row["SALE_DATE"]),
            "sale_price": number(row["SALE_PRICE"]) or None,
            "valid_sale": int((row["QUALIFIED1"] or "").strip().upper() == "VALID SALE"),
            "subdivision": (row.get("SUBDIVIS1") or "").strip() or None,
            "more_owners": [v.strip() for k, v in row.items() if k.startswith("ADDIT") and v],
        }
    return out


def download(url):
    request = urllib.request.Request(url, headers={"User-Agent": "parcel-research/1.0"})
    with urllib.request.urlopen(request, timeout=180) as response:
        return response.read()


def merge(parcels, sales=None):
    """One record per parcel number, with county sale details added where we have them.

    Some parcels are drawn in several pieces; only one piece carries the attributes.
    """
    unique = {}
    for p in parcels:
        key = (p["county"], p["parcel_id"])
        if key not in unique or unique[key]["total_value"] is None:
            unique[key] = p
    for p in unique.values():
        extra = (sales or {}).get(p["parcel_id"])
        if extra:
            names = [n for n in [p["owner2"], *extra["more_owners"]] if n]
            p.update({k: v for k, v in extra.items() if k != "more_owners"},
                     owner2="; ".join(names) or None)
    return list(unique.values())


def from_csv(path, default_county=None):
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            parcel = normalize(row, default_county)
            if parcel:
                yield parcel


def _get_json(url, params):
    request = urllib.request.Request(url + "?" + urllib.parse.urlencode(params),
                                     headers={"User-Agent": "parcel-research/1.0"})
    with urllib.request.urlopen(request, timeout=180) as response:
        data = json.load(response)
    if "error" in data:
        raise RuntimeError(f"Parcel service error: {data['error']}")
    return data


def from_nconemap(layer_url, county, get=_get_json, page_size=2000):
    """Page through every parcel in one county from the statewide public service."""
    if not re.fullmatch(r"[A-Za-z ]+", county):
        raise ValueError(f"Invalid county name: {county!r}")
    meta = get(layer_url, {"f": "json"})
    wanted = {name for names in ALIASES.values() for name in names}
    available = [f["name"] for f in meta["fields"]]
    fields = [f for f in available if f.lower() in wanted]
    oid = meta.get("objectIdField") or next(
        f["name"] for f in meta["fields"] if f["type"] == "esriFieldTypeOID")
    # Filtering by county makes the server scan the whole state, so do that once for the
    # record IDs, then read indexed ID ranges.
    mine = f"cntyname='{county.title()}'"
    ids = sorted(get(layer_url + "/query", {
        "f": "json", "where": mine, "returnIdsOnly": "true"}).get("objectIds") or [])
    for start in range(0, len(ids), page_size):
        chunk = ids[start:start + page_size]
        features = get(layer_url + "/query", {
            "f": "json", "where": f"{oid}>={chunk[0]} AND {oid}<={chunk[-1]} AND {mine}",
            "outFields": ",".join(fields), "returnGeometry": "false"}).get("features", [])
        if len(features) != len(chunk):
            raise RuntimeError(f"Expected {len(chunk)} parcels but got {len(features)}; "
                               "scan stopped so the list is not silently incomplete")
        for feature in features:
            parcel = normalize(feature["attributes"], county)
            if parcel:
                yield parcel
