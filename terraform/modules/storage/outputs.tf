# modules/storage/outputs.tf — compute and orchestration both need the bucket name
output "raw_bucket_name" {
  value       = google_storage_bucket.sec_raw.name
  description = "Raw landing bucket; consumed by modules/compute and modules/orchestration."
}
