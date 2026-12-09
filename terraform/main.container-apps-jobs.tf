# The reminder digest, so that not visiting isn't the same as not knowing.
# Cron is UTC, and changing the schedule replaces the job (ForceNew).
resource "azurerm_container_app_job" "digest" {
  name                         = local.names.container_app_job_digest
  container_app_environment_id = data.azurerm_container_app_environment.platform.id
  resource_group_name          = data.azurerm_resource_group.this.name

  # Stated, or every plan proposes clearing what the API reports back.
  workload_profile_name = "Consumption"
  # Unlike a container app, a job requires a location.
  location = data.azurerm_resource_group.this.location

  # Only to stop a hung request holding a replica open.
  replica_timeout_in_seconds = 600
  replica_retry_limit        = 1

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.this.id]
  }

  schedule_trigger_config {
    cron_expression          = var.digest_cron_expression
    parallelism              = 1
    replica_completion_count = 1
  }

  template {
    container {
      name   = "digest"
      image  = local.image
      cpu    = local.container_cpu
      memory = local.container_memory

      args = ["digest"]

      dynamic "env" {
        for_each = local.common_env
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  tags = local.tags

  # `make deploy` owns the image and env, as for the app.
  lifecycle {
    ignore_changes = [
      template[0].container[0].image,
      template[0].container[0].env,
    ]
  }
}
