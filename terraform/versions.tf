terraform {
  required_version = ">= 1.9"

  # Partial: init -backend-config=backends/<env>.hcl, or -backend=false.
  backend "azurerm" {}

  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "~> 5.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.0"
    }
  }
}

provider "azurerm" {
  features {
    resource_group {
      # Or destroy fails on anything Azure parks in the group.
      prevent_deletion_if_contains_resources = false
    }

    key_vault {
      purge_soft_delete_on_destroy = true
    }
  }

  use_oidc = true
}
