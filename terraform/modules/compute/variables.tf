variable "project_id" { type = string }
variable "region" { type = string }
variable "raw_bucket_name" {
  type        = string
  description = "From module.storage; the job needs objectAdmin on it."
}
variable "sec_user_agent" {
  type        = string
  description = "SEC EDGAR User-Agent header ('AppName email@domain.com')."
}