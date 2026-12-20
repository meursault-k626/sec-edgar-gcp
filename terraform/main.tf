# terraform/main.tf

locals {
  apis = [
    "storage.googleapis.com",
    "bigquery.googleapis.com",
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "secretmanager.googleapis.com",
    "workflows.googleapis.com",
    "cloudscheduler.googleapis.com",
    "dataform.googleapis.com",
    "billingbudgets.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "sts.googleapis.com",
  ]
}

resource "google_project_service" "apis" {
  for_each = toset(local.apis)
  project  = var.project_id
  service  = each.value

  # Leave the APIs on if the stack is torn down: disabling them can orphan
  # resources in other projects that share the service, and re-enabling is slow.
  disable_on_destroy         = false
  disable_dependent_services = false
}

# Every module depends on the APIs. Without the explicit depends_on, Terraform
# starts creating resources before enablement propagates and the first apply
# fails with "API has not been used in project ... before or it is disabled".
module "storage" {
  source     = "./modules/storage"
  project_id = var.project_id
  region     = var.region
  depends_on = [google_project_service.apis]
}

module "bigquery" {
  source     = "./modules/bigquery"
  project_id = var.project_id
  region     = var.region
  depends_on = [google_project_service.apis]
}

module "compute" {
  source          = "./modules/compute"
  project_id      = var.project_id
  region          = var.region
  raw_bucket_name = module.storage.raw_bucket_name
  sec_user_agent  = var.sec_user_agent
  depends_on      = [google_project_service.apis, module.bigquery]
}

module "orchestration" {
  source                     = "./modules/orchestration"
  project_id                 = var.project_id
  region                     = var.region
  raw_bucket_name            = module.storage.raw_bucket_name
  github_repo_url            = var.github_repo_url
  dataform_git_pat_secret_id = module.compute.dataform_git_pat_secret_id
  depends_on                 = [google_project_service.apis, module.compute]
}

module "budgets" {
  source             = "./modules/budgets"
  billing_account_id = var.billing_account_id
  project_number     = var.project_number
  depends_on         = [google_project_service.apis]
}


module "cicd" {
  source             = "./modules/cicd"
  project_id         = var.project_id
  billing_account_id = var.billing_account_id
  github_repo        = trimsuffix(trimprefix(var.github_repo_url, "https://github.com/"), ".git")
  depends_on         = [google_project_service.apis]
}