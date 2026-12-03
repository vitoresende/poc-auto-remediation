# Terraform Infrastructure & Cloud Build / Firebase Deploy Guide

## Executive Summary

**What this Terraform stack provisions:**  
Automates 100% of the Google Cloud & Firebase infrastructure needed to host the **PoC Auto-Remediation Agent** on **Firebase Hosting + Cloud Run**, with secrets stored in a **single Google Cloud Secret** and deployments driven by **Cloud Build**:

- **APIs Enabled (`main.tf`):** Cloud Run, Cloud Build, Artifact Registry, Secret Manager, IAM, Cloud Resource Manager, and Firebase Hosting.
- **Artifact Registry (`main.tf`):** Docker repository (`poc-auto-remediation`) with a cleanup policy keeping the 5 most recent image versions.
- **Single Cloud Secret (`main.tf`):** Secret container `poc-auto-remediation-env` mounted read-only at `/secrets/.env` inside Cloud Run (secret *values* are uploaded via `gcloud` so credentials never touch `terraform.tfstate`).
- **Least-Privilege IAM (`iam.tf`):**
  - `poc-auto-remediation-runtime`: Cloud Run identity with `secretmanager.secretAccessor` scoped **only** to `poc-auto-remediation-env`.
  - `poc-auto-remediation-builder`: Cloud Build identity with `artifactregistry.writer` (scoped to this repo), `run.admin`, `logging.logWriter`, `storage.objectViewer`, and `iam.serviceAccountUser` (scoped **only** to the runtime SA).
- **Cloud Build GitHub Trigger (`cloudbuild.tf`):** Optional automated trigger executing [`../cloudbuild.yaml`](../cloudbuild.yaml) on every push to `main`.

---

## Step-by-Step Deployment

### 1. Authenticate `gcloud` & Application Default Credentials
```bash
gcloud auth login
gcloud auth application-default login
```

### 2. Configure Your Firebase / GCP Project ID
```bash
cd /home/vresende/Documents/vitoresende-dev/poc-auto-remediation/terraform
cp terraform.tfvars.example terraform.tfvars
```
Edit `terraform/terraform.tfvars` and set `project_id = "<your-firebase-project-id>"`.
*(Also update `.firebaserc` at the repo root with the same project ID).*

### 3. Provision Infrastructure with Terraform
```bash
terraform init
terraform plan
terraform apply
```
At the end, Terraform prints the exact ready-to-run commands in `outputs.next_steps`!

### 4. Upload Your `.env` File to the Single Cloud Secret (Zero Secrets in Git/tfstate)
From the repository root:
```bash
cd /home/vresende/Documents/vitoresende-dev/poc-auto-remediation
gcloud secrets versions add poc-auto-remediation-env \
  --project=<your-firebase-project-id> \
  --data-file=.env
```
*(Whenever you rotate or add a variable in `.env`, just re-run this single command and deploy a new revision.)*

### 5. Trigger Cloud Build (Deploys Both Cloud Run & Firebase Hosting Automatically)
```bash
gcloud builds submit \
  --project=<your-firebase-project-id> \
  --region=us-central1 \
  --service-account=projects/<your-firebase-project-id>/serviceAccounts/poc-auto-remediation-builder@<your-firebase-project-id>.iam.gserviceaccount.com \
  --config=cloudbuild.yaml \
  .
```
Verify the live deployment:
- Dashboard: `https://<your-firebase-project-id>.web.app/`
- Healthcheck: `https://<your-firebase-project-id>.web.app/health`
- Metrics: `https://<your-firebase-project-id>.web.app/api/remediation/metrics`

### 6. Point Sentry Webhook to Your Fixed Firebase URL
In Sentry (**Settings -> Developer Settings -> Custom Integrations -> Internal Integration**):
- **Webhook URL:** `https://<your-firebase-project-id>.web.app/api/webhooks/sentry?sync=true`
- **Webhooks:** Check **`error`** (`error.created`).

### 7. (Optional) Enable Automatic Cloud Build Deploys on `git push main`
1. In GCP Console, go to **Cloud Build -> Repositories** and connect `vitoresende/poc-auto-remediation` (GitHub).
2. In `terraform/terraform.tfvars`, set `enable_cloudbuild_trigger = true` (and `cloudbuild_v2_repository` if using 2nd-gen connections).
3. Run `terraform apply` again in `terraform/`.
