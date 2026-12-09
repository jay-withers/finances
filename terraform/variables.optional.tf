variable "project_name" {
  description = "Short name for this project, used in every resource name (locals.naming.tf)."
  type        = string
  default     = "finances"

  validation {
    # `caj-<project>-<env>-digest` must fit 32 characters; names truncate silently.
    condition     = can(regex("^[a-z][a-z0-9]{1,14}$", var.project_name))
    error_message = "project_name must be 2-15 lowercase alphanumerics starting with a letter."
  }
}

variable "tags" {
  description = "Tags merged over the defaults in locals.tf."
  type        = map(string)
  default     = {}
}

# --- the shared platform ------------------------------------------------------
#
# Resolved by name rather than from the platform's state.

variable "platform_resource_group_name" {
  description = "Resource group holding the shared Container Apps environment."
  type        = string
  default     = "rg-platform-dev"
}

variable "platform_environment_name" {
  description = "Name of the shared Container Apps environment this app runs on."
  type        = string
  default     = "cae-platform-dev"
}

variable "platform_app_insights_name" {
  description = "Name of the shared Application Insights instance the app reports telemetry to."
  type        = string
  default     = "appi-platform-dev"
}

# --- the digest job -----------------------------------------------------------

variable "digest_cron_expression" {
  description = "When the reminder digest runs, in **UTC** — Container Apps jobs have no timezone setting. The default is 17:00 UTC every Sunday: 18:00 UK time under BST, 17:00 under GMT, so anything that needs attention surfaces at the end of the weekend, ready for the week ahead, rather than waiting for a fixed date."
  type        = string
  default     = "0 17 * * 0"
}

# --- the custom domain --------------------------------------------------------

variable "custom_domain_name" {
  description = "Hostname to bind to the app with a free Azure-managed certificate, e.g. `finances.jaywithers.uk`. Empty creates neither the certificate nor the binding; the default `*.azurecontainerapps.io` URL always works either way. The CNAME (to that default FQDN) and the `asuid.<label>` TXT record (holding `custom_domain_verification_id`) must already resolve before apply, because Azure validates both during issuance — `make dns` prints them."
  type        = string
  default     = ""

  validation {
    # An apex can't be a CNAME, the only validation method used here.
    condition     = var.custom_domain_name == "" || length(split(".", var.custom_domain_name)) > 2
    error_message = "custom_domain_name must be a subdomain, not an apex domain: validation is by CNAME, which an apex record cannot hold."
  }
}

# --- the nightly off-Azure backup ---------------------------------------------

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
