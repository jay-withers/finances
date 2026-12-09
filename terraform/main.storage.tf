# One small JSON document read and written whole, so a blob rather than a table.
resource "azurerm_storage_account" "state" {
  # The data is irreplaceable, so prevent_destroy is set: remove it by hand to
  # destroy.
  #
  # checkov:skip=CKV_AZURE_206: LRS on purpose. LRS is already eleven nines of
  #   durability within the region; the realistic risk to this document is a bad
  #   write or an accidental delete, which versioning and the retention policies
  #   below cover and which geo-redundancy would not.
  # checkov:skip=CKV_AZURE_59: public network access stays enabled, for the same
  #   reason as the Key Vault — a scale-to-zero container app on a
  #   Consumption-only shared environment has neither a VNet to peer nor a
  #   static egress IP to allow.
  # checkov:skip=CKV_AZURE_33: no queues are used, so queue logging has nothing
  #   to log.
  # checkov:skip=CKV2_AZURE_1: platform-managed keys. A CMK needs a second Key
  #   Vault key, rotation and a managed identity grant on it, to protect one
  #   household's budget.
  # checkov:skip=CKV2_AZURE_33: no private endpoint, as above.
  # checkov:skip=CKV2_AZURE_47: public access as above.
  name                = local.names.storage_account
  resource_group_name = data.azurerm_resource_group.this.name
  location            = data.azurerm_resource_group.this.location

  account_tier             = "Standard"
  account_kind             = "StorageV2"
  account_replication_type = "LRS"

  min_tls_version                 = "TLS1_2"
  https_traffic_only_enabled      = true
  allow_nested_items_to_be_public = false
  public_network_access           = "Enabled"

  # Entra ID only: no key or SAS to leak, so `az storage blob` needs --auth-mode login.
  shared_access_key_enabled = false

  blob_properties {
    # Every save becomes a version: the app's only undo.
    versioning_enabled = true

    delete_retention_policy {
      days = 30
    }
    container_delete_retention_policy {
      days = 30
    }
  }

  lifecycle {
    prevent_destroy = true
  }

  tags = local.tags
}

# Also stops a portal or CLI delete. The pipeline can create it but not remove it.
resource "azurerm_management_lock" "state" {
  name       = "lock-${azurerm_storage_account.state.name}"
  scope      = azurerm_storage_account.state.id
  lock_level = "CanNotDelete"
  notes      = "The finances document: years of pot and ledger history that cannot be rebuilt. Remove with github-repos' manual-remove-lock."
}

# tflint-ignore: azurerm_resources_missing_prevent_destroy
resource "azurerm_storage_container" "state" {
  # No prevent_destroy: the account's lock and the retention policy cover it.
  #
  # checkov:skip=CKV2_AZURE_21: no blob read logging. It would land in the shared
  #   Log Analytics workspace, whose `daily_quota_gb` is split across every
  #   tenant on the platform — spent on recording that a page load read one file.
  name                  = "state"
  storage_account_id    = azurerm_storage_account.state.id
  container_access_type = "private"
}

# Scoped to the container; the scope is built by hand because the container's
# `id` is the data-plane URL, which a role assignment rejects.
resource "azurerm_role_assignment" "identity_state_contributor" {
  scope                = local.state_container_scope
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = azurerm_user_assigned_identity.this.principal_id
  # Without it the provider looks the principal up, which fails on a new identity.
  principal_type = "ServicePrincipal"
}

# For `finances import` and `finances show`, run locally against the real blob.
resource "azurerm_role_assignment" "deployer_state_contributor" {
  for_each = toset(var.key_vault_administrator_object_ids)

  scope                = local.state_container_scope
  role_definition_name = "Storage Blob Data Contributor"
  principal_id         = each.value
}
