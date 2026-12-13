output "dataform_git_pat_secret_id" {
  value = google_secret_manager_secret.dataform_git_pat.secret_id
}

output "ingest_job_name" {
  value = google_cloud_run_v2_job.sec_ingest.name
}
