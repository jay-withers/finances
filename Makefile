TF_DIR := terraform
ENV ?= dev

IMAGE_REGISTRY ?= ghcr.io/jay-withers/finances
IMAGE_TAG ?= $(shell git rev-parse --short HEAD)
# `file` means the ?= default fired rather than the caller passing one.
IMAGE_TAG_EXPLICIT := $(filter-out file,$(origin IMAGE_TAG))

TF_OUTPUT = terraform -chdir=$(TF_DIR) output -raw
TF_INIT = terraform -chdir=$(TF_DIR) init -reconfigure -backend-config=backends/$(ENV).hcl
GCP_WHERE = --project "$$($(TF_OUTPUT) project_id)" --region "$$($(TF_OUTPUT) region)"
# The deployed document, for the targets that run the CLI here against it. Without both
# values the CLI would quietly work on the local file, so the recipe stops.
LIVE = $(TF_INIT) >/dev/null && project="$$($(TF_OUTPUT) project_id)" && bucket="$$($(TF_OUTPUT) state_bucket)" \
	&& [ -n "$$project" ] && [ -n "$$bucket" ] \
	|| { echo "error: no project_id and state_bucket from terraform output (is the state bucket reachable?)" >&2; exit 1; }; \
	GCP_PROJECT="$$project" STATE_BUCKET="$$bucket"

.DEFAULT_GOAL := help

.PHONY: help install lint test e2e typecheck run seed import show digest build push deploy deployed-tag smoke url logs secrets init fmt validate plan apply

help: ## Show this help
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) \
		| awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-12s\033[0m %s\n", $$1, $$2}'

install: ## Install mise tools, pre-commit hooks and Python dependencies
	mise install
	pre-commit install
	pre-commit install --hook-type commit-msg
	uv sync --extra dev

test: ## Run the test suite
	# --extra dev: pytest is an extra, which `uv run` doesn't install.
	uv run --extra dev pytest

# `--with-deps` is left to CI: it needs root for apt.
e2e: ## Install Playwright's Chromium and run the browser tests in tests/e2e/
	uv run --extra dev playwright install chromium
	uv run --extra dev pytest tests/e2e

typecheck: ## Type-check src/ and tests/ with mypy (config in pyproject.toml)
	uv run --extra dev mypy

lint: ## Run every pre-commit hook against every file
	pre-commit run --all-files

# Browsers treat localhost as secure, so the Secure cookie works over http.
# This machine only (BIND= changes it): that passcode is public, and a restored document is
# the real one. STATE_BUCKET is cleared so an edit here never reaches the live one.
run: ## Serve locally on PORT (default 8000) against a local document
	STATE_BUCKET= APP_PASSCODE=$${APP_PASSCODE:-local} uv run finances serve --reload --host "$(or $(BIND),127.0.0.1)" --port "$(or $(PORT),8000)"

# STATE_BUCKET is cleared so this never overwrites the real document.
seed: ## Write a sample document to the local file (FORCE=1 replaces an existing one)
	@STATE_BUCKET= uv run finances seed $(if $(FORCE),--force,) || { \
		echo "hint: make seed FORCE=1   # replaces the existing local document" >&2; \
		exit 1; }

# Asks for the owner's age key, so it is never on a command line. Then `make run`.
restore-local: ## Decrypt a downloaded backup into the local document (FILE=finances.json.age, FORCE=1 to replace)
	@if [ -z "$(FILE)" ]; then echo "error: pass FILE=/path/to/finances.json.age" >&2; exit 1; fi
	STATE_BUCKET= uv run finances restore "$(FILE)" $(if $(FORCE),--force)

# Local by default; REMOTE=1 works on the bucket, as your own `gcloud auth application-default login`.
import: ## Import the spreadsheet (FILE=path, REMOTE=1 targets the deployed bucket)
	@if [ -z "$(FILE)" ]; then echo "error: pass FILE=/path/to/Finances_3.xlsx" >&2; exit 1; fi
	$(if $(REMOTE),$(LIVE),STATE_BUCKET=) \
		uv run --extra dev finances import "$(FILE)" $(if $(FORCE),--force,)

show: ## Print the deployed document as JSON
	$(LIVE) uv run finances show

digest: ## Print the reminder digest without sending it
	uv run finances digest --dry-run

# Cloud Run runs amd64 only; an arm64 image fails with exec format error.
build: ## Build the image for linux/amd64 (set IMAGE_TAG, defaults to the git SHA)
	docker buildx build --platform linux/amd64 --load \
		-t $(IMAGE_REGISTRY)/finances:$(IMAGE_TAG) .

push: ## Push the image to ghcr.io (needs write:packages)
	gh auth token | docker login ghcr.io -u $$(gh api user --jq .login) --password-stdin
	docker push $(IMAGE_REGISTRY)/finances:$(IMAGE_TAG)

# No default tag: the local SHA may never have been pushed. Every workload moves
# together, so the digest never reads a document from a newer schema.
deploy: ## Roll an image tag onto the service and every job (IMAGE_TAG required)
	@if [ -z "$(IMAGE_TAG_EXPLICIT)" ]; then \
		echo "error: pass a tag explicitly, e.g. make deploy IMAGE_TAG=v0.1.0" >&2; exit 1; fi
	@case "$(IMAGE_TAG)" in latest|main|unset) \
		echo "error: $(IMAGE_TAG) is a moving tag, so a rollback couldn't say what was live." >&2; exit 1;; esac
	$(TF_INIT)
	public_url="$$($(TF_OUTPUT) public_url)"; \
	if [ -z "$$public_url" ]; then \
		echo "error: Terraform has no public_url output yet: run cd-terraform first." >&2; exit 1; fi; \
	gcloud run services update "$$($(TF_OUTPUT) service_name)" $(GCP_WHERE) \
		--image "$$($(TF_OUTPUT) image_repository):$(IMAGE_TAG)" \
		--update-env-vars "IMAGE_TAG=$(IMAGE_TAG),STATE_BUCKET=$$($(TF_OUTPUT) state_bucket),PUBLIC_URL=$$public_url"
	gcloud run jobs update "$$($(TF_OUTPUT) job_digest_name)" $(GCP_WHERE) \
		--image "$$($(TF_OUTPUT) image_repository):$(IMAGE_TAG)" \
		--update-env-vars "IMAGE_TAG=$(IMAGE_TAG),STATE_BUCKET=$$($(TF_OUTPUT) state_bucket)"
	gcloud run jobs update "$$($(TF_OUTPUT) job_backup_name)" $(GCP_WHERE) \
		--image "$$($(TF_OUTPUT) image_repository):$(IMAGE_TAG)" \
		--update-env-vars "IMAGE_TAG=$(IMAGE_TAG),STATE_BUCKET=$$($(TF_OUTPUT) state_bucket),BACKUP_BUCKET=$$($(TF_OUTPUT) backup_bucket),BACKUP_R2_ENDPOINT=$$($(TF_OUTPUT) backup_r2_endpoint),BACKUP_AGE_RECIPIENT=$$($(TF_OUTPUT) backup_age_recipient)"

