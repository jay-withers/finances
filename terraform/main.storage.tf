# The document: one small JSON object, read and written whole.
resource "google_storage_bucket" "state" {
  # prevent_destroy: the document is the household's records and exists nowhere else.
  #
  # checkov:skip=CKV_GCP_62: access logs would record every page load's read of one object.
  name     = "${var.project_id}-state"
  location = var.region

  uniform_bucket_level_access = true
  public_access_prevention    = "enforced"
  force_destroy               = false

  # Every save becomes a version: the app's only undo.
  versioning {
    enabled = true
  }

  soft_delete_policy {
    retention_duration_seconds = 30 * 24 * 60 * 60
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "google_storage_bucket_iam_member" "runtime" {
  bucket = google_storage_bucket.state.name
  role   = "roles/storage.objectUser"
  member = google_service_account.runtime.member
}

resource "google_storage_bucket_iam_member" "administrators" {
  for_each = var.administrators

  bucket = google_storage_bucket.state.name
  role   = "roles/storage.objectUser"
  member = each.value
}
