variable "project_id" {
  description = "Firebase / Google Cloud Project ID where all resources will be provisioned."
  type        = string
}

variable "region" {
  description = "GCP region for Artifact Registry and Cloud Run (must match firebase.json)."
  type        = string
  default     = "us-central1"
}

variable "service_name" {
  description = "Cloud Run service name and Artifact Registry repository ID."
  type        = string
  default     = "poc-auto-remediation"
}

variable "secret_name" {
  description = "Single Google Cloud Secret Manager ID storing the runtime .env payload."
  type        = string
  default     = "poc-auto-remediation-env"
}

variable "github_owner" {
  description = "GitHub repository owner (username or organization)."
  type        = string
  default     = "vitoresende"
}

variable "github_repo" {
  description = "GitHub repository name."
  type        = string
  default     = "poc-auto-remediation"
}

variable "github_branch_regex" {
  description = "Regex matching the GitHub branch that triggers automatic Cloud Build deploys."
  type        = string
  default     = "^main$"
}

variable "enable_cloudbuild_trigger" {
  description = "Set to true after connecting your GitHub repository in GCP Cloud Build Console."
  type        = bool
  default     = false
}

variable "cloudbuild_v2_repository" {
  description = "Optional Cloud Build 2nd-gen repository resource ID (projects/<id>/locations/<region>/connections/<conn>/repositories/<repo>). Leave empty to use 1st-gen GitHub connection."
  type        = string
  default     = ""
}

variable "container_memory" {
  description = "Memory limit for the Cloud Run container."
  type        = string
  default     = "512Mi"
}

variable "container_cpu" {
  description = "vCPU allocation for the Cloud Run container."
  type        = string
  default     = "1"
}

variable "min_instances" {
  description = "Minimum Cloud Run instances (0 scales to zero for lowest cost)."
  type        = number
  default     = 0
}

variable "max_instances" {
  description = "Maximum Cloud Run instances."
  type        = number
  default     = 3
}
