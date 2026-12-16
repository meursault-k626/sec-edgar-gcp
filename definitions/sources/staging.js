// External staging tables loaded by ingest/ingest.py into BigQuery sec_staging.
// Declared here so Dataform resolves ${ref("sec_staging", "...")} at compile time.
const stagingTables = [
  "num_stg",
  "sub_stg",
  "tag_stg",
  "fx_daily_stg",
  "fx_monthly_stg",
  "fx_ecb_stg",
  "company_tickers_stg",
  "sic_codes_stg",
];

stagingTables.forEach((name) => {
  declare({
    schema: "sec_staging",
    name,
  });
});
