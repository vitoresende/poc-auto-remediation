# ==============================================================================
# Cloud Build GitHub Push Trigger (Automated Deploy on `main`)
# ==============================================================================
# Enable after connecting your GitHub repository in GCP Console -> Cloud Build -> Repositories.

resource "google_cloudbuild_trigger" "deploy_main" {
  count = var.enable_cloudbuild_trigger ? 1 : 0

  project         = var.project_id
  location        = var.region
  name            = "${var.service_name}-deploy-main"
  description     = "Automatically build and deploy ${var.service_name} to Cloud Run on push to ${var.github_branch_regex}."
  service_account = google_service_account.builder.id
  filename        = "cloudbuild.yaml"

  dynamic "github" {
    for_each = var.cloudbuild_v2_repository == "" ? [1] : []
    content {
      owner = var.github_owner
      name  = var.github_repo
      push {
        branch = var.github_branch_regex
      }
    }
  }

  dynamic "repository_event_config" {
    for_each = var.cloudbuild_v2_repository != "" ? [1] : []
    content {
      repository = var.cloudbuild_v2_repository
      push {
        branch = var.github_branch_regex
      }
    }
  }

  substitutions = {
    _REGION        = var.region
    _SERVICE_NAME  = var.service_name
    _AR_REPO       = var.service_name
    _SECRET_NAME   = var.secret_name
    _RUNTIME_SA    = google_service_account.runtime.account_id
    _MEMORY        = var.container_memory
    _CPU           = var.container_cpu
    _MIN_INSTANCES = tostring(var.min_instances)
    _MAX_INSTANCES = tostring(var.max_instances)
  }

  depends_on = [
    google_project_service.required_apis,
    google_artifact_registry_repository_iam_member.builder_ar_writer,
    google_project_iam_member.builder_run_admin,
    google_project_iam_member.builder_log_writer,
    google_service_account_iam_member.builder_act_as_runtime,
  ]
}
