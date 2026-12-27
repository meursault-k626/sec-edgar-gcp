"""SEC EDGAR → GCS → BigQuery staging. One quarter in memory at a time."""

import datetime as dt
import io
import json
import os
import shutil
import zipfile
from pathlib import Path

import requests
from google.cloud import bigquery, storage


def _require(name: str) -> str:
    """Fail with a readable message, not a bare KeyError 12 frames deep.

    Locally these come from .env (§4.5); in Cloud Run FRED_API_KEY arrives from
    Secret Manager via secret_key_ref and the rest are plain env vars (§5.3).
    """
    v = os.environ.get(name)
    if not v:
        raise SystemExit(
            f"{name} is not set. Locally: `set -a && source .env && set +a` (§4.5). "
            f"In Cloud Run: check the job's env/secret wiring (§5.3)."
        )
    return v


WORK = Path("/tmp/work")

# SEC blocks requests without a real contact address. Not optional.
UA = {"User-Agent": os.environ.get("SEC_USER_AGENT", "sec-edgar-gcp you@example.com")}
BASE = "https://www.sec.gov/files/dera/data/financial-statement-data-sets"

NUM_COLS = [
    "adsh",
    "tag",
    "version",
    "ddate",
    "qtrs",
    "uom",
    "segments",
    "coreg",
    "value",
    "footnote",
]

# Lazy singletons: importing this module must not require GCP credentials or
# runtime env vars, so tests can `import ingest` on a clean runner. main()
# re-validates the required vars up front to preserve fail-fast startup.
_gcs: storage.Client | None = None
_bq: bigquery.Client | None = None
_bkt: storage.Bucket | None = None


def _get_bq_project() -> str:
    return _require("BQ_PROJECT")


def _get_fred_api_key() -> str:
    return _require("FRED_API_KEY")


def _get_bq() -> bigquery.Client:
    global _bq
    if _bq is None:
        _bq = bigquery.Client(project=_get_bq_project())
    return _bq


def _get_bkt() -> storage.Bucket:
    global _gcs, _bkt
    if _bkt is None:
        _gcs = storage.Client()
        _bkt = _gcs.bucket(_require("GCS_BUCKET"))
    return _bkt


def quarters(
    today: dt.date | None = None,
    start_year: int | None = None,
) -> list[str]:
    """2021q1 .. last COMPLETED filing quarter. In Jan-Mar the newest zip is
    Q4 of last year, so never extrapolate off the current month alone."""
    today = today or dt.date.today()
    if start_year is None:
        start_year = int(os.environ.get("START_YEAR", "2021"))
    q_now = (today.month - 1) // 3 + 1
    end_y, end_q = (today.year - 1, 4) if q_now == 1 else (today.year, q_now - 1)
    out = []
    for y in range(start_year, end_y + 1):
        for q in range(1, 5):
            if (y, q) <= (end_y, end_q):
                out.append(f"{y}q{q}")
    return out


def quarter_start(q: str) -> dt.date:
    y, qq = int(q[:4]), int(q[-1])
    return dt.date(y, 3 * (qq - 1) + 1, 1)


def read_json(path, default):
    blob = _get_bkt().blob(path)
    return json.loads(blob.download_as_text()) if blob.exists() else default


def write_json(path, obj):
    _get_bkt().blob(path).upload_from_string(
        json.dumps(obj, indent=2), content_type="application/json"
    )


def load_staging(local: Path, table: str, cols: list[str], filing_q: dt.date):
    """All-STRING load. See §6.1 for why quote='' and max_bad_records=0."""
    cfg = bigquery.LoadJobConfig(
        source_format=bigquery.SourceFormat.CSV,
        field_delimiter="\t",
        quote_character="",  # SEC TSVs contain literal double quotes
        skip_leading_rows=1,
        max_bad_records=0,  # reject nothing; conserve in SQL
        allow_jagged_rows=True,  # trailing optional cols (footnote)
        ignore_unknown_values=True,  # absorb stray tabs in trailing free-text cols (footnote/doc)
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
        time_partitioning=bigquery.TimePartitioning(
            type_=bigquery.TimePartitioningType.DAY,
        ),
        schema=[bigquery.SchemaField(c, "STRING") for c in cols],
    )
    # Partition decorator: overwrite exactly this quarter's partition on a Revision.
    target = f"{_get_bq_project()}.sec_staging.{table}${filing_q.strftime('%Y%m%d')}"
    with local.open("rb") as fh:
        _get_bq().load_table_from_file(fh, target, job_config=cfg).result()


