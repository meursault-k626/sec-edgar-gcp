variable "project_id" { type = string }

variable "project_number" {
  type        = string
  description = "Numeric project number from §3 step 5; required by the budget filter."
}

variable "billing_account_id" {
  type        = string
  description = "Format 01XXXX-XXXXXX-XXXXXX, from `gcloud billing accounts list`."
}

variable "github_repo_url" {
  type        = string
  description = "https://github.com/meursault-k626/sec-edgar-gcp.git — Dataform Git remote."
}

variable "region" {
  type    = string
  default = "us-central1"
}
variable "sec_user_agent" {
  type        = string
  description = "SEC EDGAR User-Agent header ('AppName email@domain.com')."
}