"""Unit tests for ingest/ingest.py (offline: no network, no GCP credentials)."""

import datetime as dt
import io
import zipfile
from unittest.mock import MagicMock

import pytest
import responses
from google.cloud import bigquery

import ingest

# --- pure helpers ------------------------------------------------------------


def test_require_returns_value_when_set(monkeypatch):
    monkeypatch.setenv("TEST_REQUIRED_VAR", "my-value")
    assert ingest._require("TEST_REQUIRED_VAR") == "my-value"


@pytest.mark.parametrize("raw", [None, ""])
def test_require_exits_when_missing(monkeypatch, raw):
    if raw is None:
        monkeypatch.delenv("TEST_REQUIRED_VAR", raising=False)
    else:
        monkeypatch.setenv("TEST_REQUIRED_VAR", raw)
    with pytest.raises(SystemExit, match="TEST_REQUIRED_VAR is not set"):
        ingest._require("TEST_REQUIRED_VAR")


def test_module_imports_without_env_or_credentials():
    """The regression this suite exists for: import must not touch env or ADC."""
    assert ingest._gcs is None
    assert ingest._bq is None
    assert ingest._bkt is None


def test_main_fails_fast_when_required_var_missing(monkeypatch):
    """Fail-fast guard: abort in <1s, not after a multi-minute SEC download."""
    monkeypatch.setenv("GCS_BUCKET", "b")
    monkeypatch.setenv("BQ_PROJECT", "p")
    monkeypatch.delenv("FRED_API_KEY", raising=False)
    with pytest.raises(SystemExit, match="FRED_API_KEY is not set"):
        ingest.main()


@pytest.mark.parametrize(
    ("quarter", "expected"),
    [
        ("2025q1", dt.date(2025, 1, 1)),
        ("2025q2", dt.date(2025, 4, 1)),
        ("2025q3", dt.date(2025, 7, 1)),
        ("2025q4", dt.date(2025, 10, 1)),
    ],
)
def test_quarter_start(quarter, expected):
    assert ingest.quarter_start(quarter) == expected


def test_quarters_q1_rolls_back_to_prior_year_q4():
    assert ingest.quarters(today=dt.date(2026, 2, 15), start_year=2025) == [
        "2025q1",
        "2025q2",
        "2025q3",
        "2025q4",
    ]


def test_quarters_mid_year_stops_at_last_completed_quarter():
    assert ingest.quarters(today=dt.date(2026, 10, 1), start_year=2025) == [
        "2025q1",
        "2025q2",
        "2025q3",
        "2025q4",
        "2026q1",
        "2026q2",
        "2026q3",
    ]


def test_quarters_reads_start_year_from_env(monkeypatch):
    monkeypatch.setenv("START_YEAR", "2025")
    assert ingest.quarters(today=dt.date(2025, 7, 10)) == ["2025q1", "2025q2"]


def test_quarters_empty_when_start_year_in_future():
    assert ingest.quarters(today=dt.date(2025, 2, 1), start_year=2025) == []


def test_sub_cols_and_tag_cols_read_dynamic_header(tmp_path):
    tsv = tmp_path / "sub.txt"
    tsv.write_bytes(b"adsh\tcik\tname\tsic\tfye\r\n0001\t320193\tAPPLE\t3571\t0930\r\n")
    assert ingest.sub_cols(tsv) == ["adsh", "cik", "name", "sic", "fye"]
    assert ingest.tag_cols(tsv) == ["adsh", "cik", "name", "sic", "fye"]


# --- FX fetchers (HTTP mocked) ------------------------------------------------


