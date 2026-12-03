# ==============================================================================
# Least-Privilege Service Accounts & IAM Bindings
# ==============================================================================

# 1. Dedicated Cloud Run Runtime Service Account
resource "google_service_account" "runtime" {
  project      = var.project_id
  account_id   = "${var.service_name}-runtime"
  display_name = "PoC Auto-Remediation Cloud Run Runtime SA"
  description  = "Runtime identity for the FastAPI Cloud Run service; only reads the app Cloud Secret."

  depends_on = [google_project_service.required_apis]
}

# Grant Runtime SA read-only access strictly to the single `.env` Cloud Secret
resource "google_secret_manager_secret_iam_member" "runtime_secret_accessor" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.app_env.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime.email}"
}

# 2. Dedicated Cloud Build Deployer Service Account
resource "google_service_account" "builder" {
  project      = var.project_id
  account_id   = "${var.service_name}-builder"
  display_name = "PoC Auto-Remediation Cloud Build Deployer SA"
  description  = "Build and deploy identity used by Cloud Build triggers and manual submissions."

  depends_on = [google_project_service.required_apis]
}

# Allow Builder SA to push container images strictly to this Artifact Registry repository
resource "google_artifact_registry_repository_iam_member" "builder_ar_writer" {
  project    = var.project_id
  location   = google_artifact_registry_repository.docker_repo.location
  repository = google_artifact_registry_repository.docker_repo.name
  role       = "roles/artifactregistry.writer"
  member     = "serviceAccount:${google_service_account.builder.email}"
}

# Allow Builder SA to deploy Cloud Run revisions
resource "google_project_iam_member" "builder_run_admin" {
  project = var.project_id
  role    = "roles/run.admin"
  member  = "serviceAccount:${google_service_account.builder.email}"
}

# Allow Builder SA to write build logs to Cloud Logging
resource "google_project_iam_member" "builder_log_writer" {
  project = var.project_id
  role    = "roles/logging.logWriter"
  member  = "serviceAccount:${google_service_account.builder.email}"
}

# Allow Builder SA to attach ONLY the dedicated Runtime SA to Cloud Run revisions
resource "google_service_account_iam_member" "builder_act_as_runtime" {
  service_account_id = google_service_account.runtime.name
  role               = "roles/iam.serviceAccountUser"
  member             = "serviceAccount:${google_service_account.builder.email}"
}

# Allow Builder SA to access source tarballs uploaded by `gcloud builds submit`
resource "google_project_iam_member" "builder_storage_viewer" {
  project = var.project_id
  role    = "roles/storage.objectViewer"
  member  = "serviceAccount:${google_service_account.builder.email}"
}

# Allow Builder SA to deploy Firebase Hosting rewrites directly from Cloud Build (using GCP ADC)
resource "google_project_iam_member" "builder_firebase_hosting_admin" {
  project = var.project_id
  role    = "roles/firebasehosting.admin"
  member  = "serviceAccount:${google_service_account.builder.email}"
}

resource "google_project_iam_member" "builder_service_usage_consumer" {
  project = var.project_id
  role    = "roles/serviceusage.serviceUsageConsumer"
  member  = "serviceAccount:${google_service_account.builder.email}"
}
