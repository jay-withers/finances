locals {
  # dev-containers' placeholder answers 200 on every path on `$PORT`. `make deploy`
  # owns the image after the first apply, so a replaced service or job needs one.
  placeholder_image = "${var.image_proxy}/jay-withers/dev-containers/placeholder:latest"
  image_repository  = "${var.image_proxy}/jay-withers/finances/finances"

  port = 8000

  # Every one, optional ones too: with access granted per secret, reading a
  # missing one is PermissionDenied, which the app raises. Values are set by hand.
  secret_ids = toset([
    "APP-PASSCODE",
    "BACKUP-AGE-DRILL-KEY",
    "DIGEST-EMAIL-TO",
    "GOOGLE-SIGN-IN",
    "MCP-TOKEN",
    "R2-ACCESS-KEY-ID",
    "R2-SECRET-ACCESS-KEY",
    "RESEND-API-KEY",
    "SENTRY-DSN",
  ])

  # Not in the service's own env: it may be the service's address, which is a cycle.
  # `make deploy` sets it there.
  public_url = var.custom_domain_name != "" ? "https://${var.custom_domain_name}" : google_cloud_run_v2_service.this.uri

  # IMAGE_TAG is set by `make deploy`: the placeholder has no release tag.
  common_env = {
    ENVIRONMENT  = var.environment
    GCP_PROJECT  = var.project_id
    STATE_BUCKET = google_storage_bucket.state.name
  }

  backup_env = merge(local.common_env, {
    BACKUP_BUCKET        = var.backup_bucket
    BACKUP_R2_ENDPOINT   = var.backup_r2_endpoint
    BACKUP_AGE_RECIPIENT = var.backup_age_recipient
  })

  # Each job's env carries its name as CONTAINER_APP_JOB_NAME: the placeholder
  # exits, rather than serving until the task times out, only when it sees that.
  job_names = {
    digest = "finances-digest"
    backup = "finances-backup"
  }
}
