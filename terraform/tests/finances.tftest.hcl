mock_provider "google" {}

variables {
  environment         = "dev"
  project_id          = "test-project"
  alert_email_address = "alerts@example.com"
  administrators      = ["user:admin@example.com"]
  custom_domain_name  = "finances.example.com"
  backup_bucket       = "test-backups"
}

run "the_state_bucket_is_private_and_keeps_old_versions" {
  command = plan

  assert {
    condition     = google_storage_bucket.state.name == "test-project-state"
    error_message = "unexpected bucket name"
  }
  assert {
    condition     = google_storage_bucket.state.versioning[0].enabled
    error_message = "the state bucket must be versioned"
  }
  assert {
    condition     = google_storage_bucket.state.soft_delete_policy[0].retention_duration_seconds == 2592000
    error_message = "soft delete must keep 30 days"
  }
  assert {
    condition     = google_storage_bucket.state.public_access_prevention == "enforced" && google_storage_bucket.state.uniform_bucket_level_access
    error_message = "the state bucket must not be able to go public"
  }
  assert {
    condition     = !google_storage_bucket.state.force_destroy
    error_message = "a destroy must not empty the state bucket"
  }
}

run "every_secret_is_a_container_the_runtime_account_can_read" {
  command = plan

  assert {
    condition     = keys(google_secret_manager_secret.this) == keys(google_secret_manager_secret_iam_member.runtime) && length(google_secret_manager_secret.this) == 9 && length(setintersection(keys(google_secret_manager_secret.this), ["GOOGLE-SIGN-IN", "MCP-TOKEN", "SENTRY-DSN"])) == 3
    error_message = "each secret needs its own accessor grant"
  }
  assert {
    condition     = alltrue([for m in google_secret_manager_secret_iam_member.runtime : m.role == "roles/secretmanager.secretAccessor"])
    error_message = "the runtime account only reads secrets"
  }
}

run "one_instance_scales_to_zero_and_names_only_a_subcommand" {
  command = plan

  assert {
    condition     = google_cloud_run_v2_service.this.template[0].scaling[0].min_instance_count == 0 && google_cloud_run_v2_service.this.template[0].scaling[0].max_instance_count == 1
    error_message = "each save rewrites one document, so there is one instance at most"
  }
  assert {
    condition     = google_cloud_run_v2_service.this.template[0].containers[0].command == null && google_cloud_run_v2_service.this.template[0].containers[0].args == tolist(["serve"])
    error_message = "args picks the subcommand; command stays the image's"
  }
  assert {
    condition     = google_cloud_run_v2_service.this.template[0].containers[0].startup_probe[0].http_get[0].path == "/health"
    error_message = "probes must not read storage"
  }
  assert {
    condition     = google_cloud_run_v2_service.this.template[0].containers[0].image == "europe-west1-docker.pkg.dev/jaywithers-platform/ghcr/jay-withers/dev-containers/placeholder:latest"
    error_message = "the first revision is the placeholder, through the proxy"
  }
}

run "each_job_runs_on_its_cron_and_the_placeholder_exits" {
  command = plan

  assert {
    condition     = google_cloud_scheduler_job.digest.schedule == "0 17 * * 0" && google_cloud_scheduler_job.backup.schedule == "45 2 * * *"
    error_message = "unexpected schedule"
  }
  assert {
    condition     = google_cloud_scheduler_job.digest.time_zone == "Etc/UTC" && google_cloud_scheduler_job.backup.time_zone == "Etc/UTC"
    error_message = "the digest's cron is documented in UTC"
  }
  assert {
    condition = alltrue([
      for job in [google_cloud_run_v2_job.digest, google_cloud_run_v2_job.backup] :
      one([for e in job.template[0].template[0].containers[0].env : e.value if e.name == "CONTAINER_APP_JOB_NAME"]) == job.name
    ])
    error_message = "without it the placeholder serves forever and every run times out"
  }
  assert {
    condition     = [for e in google_cloud_run_v2_job.backup.template[0].template[0].containers[0].env : e.value if e.name == "BACKUP_BUCKET"] == ["test-backups"]
    error_message = "the backup job needs its bucket"
  }
  assert {
    condition     = length([for e in google_cloud_run_v2_job.digest.template[0].template[0].containers[0].env : e if e.name == "BACKUP_BUCKET"]) == 0
    error_message = "the bucket is what marks a job as the backup job to the selfcheck"
  }
}

run "the_digest_schedule_can_be_changed" {
  command = plan

  variables {
    digest_cron_expression = "0 8 * * 1"
  }

  assert {
    condition     = google_cloud_scheduler_job.digest.schedule == "0 8 * * 1"
    error_message = "the cron comes from the variable"
  }
}

run "links_use_the_custom_domain_when_one_is_set" {
  command = plan

  assert {
    condition     = output.public_url == "https://finances.example.com"
    error_message = "make url names the custom domain"
  }
}

run "the_backup_alert_watches_a_line_only_a_real_backup_logs" {
  command = plan

  assert {
    condition     = strcontains(google_logging_metric.backup_succeeded.filter, "resource.labels.job_name=\"finances-backup\"")
    error_message = "only the backup job's lines count"
  }
  assert {
    condition     = strcontains(google_monitoring_alert_policy.backup_missing.conditions[0].condition_prometheus_query_language[0].query, "logging_googleapis_com:user_${google_logging_metric.backup_succeeded.name}{")
    error_message = "an execution count is also reset by smoke's selfcheck and placeholder runs"
  }
}

run "the_alert_address_stays_out_of_the_plan" {
  command = plan

  assert {
    condition     = issensitive(google_monitoring_notification_channel.email.labels["email_address"])
    error_message = "plans of this public repo are posted on PRs"
  }
}