@responses.activate
def test_load_fred_daily_inverts_only_the_inverted_map(monkeypatch):
    """<=0 is dropped ONLY in the inverted loop; the direct loop has no guard."""
    monkeypatch.setenv("FRED_API_KEY", "test-key")
    monkeypatch.setattr(ingest, "FRED_DAILY", {"DEXJPUS": "JPY"})
    monkeypatch.setattr(ingest, "FRED_DAILY_INVERTED", {"DEXUSEU": "EUR"})

    responses.add(
        responses.GET,
        ingest.FRED,
        match=[
            responses.matchers.query_param_matcher(
                {"series_id": "DEXJPUS"}, strict_match=False
            )
        ],
        json={
            "observations": [
                {"date": "2025-01-02", "value": "157.5"},
                {"date": "2025-01-03", "value": "."},
            ]
        },
    )
    responses.add(
        responses.GET,
        ingest.FRED,
        match=[
            responses.matchers.query_param_matcher(
                {"series_id": "DEXUSEU"}, strict_match=False
            )
        ],
        json={
            "observations": [
                {"date": "2025-01-02", "value": "1.25"},
                {"date": "2025-01-03", "value": "0"},
                {"date": "2025-01-04", "value": "-0.5"},
                {"date": "2025-01-05", "value": "."},
            ]
        },
    )

    captured = {}
    monkeypatch.setattr(
        ingest,
        "_load_ndjson",
        lambda rows, table, schema: captured.update(rows=rows, table=table),
    )
    ingest.load_fred_daily()

    assert captured["table"] == "fx_daily_stg"
    assert captured["rows"] == [
        {
            "currency": "JPY",
            "fx_date": "2025-01-02",
            "rate": pytest.approx(157.5),
            "fx_source": "FRED_DAILY",
        },
        {
            "currency": "EUR",
            "fx_date": "2025-01-02",
            "rate": pytest.approx(0.8),
            "fx_source": "FRED_DAILY",
        },
    ]


@responses.activate
def test_load_fred_daily_direct_series_has_no_nonpositive_guard(monkeypatch):
    """Documents real behavior: a 0 rate on a DIRECT series is loaded, not dropped."""
    monkeypatch.setenv("FRED_API_KEY", "test-key")
    monkeypatch.setattr(ingest, "FRED_DAILY", {"DEXJPUS": "JPY"})
    monkeypatch.setattr(ingest, "FRED_DAILY_INVERTED", {})
    responses.add(
        responses.GET,
        ingest.FRED,
        json={"observations": [{"date": "2025-01-02", "value": "0"}]},
    )
    captured = {}
    monkeypatch.setattr(
        ingest,
        "_load_ndjson",
        lambda rows, table, schema: captured.update(rows=rows),
    )
    ingest.load_fred_daily()
    assert captured["rows"] == [
        {
            "currency": "JPY",
            "fx_date": "2025-01-02",
            "rate": 0.0,
            "fx_source": "FRED_DAILY",
        }
    ]


@responses.activate
def test_load_fred_monthly_keeps_month_start(monkeypatch):
    monkeypatch.setenv("FRED_API_KEY", "test-key")
    monkeypatch.setattr(ingest, "FRED_MONTHLY", {"ARGCCUSMA02STM": "ARS"})
    responses.add(
        responses.GET,
        ingest.FRED,
        json={
            "observations": [
                {"date": "2025-01-01", "value": "1042.5"},
                {"date": "2025-02-01", "value": "."},
            ]
        },
    )
    captured = {}
    monkeypatch.setattr(
        ingest,
        "_load_ndjson",
        lambda rows, table, schema: captured.update(rows=rows, table=table),
    )
    ingest.load_fred_monthly()
    assert captured["table"] == "fx_monthly_stg"
    assert captured["rows"] == [
        {
            "currency": "ARS",
            "month_start": "2025-01-01",
            "rate": pytest.approx(1042.5),
            "fx_source": "FRED_MONTHLY",
        }
    ]


@responses.activate
def test_load_ecb_frankfurter_not_inverted(monkeypatch):
    """Single bulk v2 call, not inverted, drops pre-2015 / non-positive / dupes."""
    monkeypatch.setattr(ingest, "FRANKFURTER_CURRENCIES", ("PHP", "PEN"))
    responses.add(
        responses.GET,
        ingest.FRANKFURTER_URL,
        match=[
            responses.matchers.query_param_matcher(
                {
                    "base": "USD",
                    "quotes": "PHP,PEN",
                    "from": "2015-01-01",
                    "to": "2025-06-15",
                }
            )
        ],
        json=[
            {"date": "2014-12-31", "base": "USD", "quote": "PHP", "rate": 44.7},
            {"date": "2024-01-02", "base": "USD", "quote": "PHP", "rate": 55.66},
            {"date": "2024-01-02", "base": "USD", "quote": "PHP", "rate": 55.99},
            {"date": "2024-01-03", "base": "USD", "quote": "PHP", "rate": 0},
            {"date": "2024-01-04", "base": "USD", "quote": "PHP", "rate": -1.5},
            {"date": "2024-01-05", "base": "USD", "quote": "PHP", "rate": None},
            {"date": "2024-01-02", "base": "USD", "quote": "PEN", "rate": 3.71},
            {"date": "2024-01-02", "base": "USD", "quote": "SDG", "rate": 600.0},
        ],
    )
    captured = {}
    monkeypatch.setattr(
        ingest,
        "_load_ndjson",
        lambda rows, table, schema: captured.update(rows=rows, table=table),
    )
    ingest.load_ecb_frankfurter(today=dt.date(2025, 6, 15))
    assert len(responses.calls) == 1
    assert captured["table"] == "fx_ecb_stg"
    assert captured["rows"] == [
        {
            "currency": "PHP",
            "fx_date": "2024-01-02",
            "rate": pytest.approx(55.66),
            "fx_source": "ECB",
        },
        {
            "currency": "PEN",
            "fx_date": "2024-01-02",
            "rate": pytest.approx(3.71),
            "fx_source": "ECB",
        },
    ]