def process_quarter(q: str, manifest: dict) -> bool:
    """Returns True if this quarter was new or revised and has been loaded."""
    url = f"{BASE}/{q}.zip"
    head = requests.head(url, headers=UA, timeout=30, allow_redirects=True)
    if head.status_code == 404:
        return False  # quarter not published yet
    head.raise_for_status()

    sig = {
        "content_length": head.headers.get("content-length"),
        "last_modified": head.headers.get("last-modified"),
    }
    if manifest.get(q) == sig:
        return False  # unchanged → 0 bytes downloaded

    qdir = WORK / q
    qdir.mkdir(parents=True, exist_ok=True)
    zpath = WORK / f"{q}.zip"
    try:
        with requests.get(url, headers=UA, stream=True, timeout=600) as r:
            r.raise_for_status()
            with zpath.open("wb") as fh:
                for chunk in r.iter_content(1 << 20):
                    fh.write(chunk)

        with zipfile.ZipFile(zpath) as z:
            for member in ("num.txt", "sub.txt", "tag.txt"):
                z.extract(member, qdir)

        # Fail loudly on a truncated archive rather than quietly staging 0 rows.
        for member in ("num.txt", "sub.txt"):
            if (qdir / member).stat().st_size == 0:
                raise RuntimeError(f"{q}: {member} extracted empty")

        fq = quarter_start(q)
        for member in ("num.txt", "sub.txt", "tag.txt"):
            _get_bkt().blob(f"raw/{q}/{member}").upload_from_filename(qdir / member)

        load_staging(qdir / "num.txt", "num_stg", NUM_COLS, fq)
        load_staging(qdir / "sub.txt", "sub_stg", sub_cols(qdir / "sub.txt"), fq)
        load_staging(qdir / "tag.txt", "tag_stg", tag_cols(qdir / "tag.txt"), fq)

        manifest[q] = sig
        return True
    finally:
        # /tmp is in-memory tmpfs on Cloud Run: free it before the next quarter
        # or 24 quarters OOM a 2 GiB container. See §5.2.
        shutil.rmtree(qdir, ignore_errors=True)
        zpath.unlink(missing_ok=True)


def sub_cols(path: Path) -> list[str]:
    """Read the header rather than hardcoding: sub.txt gained columns over time."""
    return (
        path.open(encoding="utf-8", errors="replace")
        .readline()
        .rstrip("\r\n")
        .split("\t")
    )


tag_cols = sub_cols  # same trick


# --- reference + FX fetchers --------------------------------------------------
# Each lands a newline-delimited JSON file in GCS and loads it to sec_staging with
# an explicit schema. NDJSON (not CSV) because these sources carry commas and
# quotes inside titles; NDJSON needs no quoting rules at all.

FRED = "https://api.stlouisfed.org/fred/series/observations"

# Quote direction (§7.3). 17 series are foreign-per-USD; 4 are USD-per-unit and
# MUST be inverted at load. Getting JPY backwards is a ~20,000x error.
FRED_DAILY = {
    "DEXJPUS": "JPY",
    "DEXCHUS": "CNY",
    "DEXCAUS": "CAD",
    "DEXBZUS": "BRL",
    "DEXSIUS": "SGD",
    "DEXHKUS": "HKD",
    "DEXMXUS": "MXN",
    "DEXKOUS": "KRW",
    "DEXMAUS": "MYR",
    "DEXSZUS": "CHF",
    "DEXTAUS": "TWD",
    "DEXINUS": "INR",
    "DEXTHUS": "THB",
    "DEXSDUS": "SEK",
    "DEXNOUS": "NOK",
    "DEXDNUS": "DKK",
    "DEXSFUS": "ZAR",
}
FRED_DAILY_INVERTED = {
    "DEXUSEU": "EUR",
    "DEXUSUK": "GBP",
    "DEXUSAL": "AUD",
    "DEXUSNZ": "NZD",
}
FRED_MONTHLY = {
    "ARGCCUSMA02STM": "ARS",
    "COLCCUSMA02STM": "COP",
    "CCUSMA02CLM618N": "CLP",
    "CCUSMA02TRM618N": "TRY",
    "CCUSMA02ILM618N": "ILS",
    "CCUSMA02IDM618N": "IDR",
}

STG = [
    bigquery.SchemaField("currency", "STRING"),
    bigquery.SchemaField("fx_date", "DATE"),
    bigquery.SchemaField("rate", "FLOAT64"),
    bigquery.SchemaField("fx_source", "STRING"),
]


