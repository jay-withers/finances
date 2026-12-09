# A job here rather than a workflow: this identity already reads the document.
resource "azurerm_container_app_job" "backup" {
  name                         = local.names.container_app_job_backup
  container_app_environment_id = data.azurerm_container_app_environment.platform.id
  resource_group_name          = data.azurerm_resource_group.this.name

  workload_profile_name = "Consumption"
  location              = data.azurerm_resource_group.this.location

  # Mostly cold start; a retry writes a second copy under its own dated key.
  replica_timeout_in_seconds = 300
  replica_retry_limit        = 1

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.this.id]
  }

  schedule_trigger_config {
    # 02:45 UTC, so the apps' backups don't cold-start together.
    cron_expression          = "45 2 * * *"
    parallelism              = 1
    replica_completion_count = 1
  }

  template {
    container {
      name   = "backup"
      image  = local.image
      cpu    = local.container_cpu
      memory = local.container_memory

      args = ["backup"]

      dynamic "env" {
        for_each = local.backup_env
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  tags = local.tags

  lifecycle {
    ignore_changes = [
      template[0].container[0].image,
      template[0].container[0].env,
    ]
  }
}
