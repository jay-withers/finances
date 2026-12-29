output "project_id" {
  description = "The project, for `gcloud` and for `GCP_PROJECT` when the CLI runs locally."
  value       = var.project_id
}

output "region" {
  description = "Region of the service and jobs."
  value       = var.region
}

output "image_repository" {
  description = "The app's image, untagged, as Cloud Run pulls it through the proxy."
  value       = local.image_repository
}

output "service_name" {
  description = "The Cloud Run service, which `make deploy` updates."
  value       = google_cloud_run_v2_service.this.name
}

output "job_digest_name" {
  description = "The weekly reminder digest job."
  value       = google_cloud_run_v2_job.digest.name
}

output "job_backup_name" {
  description = "The nightly backup job."
  value       = google_cloud_run_v2_job.backup.name
}

output "app_url" {
  description = "The service's own `run.app` URL, which works whatever DNS says."
  value       = google_cloud_run_v2_service.this.uri
}

output "public_url" {
  description = "Where people open the app: the custom domain when one is set, else the `run.app` URL. `make deploy` tells the service, for Google sign-in."
  value       = local.public_url
}

# Pushed by `make deploy`: the env they are set in is under `ignore_changes`.
output "state_bucket" {
  description = "The bucket holding the document."
  value       = google_storage_bucket.state.name
}

output "backup_bucket" {
  description = "The backup job's R2 bucket, which `make deploy` sets on it."
  value       = var.backup_bucket
}

output "backup_r2_endpoint" {
  description = "The backup bucket's S3 endpoint, which `make deploy` sets on the backup job."
  value       = var.backup_r2_endpoint
}

output "backup_age_recipient" {
  description = "The owner's age public key, which `make deploy` sets on the backup job."
  value       = var.backup_age_recipient
}
