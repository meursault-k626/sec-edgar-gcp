terraform {
  required_version = ">= 1.6"
  required_providers {
    google = { source = "hashicorp/google", version = "~> 6.0" }
  }
}

variable "project_id" { type = string }

provider "google" {
  project = var.project_id
  region  = "us-central1"
}

resource "google_storage_bucket" "tf_state" {
  name                        = "${var.project_id}-tf-state"
  location                    = "us-central1"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  versioning { enabled = true }
  lifecycle_rule {
    condition { num_newer_versions = 5 }
    action { type = "Delete" }
  }
}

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
  raw_bucket_name = module.storage.raw_bucket_name # <- cross-module wiring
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
