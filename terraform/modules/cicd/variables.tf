variable "project_id" { type = string }
variable "billing_account_id" { type = string }
variable "github_repo" {
  type        = string
  description = "GitHub repository in 'owner/repo format (no URL/.git)"
}
