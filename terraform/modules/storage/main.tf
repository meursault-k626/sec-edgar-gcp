resource "google_storage_bucket" "sec_raw" {
  name                        = "${var.project_id}-sec-raw"
  location                    = var.region
  storage_class               = "STANDARD"
  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  # Keep versioning OFF on raw/ to avoid paying double for revised 15 GB quarters
  versioning { enabled = false }
}

resource "google_artifact_registry_repository" "ingest_repo" {
  location               = var.region
  repository_id          = "sec-ingest"
  format                 = "DOCKER"
  cleanup_policy_dry_run = false

  # Delete untagged layers + keep only the 2 most recent images (<400 MB total = $0 free tier)
  cleanup_policies {
    id     = "delete-untagged"
    action = "DELETE"
    condition { tag_state = "UNTAGGED" }
  }
  cleanup_policies {
    id     = "keep-last-two"
    action = "KEEP"
    most_recent_versions { keep_count = 2 }
  }
}

