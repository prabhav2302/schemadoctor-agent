output "service_url" {
  value       = google_cloud_run_v2_service.agent.uri
  description = "Cloud Run URL (authenticated). Open <url>/dev-ui/ with an identity token."
}

output "runtime_service_account" {
  value = google_service_account.runtime.email
}

output "ci_service_account" {
  value       = google_service_account.ci.email
  description = "Bind this to your GitHub repo via Workload Identity Federation."
}

output "cloudsql_connection_name" {
  value = google_sql_database_instance.sessions.connection_name
}

output "artifact_registry" {
  value = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}
