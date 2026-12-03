locals {
  required_apis = [
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "cloudresourcemanager.googleapis.com",
    "firebasehosting.googleapis.com",
    "iam.googleapis.com",
    "run.googleapis.com",
    "secretmanager.googleapis.com",
  ]
}

data "google_project" "this" {
  project_id = var.project_id
}

# 1. Enable all required Google Cloud & Firebase APIs
resource "google_project_service" "required_apis" {
  for_each = toset(local.required_apis)

  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

# 2. Artifact Registry Docker Repository (with retention cleanup to stay in Free Tier)
resource "google_artifact_registry_repository" "docker_repo" {
  project       = var.project_id
  location      = var.region
  repository_id = var.service_name
  description   = "Docker images for the PoC Auto-Remediation Agent (Sentry -> GitHub)"
  format        = "DOCKER"

  cleanup_policies {
    id     = "delete-older-images"
    action = "DELETE"

    condition {
      older_than = "86400s"
    }
  }

  cleanup_policies {
    id     = "keep-latest-image"
    action = "KEEP"

    most_recent_versions {
      keep_count = 1
    }
  }

  depends_on = [google_project_service.required_apis]
}

# 3. Single Cloud Secret Manager Container for Runtime `.env` Variables
#    NOTE: Secret *values* are intentionally NOT managed by Terraform so credentials
#    never enter `terraform.tfstate`. Upload values via `gcloud secrets versions add`.
resource "google_secret_manager_secret" "app_env" {
  project   = var.project_id
  secret_id = var.secret_name

  labels = {
    app        = "poc-auto-remediation"
    managed_by = "terraform"
  }

  replication {
    auto {}
  }

  depends_on = [google_project_service.required_apis]
}
