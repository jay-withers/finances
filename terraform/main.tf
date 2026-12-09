# Fixed in state: a new value would rename, and so replace, the vault and storage.
resource "random_string" "name_unique" {
  length  = 60
  special = false
  upper   = false
  numeric = true
}

resource "random_string" "name_unique_first_letter" {
  length  = 1
  special = false
  upper   = false
  numeric = false
}

moved {
  from = module.naming.random_string.main
  to   = random_string.name_unique
}

moved {
  from = module.naming.random_string.first_letter
  to   = random_string.name_unique_first_letter
}

# The resource group now lives in github-repos; data.tf looks it up by name.
removed {
  from = azurerm_resource_group.this

  lifecycle {
    destroy = false
  }
}
