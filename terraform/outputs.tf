output "resource_group_name" {
  description = "This project's resource group."
  value       = data.azurerm_resource_group.this.name
}

# From ingress rather than `latest_revision_fqdn`, which changes every revision.
output "app_url" {
  description = "The application's stable HTTPS URL. Bookmark this one; it survives deploys."
  value       = "https://${azurerm_container_app.this.ingress[0].fqdn}"
}

output "container_app_name" {
  description = "Name of the container app, which `make deploy` passes to `az containerapp update`."
  value       = azurerm_container_app.this.name
}

output "backup_job_name" {
  description = "Name of the nightly backup job, for `make deploy` and for starting a run by hand with `az containerapp job start`."
  value       = azurerm_container_app_job.backup.name
}

output "backup_bucket" {
  description = "The backup job's R2 bucket, which `make deploy` sets on it alongside the image."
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

output "digest_job_name" {
  description = "Name of the reminder digest job, for `make deploy` and for starting a run by hand with `az containerapp job start`."
  value       = azurerm_container_app_job.digest.name
}

output "key_vault_name" {
  description = "Key Vault name, for populating APP-PASSCODE, RESEND-API-KEY and DIGEST-EMAIL-TO with `az keyvault secret set` — see `make secrets`."
  value       = azurerm_key_vault.this.name
}

output "identity_client_id" {
  description = "Client ID of the workload identity, which both workloads receive as `AZURE_CLIENT_ID` and use to reach Key Vault and the document."
  value       = azurerm_user_assigned_identity.this.client_id
}

# `make deploy` pushes this, since `common_env` is under ignore_changes.
output "state_container_url" {
  description = "Blob container holding the finances document, for `make deploy` and for `finances import` run locally."
  value       = "${azurerm_storage_account.state.primary_blob_endpoint}${azurerm_storage_container.state.name}"
}

# --- the custom domain --------------------------------------------------------
#
# Both empty when var.custom_domain_name is unset.

output "custom_domain_url" {
  description = "The bound custom domain, if var.custom_domain_name is set. Empty otherwise."
  value       = var.custom_domain_name != "" ? "https://${var.custom_domain_name}" : ""
}

output "custom_domain_verification_id" {
  description = "Domain verification ID, published as the `asuid.<label>` TXT record before apply."
  value       = azurerm_container_app.this.custom_domain_verification_id
  sensitive   = true
}