def _load_ndjson(rows: list[dict], table: str, schema: list):
    """Upload NDJSON to GCS (audit copy) then load it to sec_staging."""
    body = "\n".join(json.dumps(r) for r in rows)
    _get_bkt().blob(f"raw/reference/{table}.json").upload_from_string(body)
    cfg = bigquery.LoadJobConfig(
        source_format=bigquery.SourceFormat.NEWLINE_DELIMITED_JSON,
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
        schema=schema,
    )
    _get_bq().load_table_from_file(
        io.BytesIO(body.encode()),
        f"{_get_bq_project()}.sec_staging.{table}",
        job_config=cfg,
    ).result()
    print(f"{table}: {len(rows)} rows")


def _fred(series: str) -> list[tuple[str, str]]:
    r = requests.get(
        FRED,
        timeout=60,
        params={
            "series_id": series,
            "api_key": _get_fred_api_key(),
            "file_type": "json",
            "observation_start": "2015-01-01",
        },
    )
    r.raise_for_status()
    # FRED writes a missing observation as "." — not 0, not null.
    return [
        (o["date"], o["value"]) for o in r.json()["observations"] if o["value"] != "."
    ]


def load_fred_daily():
    rows = []
    for series, cur in FRED_DAILY.items():
        for d, v in _fred(series):
            rows.append(
                {
                    "currency": cur,
                    "fx_date": d,
                    "rate": float(v),
                    "fx_source": "FRED_DAILY",
                }
            )
    for series, cur in FRED_DAILY_INVERTED.items():
        for d, v in _fred(series):
            rate = float(v)
            if rate <= 0:
                continue  # cannot invert; drop rather than emit inf
            rows.append(
                {
                    "currency": cur,
                    "fx_date": d,
                    "rate": 1.0 / rate,
                    "fx_source": "FRED_DAILY",
                }
            )  # <- INVERTED to foreign-per-USD
    _load_ndjson(rows, "fx_daily_stg", STG)


def load_fred_monthly():
    rows = []
    for series, cur in FRED_MONTHLY.items():
        for d, v in _fred(series):
            # FRED dates a monthly observation at the FIRST of the month, which is
            # exactly what §7.3's LAST_DAY expansion expects as month_start.
            rows.append(
                {
                    "currency": cur,
                    "month_start": d,
                    "rate": float(v),
                    "fx_source": "FRED_MONTHLY",
                }
            )
    _load_ndjson(
        rows,
        "fx_monthly_stg",
        [
            bigquery.SchemaField("currency", "STRING"),
            bigquery.SchemaField("month_start", "DATE"),
            bigquery.SchemaField("rate", "FLOAT64"),
            bigquery.SchemaField("fx_source", "STRING"),
        ],
    )


FRANKFURTER_URL = "https://api.frankfurter.dev/v2/rates"
FRANKFURTER_START_DATE = "2015-01-01"

# Tier D — Frankfurter v2 consensus-blended central-bank daily rates (133 CBs).
# Core 6 uncovered SEC currencies + PHP (38 total currencies across Tiers A-D).
# Intentionally excludes proven filer currency typos in Silver:
#   SDG (TDCX/AvePoint = SGD typo), VUV (Millennium Group = VND typo),
#   TND (Legacy Housing = USD typo), plus zero-only AFN/PKR rows.
FRANKFURTER_CURRENCIES = (
    "PHP",
    "PEN",
    "KZT",
    "VND",
    "RUB",
    "BDT",
    "PLN",
)


def load_ecb_frankfurter(today: dt.date | None = None):
    """Tier D — Daily foreign-per-USD rates via Frankfurter v2.

    Frankfurter v1 is deprecated; v2 (/v2/rates) returns a flat JSON array of
    {"date", "base", "quote", "rate"} objects representing a consensus-blended
    daily midpoint across 133 central banks (BCRP for PEN, NBK for KZT, CBR +
    35+ CBs for RUB, BB for BDT, NBP for PLN, 30-CB cross for VND, ECB/CBs for
    PHP). Direction with base=USD is foreign-per-USD -- identical to FRED DEX*,
    so NO inversion here. Do not "fix" this by inverting it.

    Frankfurter v2 enforces a 10 req/min/IP HTTP 429 rate limit on date ranges
    starting before 2021, so fetch all currencies in ONE multi-currency request
    instead of looping per currency.
    """
    today = today or dt.date.today()
    expected = set(FRANKFURTER_CURRENCIES)
    r = requests.get(
        FRANKFURTER_URL,
        params={
            "base": "USD",
            "quotes": ",".join(FRANKFURTER_CURRENCIES),
            "from": FRANKFURTER_START_DATE,
            "to": f"{today:%Y-%m-%d}",
        },
        timeout=120,
    )
    r.raise_for_status()

    rows = []
    seen_keys: set[tuple[str, str]] = set()
    seen_currencies: set[str] = set()
    for item in r.json():
        cur = item.get("quote")
        d = item.get("date")
        raw_rate = item.get("rate")
        if cur not in expected or not d or raw_rate is None:
            continue
        # Querying from=2015-01-01 can return a carried-forward 2014-12-31 holiday
        # row; drop pre-spine dates so fx_dense's 2015-01-01 spine stays exact.
        if d < FRANKFURTER_START_DATE:
            continue
        rate = float(raw_rate)
        if rate <= 0:
            continue
        key = (cur, d)
        if key in seen_keys:
            continue
        seen_keys.add(key)
        seen_currencies.add(cur)
        rows.append(
            {
                "currency": cur,
                "fx_date": d,
                "rate": rate,
                "fx_source": "ECB",
            }
        )

    missing = sorted(expected - seen_currencies)
    if missing:
        raise RuntimeError(f"Frankfurter v2 response missing currencies: {missing}")

    _load_ndjson(rows, "fx_ecb_stg", STG)