@responses.activate
def test_load_ecb_frankfurter_raises_when_currency_missing(monkeypatch):
    monkeypatch.setattr(ingest, "FRANKFURTER_CURRENCIES", ("PHP", "PEN"))
    responses.add(
        responses.GET,
        ingest.FRANKFURTER_URL,
        json=[{"date": "2024-01-02", "base": "USD", "quote": "PHP", "rate": 55.66}],
    )
    monkeypatch.setattr(ingest, "_load_ndjson", lambda *args, **kwargs: None)
    with pytest.raises(RuntimeError, match=r"missing currencies: \['PEN'\]"):
        ingest.load_ecb_frankfurter(today=dt.date(2025, 6, 15))


def test_fx_currency_tiers_are_disjoint_and_exclude_known_typos():
    """No currency may appear in two tiers (protects fx_rates_grain)."""
    fred_daily = set(ingest.FRED_DAILY.values()) | set(
        ingest.FRED_DAILY_INVERTED.values()
    )
    fred_monthly = set(ingest.FRED_MONTHLY.values())
    hard_pegs = {"AED", "SAR", "QAR", "PAB"}
    frankfurter = set(ingest.FRANKFURTER_CURRENCIES)

    assert len(frankfurter) == len(ingest.FRANKFURTER_CURRENCIES)
    assert frankfurter.isdisjoint(fred_daily)
    assert frankfurter.isdisjoint(fred_monthly)
    assert frankfurter.isdisjoint(hard_pegs)
    # Proven filer typos in Silver must stay excluded so usd-value-purity blocks them.
    assert frankfurter.isdisjoint({"SDG", "VUV", "TND"})


@responses.activate
def test_load_company_tickers_casts_cik_to_int(monkeypatch):
    responses.add(
        responses.GET,
        "https://www.sec.gov/files/company_tickers.json",
        json={
            "0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."},
            "1": {"cik_str": "0000789019", "ticker": "MSFT", "title": "MICROSOFT CORP"},
        },
    )
    captured = {}
    monkeypatch.setattr(
        ingest,
        "_load_ndjson",
        lambda rows, table, schema: captured.update(
            rows=rows, table=table, schema=schema
        ),
    )
    ingest.load_company_tickers()
    assert captured["table"] == "company_tickers_stg"
    assert captured["rows"] == [
        {"cik": 320193, "ticker": "AAPL", "title": "Apple Inc.", "sec_rank": 0},
        {"cik": 789019, "ticker": "MSFT", "title": "MICROSOFT CORP", "sec_rank": 1},
    ]
    assert [(f.name, f.field_type) for f in captured["schema"]] == [
        ("cik", "INT64"),
        ("ticker", "STRING"),
        ("title", "STRING"),
        ("sec_rank", "INT64"),
    ]


@responses.activate
def test_load_company_tickers_preserves_sec_rank_across_multi_ticker_ciks(monkeypatch):
    """SEC JSON keys encode primary-listing rank (e.g. CMCSA before CCZ, PRU before PFH)."""
    responses.add(
        responses.GET,
        "https://www.sec.gov/files/company_tickers.json",
        json={
            "177": {"cik_str": 1166691, "ticker": "CMCSA", "title": "COMCAST CORP"},
            "422": {
                "cik_str": 1137774,
                "ticker": "PRU",
                "title": "PRUDENTIAL FINANCIAL INC",
            },
            "7686": {"cik_str": 1166691, "ticker": "CCZ", "title": "COMCAST CORP"},
            "10295": {
                "cik_str": 1137774,
                "ticker": "PFH",
                "title": "PRUDENTIAL FINANCIAL INC",
            },
        },
    )
    captured = {}
    monkeypatch.setattr(
        ingest,
        "_load_ndjson",
        lambda rows, table, schema: captured.update(
            rows=rows, table=table, schema=schema
        ),
    )
    ingest.load_company_tickers()
    by_ticker = {r["ticker"]: r for r in captured["rows"]}
    assert by_ticker["CMCSA"]["sec_rank"] == 177
    assert by_ticker["CCZ"]["sec_rank"] == 7686
    assert by_ticker["CMCSA"]["sec_rank"] < by_ticker["CCZ"]["sec_rank"]
    assert by_ticker["PRU"]["sec_rank"] == 422
    assert by_ticker["PFH"]["sec_rank"] == 10295
    assert by_ticker["PRU"]["sec_rank"] < by_ticker["PFH"]["sec_rank"]


