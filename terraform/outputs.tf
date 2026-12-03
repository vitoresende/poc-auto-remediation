output "project_id" {
  description = "Configured GCP / Firebase Project ID."
  value       = var.project_id
}

output "project_number" {
  description = "Numeric GCP Project Number."
  value       = data.google_project.this.number
}

output "artifact_registry_image_base" {
  description = "Docker image URI prefix in Artifact Registry."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.docker_repo.repository_id}/${var.service_name}"
}

output "secret_manager_secret_id" {
  description = "Full resource ID of the single Cloud Secret storing .env variables."
  value       = google_secret_manager_secret.app_env.id
}

output "runtime_service_account_email" {
  description = "Dedicated Cloud Run runtime Service Account email."
  value       = google_service_account.runtime.email
}

output "builder_service_account_email" {
  description = "Dedicated Cloud Build deployer Service Account email."
  value       = google_service_account.builder.email
}

output "next_steps" {
  description = "Ready-to-run commands after `terraform apply` to upload .env secret and run full Cloud Build deploy (Cloud Run + Firebase Hosting)."
  value = {
    upload_secret = "gcloud secrets versions add ${var.secret_name} --project=${var.project_id} --data-file=.env"
    deploy_all    = "gcloud builds submit --project=${var.project_id} --region=${var.region} --service-account=projects/${var.project_id}/serviceAccounts/${google_service_account.builder.email} --config=cloudbuild.yaml ."
    dashboard_url = "https://${var.project_id}.web.app/"
    webhook_url   = "https://${var.project_id}.web.app/api/webhooks/sentry?sync=true"
  }
}