def load_company_tickers():
    """company_tickers.json is an OBJECT keyed by row index, not an array."""
    r = requests.get(
        "https://www.sec.gov/files/company_tickers.json", headers=UA, timeout=60
    )
    r.raise_for_status()
    # The row key is SEC's own ordering (main listing first for almost every company).
    # BigQuery does not keep load order, so it has to be stored as a column.
    rows = [
        {
            "cik": int(v["cik_str"]),
            "ticker": v["ticker"],
            "title": v["title"],
            "sec_rank": int(key),
        }
        for key, v in r.json().items()
    ]
    _load_ndjson(
        rows,
        "company_tickers_stg",
        [
            bigquery.SchemaField("cik", "INT64"),
            bigquery.SchemaField("ticker", "STRING"),
            bigquery.SchemaField("title", "STRING"),
            bigquery.SchemaField("sec_rank", "INT64"),
        ],
    )


def load_sic_codes():
    """Scrape SEC's published SIC list. 'Office' is the sector, 'Title' the industry."""
    from bs4 import BeautifulSoup

    url = (
        "https://www.sec.gov/search-filings/"
        "standard-industrial-classification-sic-code-list"
    )
    r = requests.get(url, headers=UA, timeout=60)
    r.raise_for_status()
    table = BeautifulSoup(r.text, "lxml").find("table")
    rows = []
    for tr in table.find_all("tr")[1:]:  # [0] is the header
        cells = [td.get_text(" ", strip=True) for td in tr.find_all("td")]
        if len(cells) < 3 or not cells[0].isdigit():
            continue
        # Column order is SIC, Office, Title. Collapse internal whitespace: the
        # cells contain newlines that would otherwise land inside the sector name.
        rows.append(
            {
                "sic": int(cells[0]),
                "office": " ".join(cells[1].split()),
                "title": " ".join(cells[2].split()),
            }
        )
    # Fail loudly: a silent layout change here would null out every sector.
    if len(rows) < 400:
        raise RuntimeError(f"SIC scrape got {len(rows)} rows, expected ~444")
    if len({r_["sic"] for r_ in rows}) != len(rows):
        raise RuntimeError("SIC scrape produced duplicate sic codes")
    _load_ndjson(
        rows,
        "sic_codes_stg",
        [
            bigquery.SchemaField("sic", "INT64"),
            bigquery.SchemaField("office", "STRING"),
            bigquery.SchemaField("title", "STRING"),
        ],
    )


def main():
    # Fail fast before downloading archives: a missing FRED_API_KEY must abort in
    # under a second, not after a multi-minute SEC download. Previously enforced
    # by module-level _require calls, which made the module unimportable in tests.
    for var in ("GCS_BUCKET", "BQ_PROJECT", "FRED_API_KEY"):
        _require(var)

    WORK.mkdir(parents=True, exist_ok=True)
    manifest = read_json("state/manifest.json", {})
    changed = [q for q in quarters() if process_quarter(q, manifest)]

    # Reference + FX are small (<20 MB) and cheap; refresh every run so a
    # no-change month still picks up new FX observations.
    load_company_tickers()
    load_sic_codes()
    load_fred_daily()
    load_fred_monthly()
    load_ecb_frankfurter()

    write_json("state/manifest.json", manifest)
    write_json(
        "state/run_summary.json",
        {
            "run_at": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
            "changed_quarters": changed,
            "needs_transform": bool(changed),
        },
    )
    print(f"changed={changed or 'none'}")


if __name__ == "__main__":
    main()