@responses.activate
def test_load_company_tickers_rejects_non_numeric_rank_key(monkeypatch):
    responses.add(
        responses.GET,
        "https://www.sec.gov/files/company_tickers.json",
        json={"bad": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}},
    )
    monkeypatch.setattr(ingest, "_load_ndjson", lambda *args, **kwargs: None)
    with pytest.raises(ValueError):
        ingest.load_company_tickers()


@responses.activate
def test_load_company_tickers_bigquery_load_config_replaces_schema(monkeypatch):
    """WRITE_TRUNCATE with explicit schema replaces company_tickers_stg to add sec_rank."""
    monkeypatch.setenv("BQ_PROJECT", "sec-edgar-gcp-01")
    fake_bkt = MagicMock()
    fake_bq = MagicMock()
    monkeypatch.setattr(ingest, "_get_bkt", lambda: fake_bkt)
    monkeypatch.setattr(ingest, "_get_bq", lambda: fake_bq)
    responses.add(
        responses.GET,
        "https://www.sec.gov/files/company_tickers.json",
        json={
            "177": {"cik_str": 1166691, "ticker": "CMCSA", "title": "COMCAST CORP"},
            "7686": {"cik_str": 1166691, "ticker": "CCZ", "title": "COMCAST CORP"},
        },
    )

    ingest.load_company_tickers()

    fake_bkt.blob.assert_called_once_with("raw/reference/company_tickers_stg.json")
    uploaded_ndjson = fake_bkt.blob.return_value.upload_from_string.call_args.args[0]
    assert '"sec_rank": 177' in uploaded_ndjson
    assert '"sec_rank": 7686' in uploaded_ndjson

    fake_bq.load_table_from_file.assert_called_once()
    args, kwargs = fake_bq.load_table_from_file.call_args
    assert args[1] == "sec-edgar-gcp-01.sec_staging.company_tickers_stg"
    cfg = kwargs["job_config"]
    assert cfg.source_format == bigquery.SourceFormat.NEWLINE_DELIMITED_JSON
    assert cfg.write_disposition == bigquery.WriteDisposition.WRITE_TRUNCATE
    assert [(f.name, f.field_type) for f in cfg.schema] == [
        ("cik", "INT64"),
        ("ticker", "STRING"),
        ("title", "STRING"),
        ("sec_rank", "INT64"),
    ]
    fake_bq.load_table_from_file.return_value.result.assert_called_once()


# --- BigQuery staging & orchestration ----------------------------------------


def test_load_staging_partition_decorator_and_tsv_config(monkeypatch, tmp_path):
    monkeypatch.setenv("BQ_PROJECT", "sec-edgar-gcp-01")
    fake_bq = MagicMock()
    monkeypatch.setattr(ingest, "_get_bq", lambda: fake_bq)

    tsv = tmp_path / "num.txt"
    tsv.write_text("adsh\ttag\n0001\tRevenues\n", encoding="utf-8")
    ingest.load_staging(tsv, "num_stg", ["adsh", "tag"], dt.date(2025, 1, 1))

    fake_bq.load_table_from_file.assert_called_once()
    args, kwargs = fake_bq.load_table_from_file.call_args
    assert args[1] == "sec-edgar-gcp-01.sec_staging.num_stg$20250101"

    cfg = kwargs["job_config"]
    assert cfg.source_format == bigquery.SourceFormat.CSV
    assert cfg.field_delimiter == "\t"
    assert cfg.quote_character == ""
    assert cfg.skip_leading_rows == 1
    assert cfg.max_bad_records == 0
    assert cfg.allow_jagged_rows is True
    assert cfg.ignore_unknown_values is True
    assert cfg.write_disposition == bigquery.WriteDisposition.WRITE_TRUNCATE
    assert cfg.time_partitioning.type_ == bigquery.TimePartitioningType.DAY
    assert [(f.name, f.field_type) for f in cfg.schema] == [
        ("adsh", "STRING"),
        ("tag", "STRING"),
    ]
    fake_bq.load_table_from_file.return_value.result.assert_called_once()


