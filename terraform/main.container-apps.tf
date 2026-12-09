resource "azurerm_container_app" "this" {
  name                         = local.names.container_app
  container_app_environment_id = data.azurerm_container_app_environment.platform.id
  resource_group_name          = data.azurerm_resource_group.this.name

  # Stated, or every plan proposes clearing what the API reports back.
  workload_profile_name = "Consumption"

  # No `location`: a container app inherits its environment's region and the
  # provider rejects the argument.

  # Single: weighted traffic would land a payday run on whichever revision answered.
  revision_mode = "Single"

  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.this.id]
  }

  ingress {
    # The passcode gate stands in front of it.
    external_enabled = true
    target_port      = local.target_port
    transport        = "auto"

    traffic_weight {
      latest_revision = true
      percentage      = 100
    }
  }

  template {
    # Scale to zero: a standing replica costs about £11/month.
    min_replicas = 0
    # One: each change read-modify-writes a single document.
    max_replicas = 1

    container {
      name   = "finances"
      image  = local.image
      cpu    = local.container_cpu
      memory = local.container_memory

      # No `command`: the image's ENTRYPOINT names the script, and a second copy
      # here once went stale under ignore_changes and crash-looped every workload.
      args = ["serve"]

      dynamic "env" {
        for_each = local.common_env
        content {
          name  = env.key
          value = env.value
        }
      }

      # Read only by the placeholder image, so the probes find it.
      env {
        name  = "PORT"
        value = tostring(local.target_port)
      }

      # Liveness must not depend on storage, or a blob blip restarts the container.
      liveness_probe {
        transport               = "HTTP"
        port                    = local.target_port
        path                    = "/healthz"
        initial_delay           = 5
        interval_seconds        = 30
        timeout                 = 5
        failure_count_threshold = 3
      }

      readiness_probe {
        transport               = "HTTP"
        port                    = local.target_port
        path                    = "/readyz"
        interval_seconds        = 10
        timeout                 = 5
        failure_count_threshold = 3
        success_count_threshold = 1
      }
    }
  }

  tags = local.tags

  # `make deploy` owns the image and env after the first revision. The whole env
  # map is ignored, so a change to another common_env value needs a deploy too.
  lifecycle {
    ignore_changes = [
      template[0].container[0].image,
      template[0].container[0].env,
    ]
  }
}

# --- the custom domain --------------------------------------------------------
#
# A hostname binds to one app globally, hence the count. The certificate lands
# in the platform's resource group, and both DNS records (`make dns`) must
# resolve before apply.
resource "azurerm_container_app_environment_managed_certificate" "this" {
  count = var.custom_domain_name != "" ? 1 : 0

  name                         = replace(var.custom_domain_name, ".", "-")
  container_app_environment_id = data.azurerm_container_app_environment.platform.id
  subject_name                 = var.custom_domain_name
  domain_control_validation    = "CNAME"

  # Azure requires the hostname to already be registered on an app or route in
  # the environment before it will issue the managed certificate.
  depends_on = [azurerm_container_app_custom_domain.this]
}

resource "azurerm_container_app_custom_domain" "this" {
  count = var.custom_domain_name != "" ? 1 : 0

  name                     = var.custom_domain_name
  container_app_id         = azurerm_container_app.this.id
  certificate_binding_type = "Disabled"
  # The certificate id stays unset: a managed certificate's id 400s the plan
  # (azurerm#25788), and the provider can't finish the bind (azurerm#27362), so
  # run `make bind-domain` after any apply that recreates these two. Ignoring
  # the binding stops every plan unbinding it again.
  # is the same in both.
  lifecycle {
    ignore_changes = [certificate_binding_type, container_app_environment_certificate_id]
  }
}
