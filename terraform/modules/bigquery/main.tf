locals {
  datasets = ["sec_staging", "sec_bronze", "sec_quarantine", "sec_silver", "sec_gold", "sec_star", "sec_mart"]
}

resource "google_bigquery_dataset" "medallion" {
  for_each   = toset(local.datasets)
  dataset_id = each.value
  location   = var.region # us-central1 (must match GCS bucket for zero-egress loads)
}

# Dedicated read-only service account for Looker Studio / Looker
resource "google_service_account" "bi_reader" {
  account_id   = "sec-bi-reader"
  display_name = "SEC Data Mart BI Reader (Looker)"
}

# Grant read-only ONLY on sec_star and sec_mart (never staging/bronze/silver)
resource "google_bigquery_dataset_iam_member" "bi_mart_viewer" {
  for_each   = toset(["sec_star", "sec_mart"])
  dataset_id = google_bigquery_dataset.medallion[each.value].dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = "serviceAccount:${google_service_account.bi_reader.email}"
}

resource "google_project_iam_member" "bi_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.bi_reader.email}"
}
