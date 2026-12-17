terraform {
  required_version = ">= 1.5"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = ">= 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = ">= 3.5"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  services = [
    "aiplatform.googleapis.com",
    "run.googleapis.com",
    "cloudbuild.googleapis.com",
    "artifactregistry.googleapis.com",
    "secretmanager.googleapis.com",
    "sqladmin.googleapis.com",
    "cloudtrace.googleapis.com",
    "logging.googleapis.com",
    "dlp.googleapis.com",
    "iam.googleapis.com",
  ]
}

resource "google_project_service" "apis" {
  for_each           = toset(local.services)
  service            = each.value
  disable_on_destroy = false
}

# --- Identity --------------------------------------------------------------

resource "google_service_account" "runtime" {
  account_id   = "schemadoctor-runtime"
  display_name = "SchemaDoctor agent runtime"
}

resource "google_project_iam_member" "runtime_roles" {
  for_each = toset([
    "roles/aiplatform.user", # Gemini on Vertex AI, Memory Bank
    "roles/cloudsql.client", # session store
    "roles/secretmanager.secretAccessor",
    "roles/cloudtrace.agent", # OpenTelemetry export
    "roles/logging.logWriter",
    "roles/dlp.user", # Sensitive Data Protection redaction
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.runtime.email}"
}

# --- Container registry -----------------------------------------------------

resource "google_artifact_registry_repository" "images" {
  location      = var.region
  repository_id = "schemadoctor"
  format        = "DOCKER"
  depends_on    = [google_project_service.apis]
}

# --- Persistent session store (Cloud SQL for PostgreSQL) --------------------

resource "random_password" "db" {
  length  = 24
  special = false
}

resource "google_sql_database_instance" "sessions" {
  name             = "schemadoctor-sessions"
  database_version = "POSTGRES_16"
  region           = var.region
  settings {
    tier              = var.db_tier
    availability_type = "ZONAL"
    disk_size         = 10
    backup_configuration {
      enabled = true
    }
  }
  deletion_protection = false
  depends_on          = [google_project_service.apis]
}

resource "google_sql_database" "adk" {
  name     = "adk_sessions"
  instance = google_sql_database_instance.sessions.name
}

resource "google_sql_user" "agent" {
  name     = "schemadoctor"
  instance = google_sql_database_instance.sessions.name
  password = random_password.db.result
}

# --- Secrets: the only place the DB credential ever lives --------------------

resource "google_secret_manager_secret" "session_db_url" {
  secret_id = "schemadoctor-session-db-url"
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "session_db_url" {
  secret = google_secret_manager_secret.session_db_url.id
  secret_data = format(
    "postgresql+asyncpg://%s:%s@/%s?host=/cloudsql/%s",
    google_sql_user.agent.name,
    random_password.db.result,
    google_sql_database.adk.name,
    google_sql_database_instance.sessions.connection_name,
  )
}

# --- Cloud Run service --------------------------------------------------------

resource "google_cloud_run_v2_service" "agent" {
  name                = "schemadoctor-agent"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account = google_service_account.runtime.email
    scaling {
      min_instance_count = 0
      max_instance_count = 3
    }
    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [google_sql_database_instance.sessions.connection_name]
      }
    }
    containers {
      image = var.image
      ports {
        container_port = 8080
      }
      resources {
        limits = { cpu = "1", memory = "1Gi" }
      }
      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }
      env {
        name  = "GOOGLE_GENAI_USE_VERTEXAI"
        value = "true"
      }
      env {
        name  = "GOOGLE_CLOUD_PROJECT"
        value = var.project_id
      }
      env {
        name  = "GOOGLE_CLOUD_LOCATION"
        value = "global"
      }
      env {
        name  = "SCHEMADOCTOR_TRACE_TO_CLOUD"
        value = "true"
      }
      env {
        name  = "SCHEMADOCTOR_USE_CLOUD_DLP"
        value = tostring(var.enable_cloud_dlp)
      }
      env {
        name = "SCHEMADOCTOR_SESSION_DB_URL"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.session_db_url.secret_id
            version = "latest"
          }
        }
      }
    }
  }

  depends_on = [
    google_project_iam_member.runtime_roles,
    google_secret_manager_secret_version.session_db_url,
  ]
}

# Authenticated access only; grant invokers explicitly.
resource "google_cloud_run_v2_service_iam_member" "invokers" {
  for_each = toset(var.invokers)
  name     = google_cloud_run_v2_service.agent.name
  location = var.region
  role     = "roles/run.invoker"
  member   = each.value
}

# --- CI identity (GitHub Actions via Workload Identity Federation) ----------

resource "google_service_account" "ci" {
  account_id   = "schemadoctor-ci"
  display_name = "SchemaDoctor CI deployer"
}

resource "google_project_iam_member" "ci_roles" {
  for_each = toset([
    "roles/run.admin",
    "roles/cloudbuild.builds.editor",
    "roles/artifactregistry.writer",
    "roles/aiplatform.user",
    "roles/iam.serviceAccountUser",
    "roles/storage.admin", # Cloud Build staging bucket
  ])
  project = var.project_id
  role    = each.value
  member  = "serviceAccount:${google_service_account.ci.email}"
}