def _make_quarter_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, content in members.items():
            zf.writestr(name, content)
    return buf.getvalue()


@responses.activate
def test_process_quarter_404_returns_false():
    responses.add(responses.HEAD, f"{ingest.BASE}/2026q4.zip", status=404)
    manifest = {}
    assert ingest.process_quarter("2026q4", manifest) is False
    assert manifest == {}


@responses.activate
def test_process_quarter_unchanged_manifest_skips_download():
    responses.add(
        responses.HEAD,
        f"{ingest.BASE}/2025q1.zip",
        status=200,
        headers={
            "Content-Length": "12345",
            "Last-Modified": "Wed, 02 Apr 2025 12:00:00 GMT",
        },
    )
    manifest = {
        "2025q1": {
            "content_length": "12345",
            "last_modified": "Wed, 02 Apr 2025 12:00:00 GMT",
        }
    }
    assert ingest.process_quarter("2025q1", manifest) is False
    assert len(responses.calls) == 1


@responses.activate
def test_process_quarter_downloads_stages_and_cleans_tmp(monkeypatch, tmp_path):
    monkeypatch.setattr(ingest, "WORK", tmp_path)
    fake_bkt = MagicMock()
    monkeypatch.setattr(ingest, "_get_bkt", lambda: fake_bkt)
    staged = []
    monkeypatch.setattr(
        ingest,
        "load_staging",
        lambda path, table, cols, fq: staged.append((path.name, table, cols, fq)),
    )
    payload = _make_quarter_zip(
        {
            "num.txt": b"adsh\ttag\n0001\tRevenues\n",
            "sub.txt": b"adsh\tcik\tname\n0001\t320193\tAPPLE\n",
            "tag.txt": b"tag\tversion\tcustom\nRevenues\tus-gaap/2025\t0\n",
        }
    )
    url = f"{ingest.BASE}/2025q1.zip"
    hdrs = {
        "Content-Length": str(len(payload)),
        "Last-Modified": "Wed, 02 Apr 2025 12:00:00 GMT",
    }
    responses.add(responses.HEAD, url, status=200, headers=hdrs)
    responses.add(responses.GET, url, status=200, body=payload)

    manifest = {}
    assert ingest.process_quarter("2025q1", manifest) is True
    assert manifest["2025q1"] == {
        "content_length": str(len(payload)),
        "last_modified": "Wed, 02 Apr 2025 12:00:00 GMT",
    }
    assert [c.args[0] for c in fake_bkt.blob.call_args_list] == [
        "raw/2025q1/num.txt",
        "raw/2025q1/sub.txt",
        "raw/2025q1/tag.txt",
    ]
    assert staged == [
        ("num.txt", "num_stg", ingest.NUM_COLS, dt.date(2025, 1, 1)),
        ("sub.txt", "sub_stg", ["adsh", "cik", "name"], dt.date(2025, 1, 1)),
        ("tag.txt", "tag_stg", ["tag", "version", "custom"], dt.date(2025, 1, 1)),
    ]
    assert not (tmp_path / "2025q1").exists()
    assert not (tmp_path / "2025q1.zip").exists()


@responses.activate
def test_process_quarter_empty_num_raises_and_still_cleans_tmp(monkeypatch, tmp_path):
    monkeypatch.setattr(ingest, "WORK", tmp_path)
    monkeypatch.setattr(ingest, "_get_bkt", lambda: MagicMock())
    payload = _make_quarter_zip(
        {
            "num.txt": b"",
            "sub.txt": b"adsh\tcik\n0001\t320193\n",
            "tag.txt": b"tag\tversion\nRevenues\tus-gaap/2025\n",
        }
    )
    url = f"{ingest.BASE}/2025q2.zip"
    responses.add(
        responses.HEAD,
        url,
        status=200,
        headers={
            "Content-Length": str(len(payload)),
            "Last-Modified": "Wed, 02 Jul 2025 12:00:00 GMT",
        },
    )
    responses.add(responses.GET, url, status=200, body=payload)

    manifest = {}
    with pytest.raises(RuntimeError, match="2025q2: num.txt extracted empty"):
        ingest.process_quarter("2025q2", manifest)
    assert manifest == {}
    assert not (tmp_path / "2025q2").exists()
    assert not (tmp_path / "2025q2.zip").exists()