# Empty while the service still runs Terraform's placeholder image.
deployed-tag: ## Print the image tag live on the service
	@$(TF_INIT) >/dev/null
	@gcloud run services describe "$$($(TF_OUTPUT) service_name)" $(GCP_WHERE) \
		--format='value(spec.template.spec.containers[0].image)' \
		| sed -n "s|^$$($(TF_OUTPUT) image_repository):||p"

# The shared script, at the commit cd-publish pins the deploy workflow to.
WORKFLOWS_SHA = $(shell sed -n 's|.*container-apps-deploy\.yml@\([0-9a-f]\{40\}\).*|\1|p' .github/workflows/cd-publish.yml | head -n 1)
SMOKE_SH_URL = https://raw.githubusercontent.com/jay-withers/workflows/$(WORKFLOWS_SHA)/scripts/smoke-cloud-run.sh

# Not /healthz and /readyz: Cloud Run's front end may answer those itself.
smoke: ## Check IMAGE_TAG is live and ready, and selfcheck every job (IMAGE_TAG required)
	@if [ -z "$(IMAGE_TAG_EXPLICIT)" ]; then \
		echo "error: pass the tag to check, e.g. make smoke IMAGE_TAG=v0.1.0" >&2; exit 1; fi
	@$(TF_INIT) >/dev/null
	@[ -n "$(WORKFLOWS_SHA)" ] || { echo "smoke: no container-apps-deploy.yml@<sha> pin in .github/workflows/cd-publish.yml" >&2; exit 1; }
	@script="$$(mktemp)"; trap 'rm -f "$$script"' EXIT; \
	curl -fsSL --retry 3 -o "$$script" "$(SMOKE_SH_URL)" || { echo "smoke: can't fetch $(SMOKE_SH_URL)" >&2; exit 1; }; \
	SMOKE_HEALTH_PATH=/health SMOKE_READY_PATH=/ready bash "$$script" $(IMAGE_TAG) \
		"$$($(TF_OUTPUT) project_id)" \
		"$$($(TF_OUTPUT) region)" \
		"$$($(TF_OUTPUT) image_repository)" \
		service:"$$($(TF_OUTPUT) service_name)" \
		job:"$$($(TF_OUTPUT) job_digest_name)" \
		job:"$$($(TF_OUTPUT) job_backup_name)"

url: ## Print the application's URL
	@$(TF_INIT) >/dev/null
	@$(TF_OUTPUT) public_url; echo

logs: ## Tail the deployed service's logs
	@$(TF_INIT) >/dev/null
	gcloud beta run services logs tail "$$($(TF_OUTPUT) service_name)" $(GCP_WHERE)

# `$(cat)` takes the value from the keyboard (end with Ctrl-D) without the newline,
# so it is never part of a command line.
secrets: ## Print the commands that populate this project's secrets
	@$(TF_INIT) >/dev/null
	@project="$$($(TF_OUTPUT) project_id)"; \
	for name in APP-PASSCODE RESEND-API-KEY DIGEST-EMAIL-TO R2-ACCESS-KEY-ID R2-SECRET-ACCESS-KEY \
		MCP-TOKEN GOOGLE-SIGN-IN SENTRY-DSN; do \
		echo "printf %s \"\$$(cat)\" | gcloud secrets versions add $$name --project $$project --data-file=-"; \
	done; \
	echo "uv run python -c 'import sys; from pyrage import x25519; sys.stdout.write(str(x25519.Identity.generate()))' | gcloud secrets versions add BACKUP-AGE-DRILL-KEY --project $$project --data-file=-"

init: ## terraform init, without configuring the state backend
	terraform -chdir=$(TF_DIR) init -backend=false

fmt: ## terraform fmt -recursive
	terraform -chdir=$(TF_DIR) fmt -recursive

validate: init ## terraform init + validate (no Google Cloud credentials needed)
	terraform -chdir=$(TF_DIR) validate

plan: ## terraform init + plan
	terraform -chdir=$(TF_DIR) init -reconfigure -backend-config=backends/$(ENV).hcl
	terraform -chdir=$(TF_DIR) plan -var-file=environments/$(ENV).tfvars

apply: ## terraform init + apply
	terraform -chdir=$(TF_DIR) init -reconfigure -backend-config=backends/$(ENV).hcl
	terraform -chdir=$(TF_DIR) apply -var-file=environments/$(ENV).tfvars
