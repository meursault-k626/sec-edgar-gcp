output "wif_provider_name" {
  value       = google_iam_workload_identity_pool_provider.github.name
  description = "Full resource name for GitHub secret GCP_WIF_PROVIDER."
}

output "cd_service_account_email" {
  value       = google_service_account.cd_sa.email
  description = "Service account email for GitHub secret GCP_CD_SA."
}