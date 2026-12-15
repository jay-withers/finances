# The reminder digest, so that not visiting isn't the same as not knowing. A job, not
# an in-process timer: the service scales to zero.
resource "google_cloud_run_v2_job" "digest" {
  name     = local.job_names.digest
  location = var.region

  deletion_protection = false

  template {
    task_count = 1

    template {
      service_account = google_service_account.runtime.email
      # Only to stop a hung request holding the job open.
      timeout     = "600s"
      max_retries = 1

      containers {
        image = local.placeholder_image
        args  = ["digest"]

        resources {
          limits = {
            cpu    = "1"
            memory = "512Mi"
          }
        }

        dynamic "env" {
          for_each = merge(local.common_env, { CONTAINER_APP_JOB_NAME = local.job_names.digest })
          content {
            name  = env.key
            value = env.value
          }
        }
      }
    }
  }

  lifecycle {
    ignore_changes = [
      client,
      client_version,
      template[0].template[0].containers[0].image,
      template[0].template[0].containers[0].env,
    ]
  }

  depends_on = [google_secret_manager_secret_iam_member.runtime]
}

resource "google_cloud_run_v2_job_iam_member" "digest_scheduler" {
  name     = google_cloud_run_v2_job.digest.name
  location = google_cloud_run_v2_job.digest.location
  role     = "roles/run.invoker"
  member   = google_service_account.scheduler.member
}

resource "google_cloud_scheduler_job" "digest" {
  name   = local.job_names.digest
  region = var.region

  schedule  = var.digest_cron_expression
  time_zone = "Etc/UTC"

  http_target {
    http_method = "POST"
    uri         = "https://run.googleapis.com/v2/${google_cloud_run_v2_job.digest.id}:run"

    oauth_token {
      service_account_email = google_service_account.scheduler.email
    }
  }

  depends_on = [google_cloud_run_v2_job_iam_member.digest_scheduler]
}
