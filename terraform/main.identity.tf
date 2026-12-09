# Per-project rather than shared: it can read the passcode and write the finances.
resource "azurerm_user_assigned_identity" "this" {
  name                = local.names.user_assigned_identity
  resource_group_name = data.azurerm_resource_group.this.name
  location            = data.azurerm_resource_group.this.location
  tags                = local.tags
}
