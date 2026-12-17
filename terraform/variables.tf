variable "project_id" {
  description = "Google Cloud project to deploy into."
  type        = string
}

variable "region" {
  description = "Region for Cloud Run, Cloud SQL and Artifact Registry."
  type        = string
  default     = "us-central1"
}

variable "image" {
  description = "Container image for the agent (built by `make deploy` / CI)."
  type        = string
  default     = "us-docker.pkg.dev/cloudrun/container/hello" # placeholder until first build
}

variable "db_tier" {
  description = "Cloud SQL machine tier for the session store."
  type        = string
  default     = "db-f1-micro"
}

variable "enable_cloud_dlp" {
  description = "Use Cloud DLP (Sensitive Data Protection) for PII redaction instead of regex."
  type        = bool
  default     = true
}

variable "invokers" {
  description = "IAM members allowed to invoke the Cloud Run service, e.g. [\"user:you@example.com\"]."
  type        = list(string)
  default     = []
}
