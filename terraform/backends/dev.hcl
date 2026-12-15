#   terraform init -backend-config=backends/dev.hcl
#
# The container must exist before the first init; see the README.
resource_group_name  = "rg-tfstate-shared"
storage_account_name = "sttfsharedjw2"
container_name       = "finances"
key                  = "dev.terraform.tfstate"

use_oidc         = true
use_azuread_auth = true
