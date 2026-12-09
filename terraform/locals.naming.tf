locals {
  # Written out from the archived Azure/naming module's formula, so every name
  # is byte-identical to the one it gave. Names are cut to length silently, so
  # check with `terraform console` before renaming any part.
  name_suffix = "${var.project_name}-${var.environment}"

  # The module's unique suffix, first letter first so a name never starts with a digit.
  name_unique_part = substr("${random_string.name_unique_first_letter.result}${random_string.name_unique.result}", 0, 4)

  names = {
    container_app = substr("ca-${local.name_suffix}", 0, 32)
    # The workload suffix is how the job-failure alert finds a job.
    container_app_job_backup = substr("caj-${local.name_suffix}-backup", 0, 32)
    container_app_job_digest = substr("caj-${local.name_suffix}-digest", 0, 32)
    # Globally unique names, hence the random part.
    key_vault              = substr("kv-${local.name_suffix}-${local.name_unique_part}", 0, 24)
    resource_group         = substr("rg-${local.name_suffix}", 0, 90)
    storage_account        = substr("st${var.project_name}${var.environment}${local.name_unique_part}", 0, 24)
    user_assigned_identity = substr("uai-${local.name_suffix}", 0, 128)
  }
}
