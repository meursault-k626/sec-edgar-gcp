variable "project_id" { type = string }
variable "region" { type = string }
variable "raw_bucket_name" {
  type        = string
  description = "From module.storage; the job needs objectAdmin on it."
}
