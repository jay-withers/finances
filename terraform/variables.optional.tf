variable "region" {
  description = "Region of everything. Domain mappings need one that supports them, as europe-west1 does."
  type        = string
  default     = "europe-west1"
}

variable "image_proxy" {
  description = "gcp-landingzone's Artifact Registry proxy of ghcr.io (its `repository` output): Cloud Run can't pull from ghcr.io itself."
  type        = string
  default     = "europe-west1-docker.pkg.dev/jaywithers-platform/ghcr"
}

variable "administrators" {
  description = "IAM members (e.g. `user:someone@example.com`) granted read and write on the state bucket's objects, for `make import`, `make show` and the migration."
  type        = set(string)
  default     = []
}

# --- the digest job -----------------------------------------------------------

variable "digest_cron_expression" {
  description = "When the reminder digest runs, in **UTC** (Cloud Scheduler is given `Etc/UTC`). The default is 17:00 UTC every Sunday: 18:00 UK time under BST, 17:00 under GMT, so anything that needs attention surfaces at the end of the weekend, ready for the week ahead, rather than waiting for a fixed date."
  type        = string
  default     = "0 17 * * 0"
}

# --- the custom domain --------------------------------------------------------

variable "custom_domain_name" {
  description = "Hostname of the service's hand-made domain mapping, the address `make url` prints and Google sign-in returns to. Empty uses the `run.app` address."
  type        = string
  default     = ""
}

# --- the nightly off-site backup ----------------------------------------------

variable "backup_bucket" {
  description = "The R2 bucket the backup job writes to (the cloudflare repo's `jw-app-backups`). Empty turns the backup job's selfcheck checks off, and its runs fail as not configured."
  type        = string
  default     = ""
}

variable "backup_r2_endpoint" {
  description = "The bucket's S3 endpoint, `https://<account id>.eu.r2.cloudflarestorage.com` (the cloudflare repo's `backup_bucket` output). Empty leaves the backup job failing until it is set."
  type        = string
  default     = ""
}

variable "backup_age_recipient" {
  description = "The owner's age public key (`age1...`). Every backup is encrypted to it, and its private half stays offline. Empty leaves the backup job failing until it is set."
  type        = string
  default     = ""

  validation {
    condition     = var.backup_age_recipient == "" || can(regex("^age1[0-9a-z]{58}$", var.backup_age_recipient))
    error_message = "An age X25519 public key: age1 followed by 58 lowercase letters and digits."
  }
}
