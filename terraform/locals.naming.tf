locals {
  # Resource names, written out rather than taken from the archived
  # Azure/naming/azurerm registry module. Each is that module's formula
  # (0.4.4, no prefix): `<abbreviation>-<project>-<environment>[-<workload>]`,
  # cut to the resource's length limit, so every name is byte-identical to the
  # one the module gave. Both parts are validated non-empty and lowercase, so
  # nothing needs the module's `compact` or `lower`.
  #
  # Container app names allow 32 characters and are cut silently, not
  # refused: `caj-finances-dev-digest` is 23. Check with `terraform console`
  # before renaming any part.
  name_suffix = "${var.project_name}-${var.environment}"

  # The module's `name_unique` suffix: four characters of its two random
  # strings (main.tf), first letter first so a name never starts with a
  # digit. Generated once and fixed in state.
  name_unique_part = substr("${random_string.name_unique_first_letter.result}${random_string.name_unique.result}", 0, 4)

  names = {
    container_app = substr("ca-${local.name_suffix}", 0, 32)
    # A job's name carries its workload: the platform's job-failure alert
    # splits on JobName_s.
    container_app_job_backup = substr("caj-${local.name_suffix}-backup", 0, 32)
    container_app_job_digest = substr("caj-${local.name_suffix}-digest", 0, 32)
    # Key Vault and storage account names are globally unique across every
    # Azure tenant, so these two carry the random part (`name_unique`).
    key_vault              = substr("kv-${local.name_suffix}-${local.name_unique_part}", 0, 24)
    resource_group         = substr("rg-${local.name_suffix}", 0, 90)
    storage_account        = substr("st${var.project_name}${var.environment}${local.name_unique_part}", 0, 24)
    user_assigned_identity = substr("uai-${local.name_suffix}", 0, 128)
  }
}
