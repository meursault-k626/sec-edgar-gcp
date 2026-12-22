resource "google_service_account" "orch_sa" {
  account_id   = "sec-orchestrator"
  display_name = "SEC Monthly Workflows & Scheduler SA"
}

resource "google_project_iam_member" "orch_roles" {
  for_each = toset([
    "roles/run.invoker",       # Execute sec-edgar-ingest Cloud Run Job
    "roles/run.viewer",        # Poll Cloud Run long-running operations (run.operations.get)
    "roles/dataform.editor",   # Create compilationResults & workflowInvocations
    "roles/workflows.invoker", # Cloud Scheduler -> Workflows trigger
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.orch_sa.email}"
}

resource "google_storage_bucket_iam_member" "orch_read_summary" {
  bucket = var.raw_bucket_name
  role   = "roles/storage.objectViewer"
  member = "serviceAccount:${google_service_account.orch_sa.email}"
}

# Provision the Dataform service agent explicitly and grant least-privilege IAM
resource "google_project_service_identity" "dataform_sa" {
  provider = google-beta
  project  = var.project_id
  service  = "dataform.googleapis.com"
}

resource "google_secret_manager_secret_iam_member" "dataform_git_pat_access" {
  secret_id = var.dataform_git_pat_secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_project_service_identity.dataform_sa.email}"
}

# Custom SA that actually runs BigQuery jobs for Dataform (required under strict act-as mode)
resource "google_service_account" "dataform_runner" {
  account_id   = "sec-dataform-runner"
  display_name = "SEC Dataform BigQuery Runner"
}

# Let Dataform's service agent borrow the custom runner badge
resource "google_service_account_iam_member" "dataform_agent_act_as" {
  for_each = toset([
    "roles/iam.serviceAccountUser",
    "roles/iam.serviceAccountTokenCreator",
  ])
  service_account_id = google_service_account.dataform_runner.name
  role               = each.value
  member             = "serviceAccount:${google_project_service_identity.dataform_sa.email}"
}

# Let Cloud Workflows (sec-orchestrator) authorize the custom runner badge on monthly runs
resource "google_service_account_iam_member" "orch_act_as_dataform_runner" {
  service_account_id = google_service_account.dataform_runner.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.orch_sa.email}"
}

resource "google_project_iam_member" "dataform_bq_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = "serviceAccount:${google_service_account.dataform_runner.email}"
}

resource "google_bigquery_dataset_iam_member" "dataform_bq_editor" {
  for_each   = toset(["sec_staging", "sec_bronze", "sec_quarantine", "sec_silver", "sec_gold", "sec_star", "sec_mart"])
  dataset_id = each.value
  role       = "roles/bigquery.dataEditor"
  member     = "serviceAccount:${google_service_account.dataform_runner.email}"
}

resource "google_workflows_workflow" "monthly_pipeline" {
  name            = "sec-edgar-monthly-pipeline"
  region          = var.region
  service_account = google_service_account.orch_sa.email
  source_contents = file("${path.root}/../workflows/monthly_pipeline.yaml")
}

resource "google_cloud_scheduler_job" "monthly_trigger" {
  name      = "sec-edgar-monthly-run"
  region    = var.region
  schedule  = "0 6 1 * *" # 1st of every month at 06:00 UTC (12x/year)
  time_zone = "UTC"

  http_target {
    http_method = "POST"
    uri         = "https://workflowexecutions.googleapis.com/v1/${google_workflows_workflow.monthly_pipeline.id}/executions"
    oauth_token {
      service_account_email = google_service_account.orch_sa.email
    }
  }
}

# Dataform (uses google-beta provider)
resource "google_dataform_repository" "sec_repo" {
  provider        = google-beta
  name            = "sec-edgar-gcp"
  region          = var.region
  service_account = google_service_account.dataform_runner.email

  git_remote_settings {
    url                                 = var.github_repo_url # https://github.com/meursault-k626/sec-edgar-gcp.git
    default_branch                      = "main"
    authentication_token_secret_version = "projects/${var.project_id}/secrets/${var.dataform_git_pat_secret_id}/versions/latest"
  }

  depends_on = [google_service_account_iam_member.dataform_agent_act_as]
}

resource "google_dataform_repository_release_config" "prod" {
  provider      = google-beta
  project       = var.project_id
  region        = var.region
  repository    = google_dataform_repository.sec_repo.name
  name          = "prod"
  git_commitish = "main"

  code_compilation_config {
    default_database = var.project_id
    default_schema   = "sec_gold"
    default_location = var.region
    assertion_schema = "sec_quarantine"
  }
}
