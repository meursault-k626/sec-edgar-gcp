# modules/bigquery/outputs.tf
output "bi_reader_email" {
  value       = google_service_account.bi_reader.email
  description = "Grant this to Looker Studio (§12 step G11)."
}
