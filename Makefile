.PHONY: install seed test lint eval chat web serve docker-build tf-init tf-plan tf-apply deploy

PROJECT ?= $(shell gcloud config get-value project 2>/dev/null)
REGION  ?= us-central1
SERVICE ?= schemadoctor-agent

install:
	uv sync

seed:
	uv run python -m data.seed_toy_db

lint:
	uv run ruff check .

test: seed
	uv run pytest -q

## Golden eval set with pass/fail thresholds (needs Vertex AI credentials)
eval: seed
	uv run adk eval schemadoctor evals/schemadoctor/golden.evalset.json \
	  --config_file_path evals/schemadoctor/test_config.json

## Terminal chat with persistent sessions + HITL prompts
chat: seed
	uv run python -m scripts.chat

## ADK dev UI (http://localhost:8000) with persistent SQLite sessions
web: seed
	uv run adk web --session_service_uri="sqlite+aiosqlite:///./.schemadoctor_sessions.db" --port 8000 .

## Production-style server (same code path as Cloud Run)
serve: seed
	uv run python server.py

docker-build:
	docker build -t $(SERVICE):local .

tf-init:
	terraform -chdir=terraform init

tf-plan:
	terraform -chdir=terraform plan -var="project_id=$(PROJECT)" -var="region=$(REGION)"

tf-apply:
	terraform -chdir=terraform apply -var="project_id=$(PROJECT)" -var="region=$(REGION)"

## Build + deploy to Cloud Run (resources provisioned by Terraform first)
deploy:
	gcloud builds submit --project $(PROJECT) \
	  --tag $(REGION)-docker.pkg.dev/$(PROJECT)/schemadoctor/$(SERVICE):latest
	gcloud run deploy $(SERVICE) --project $(PROJECT) --region $(REGION) \
	  --image $(REGION)-docker.pkg.dev/$(PROJECT)/schemadoctor/$(SERVICE):latest \
	  --service-account schemadoctor-runtime@$(PROJECT).iam.gserviceaccount.com \
	  --set-env-vars GOOGLE_GENAI_USE_VERTEXAI=true,GOOGLE_CLOUD_PROJECT=$(PROJECT),GOOGLE_CLOUD_LOCATION=global,SCHEMADOCTOR_TRACE_TO_CLOUD=true \
	  --set-secrets SCHEMADOCTOR_SESSION_DB_URL=schemadoctor-session-db-url:latest \
	  --add-cloudsql-instances $(PROJECT):$(REGION):schemadoctor-sessions \
	  --no-allow-unauthenticated
