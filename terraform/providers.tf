# terraform/providers.tf
terraform {
  required_version = ">= 1.6"
  required_providers {
    google      = { source = "hashicorp/google", version = "~> 6.0" }
    google-beta = { source = "hashicorp/google-beta", version = "~> 6.0" }
  }
  backend "gcs" {
    # Literal on purpose: Terraform forbids variables, locals and interpolation
    # inside a backend block. ${var.project_id} here fails at `terraform init`
    # with "Variables not allowed". Hardcode it, or pass it at init time with
    # -backend-config="bucket=..." instead.
    bucket = "sec-edgar-gcp-01-tf-state"
    prefix = "sec-edgar/state"
  }
}

provider "google" {
  project               = var.project_id
  region                = var.region # default = "us-central1"
  user_project_override = true
  billing_project       = var.project_id
}

provider "google-beta" {
  project               = var.project_id
  region                = var.region
  user_project_override = true
  billing_project       = var.project_id
}
