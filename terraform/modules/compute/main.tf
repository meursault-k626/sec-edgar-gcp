resource "google_secret_manager_secret" "fred_api_key" {
  secret_id = "fred-api-key"
  replication {
    auto {}
  }
}

resource "google_secret_manager_secret" "dataform_git_pat" {
  secret_id = "dataform-git-pat"
  replication {
    auto {}
  }
}

resource "google_service_account" "ingest_sa" {
  account_id   = "sec-ingest-job"
  display_name = "SEC Cloud Run Ingestion Job"
}

resource "google_storage_bucket_iam_member" "ingest_gcs_admin" {
  bucket = var.raw_bucket_name
  role   = "roles/storage.objectAdmin"
  member = "serviceAccount:${google_service_account.ingest_sa.email}"
}

resource "google_secret_manager_secret_iam_member" "ingest_fred_secret" {
  secret_id = google_secret_manager_secret.fred_api_key.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.ingest_sa.email}"
}

resource "google_bigquery_dataset_iam_member" "ingest_staging_editor" {
  dataset_id = "sec_staging"
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.ingest_sa.email}"
}

resource "google_project_iam_member" "ingest_bq_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.ingest_sa.email}"
}

resource "google_cloud_run_v2_job" "sec_ingest" {
  name     = "sec-edgar-ingest"
  location = var.region

  # Provider default is true, which blocks every replace with
  # "cannot destroy job without setting deletion_protection=false".
  # This job holds no state - it reads SEC filings and writes to GCS/BQ -
  # so a replace is always safe, and image/env changes force one.
  deletion_protection = false

  template {
    task_count = 1
    template {
      service_account = google_service_account.ingest_sa.email
      timeout         = "3600s" # 1h ceiling for initial 24-quarter backfill; monthly runs take ~10s
      max_retries     = 1

      containers {
        image = "${var.region}-docker.pkg.dev/${var.project_id}/sec-ingest/ingest:latest"
        resources {
          limits = {
            cpu    = "1"
            memory = "2Gi" # Safe because we stream 1 quarter at a time & rm -rf
          }
        }
        env {
          name  = "GCS_BUCKET"
          value = var.raw_bucket_name
        }
        env {
          name  = "BQ_PROJECT"
          value = var.project_id
        }
        env {
          name  = "GCS_BUCKET"
          value = var.raw_bucket_name
        }
        env {
          name  = "START_YEAR"
          value = "2025" # 7-quarter validation baseline (§10); change to "2021" for full backfill
        }
        env {
          name  = "SEC_USER_AGENT"
          value = var.sec_user_agent
        }
        env {
          name = "FRED_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.fred_api_key.secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }
}
