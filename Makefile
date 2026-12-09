TF_DIR := terraform
ENV ?= dev

IMAGE_REGISTRY ?= ghcr.io/jay-withers/finances
IMAGE_TAG ?= $(shell git rev-parse --short HEAD)
# `file` means the ?= default fired rather than the caller passing one.
IMAGE_TAG_EXPLICIT := $(filter-out file,$(origin IMAGE_TAG))

.DEFAULT_GOAL := help

.PHONY: help install lint test e2e typecheck run seed import show digest build push deploy deployed-tag smoke url logs secrets dns bind-domain init fmt validate plan apply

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
run: ## Serve locally on PORT (default 8000) against a local document
	APP_PASSCODE=$${APP_PASSCODE:-local} uv run finances serve --reload --port "$(or $(PORT),8000)"

# STATE_CONTAINER_URL is cleared so this never overwrites the real document.
seed: ## Write a sample document to the local file (FORCE=1 replaces an existing one)
	@STATE_CONTAINER_URL= uv run finances seed $(if $(FORCE),--force,) || { \
		echo "hint: make seed FORCE=1   # replaces the existing local document" >&2; \
		exit 1; }

# Local by default; REMOTE=1 needs Storage Blob Data Contributor on the container.
import: ## Import the spreadsheet (FILE=path, REMOTE=1 targets the deployed blob)
	@if [ -z "$(FILE)" ]; then echo "error: pass FILE=/path/to/Finances_3.xlsx" >&2; exit 1; fi
	$(if $(REMOTE),STATE_CONTAINER_URL="$$(terraform -chdir=$(TF_DIR) output -raw state_container_url)",STATE_CONTAINER_URL=) \
		uv run --extra dev finances import "$(FILE)" $(if $(FORCE),--force,)

show: ## Print the deployed document as JSON
	STATE_CONTAINER_URL="$$(terraform -chdir=$(TF_DIR) output -raw state_container_url)" \
		uv run finances show

digest: ## Print the reminder digest without sending it
	uv run finances digest --dry-run

# Container Apps runs amd64 only; an arm64 image crash-loops with exec format error.
build: ## Build the image for linux/amd64 (set IMAGE_TAG, defaults to the git SHA)
	docker buildx build --platform linux/amd64 --load \
		-t $(IMAGE_REGISTRY)/finances:$(IMAGE_TAG) .

push: ## Push the image to ghcr.io (needs write:packages)
	gh auth token | docker login ghcr.io -u $$(gh api user --jq .login) --password-stdin
	docker push $(IMAGE_REGISTRY)/finances:$(IMAGE_TAG)

# No default tag: the local SHA may never have been pushed. Both workloads move
# together, so the digest never reads a document from a newer schema.
deploy: ## Roll an image tag onto the app and every job (IMAGE_TAG required)
	@if [ -z "$(IMAGE_TAG_EXPLICIT)" ]; then \
		echo "error: pass a tag explicitly, e.g. make deploy IMAGE_TAG=v0.1.0" >&2; exit 1; fi
	@case "$(IMAGE_TAG)" in latest|main|unset) \
		echo "error: $(IMAGE_TAG) is a moving tag. Container Apps only creates a revision when the template changes, so re-pushing one deploys nothing and reports success." >&2; exit 1;; esac
	terraform -chdir=$(TF_DIR) init -reconfigure -backend-config=backends/$(ENV).hcl
	az containerapp update \
		--name "$$(terraform -chdir=$(TF_DIR) output -raw container_app_name)" \
		--resource-group "$$(terraform -chdir=$(TF_DIR) output -raw resource_group_name)" \
		--image $(IMAGE_REGISTRY)/finances:$(IMAGE_TAG) \
		--set-env-vars IMAGE_TAG=$(IMAGE_TAG) \
		STATE_CONTAINER_URL="$$(terraform -chdir=$(TF_DIR) output -raw state_container_url)"
	az containerapp job update \
		--name "$$(terraform -chdir=$(TF_DIR) output -raw digest_job_name)" \
		--resource-group "$$(terraform -chdir=$(TF_DIR) output -raw resource_group_name)" \
		--image $(IMAGE_REGISTRY)/finances:$(IMAGE_TAG) \
		--set-env-vars IMAGE_TAG=$(IMAGE_TAG) \
		STATE_CONTAINER_URL="$$(terraform -chdir=$(TF_DIR) output -raw state_container_url)"
	az containerapp job update \
		--name "$$(terraform -chdir=$(TF_DIR) output -raw backup_job_name)" \
		--resource-group "$$(terraform -chdir=$(TF_DIR) output -raw resource_group_name)" \
		--image $(IMAGE_REGISTRY)/finances:$(IMAGE_TAG) \
		--set-env-vars IMAGE_TAG=$(IMAGE_TAG) \
		STATE_CONTAINER_URL="$$(terraform -chdir=$(TF_DIR) output -raw state_container_url)" \
		BACKUP_BUCKET="$$(terraform -chdir=$(TF_DIR) output -raw backup_bucket)" \
		BACKUP_R2_ENDPOINT="$$(terraform -chdir=$(TF_DIR) output -raw backup_r2_endpoint)" \
		BACKUP_AGE_RECIPIENT="$$(terraform -chdir=$(TF_DIR) output -raw backup_age_recipient)"

# Empty while the app still runs Terraform's placeholder image.
deployed-tag: ## Print the image tag live on the app
	@terraform -chdir=$(TF_DIR) init -reconfigure -backend-config=backends/$(ENV).hcl >/dev/null
	@az containerapp show \
		--name "$$(terraform -chdir=$(TF_DIR) output -raw container_app_name)" \
		--resource-group "$$(terraform -chdir=$(TF_DIR) output -raw resource_group_name)" \
		--query 'properties.template.containers[0].image' -o tsv \
		| sed -n 's|^$(IMAGE_REGISTRY)/finances:||p'

# The shared smoke.sh, at the commit cd-publish pins the deploy workflow to.
WORKFLOWS_SHA = $(shell sed -n 's|.*container-apps-deploy\.yml@\([0-9a-f]\{40\}\).*|\1|p' .github/workflows/cd-publish.yml | head -n 1)
SMOKE_SH_URL = https://raw.githubusercontent.com/jay-withers/workflows/$(WORKFLOWS_SHA)/scripts/smoke.sh

smoke: ## Check IMAGE_TAG is live and ready on the app, and selfcheck every job (IMAGE_TAG required)
	@if [ -z "$(IMAGE_TAG_EXPLICIT)" ]; then \
		echo "error: pass the tag to check, e.g. make smoke IMAGE_TAG=v0.1.0" >&2; exit 1; fi
	@terraform -chdir=$(TF_DIR) init -reconfigure -backend-config=backends/$(ENV).hcl >/dev/null
	@[ -n "$(WORKFLOWS_SHA)" ] || { echo "smoke: no container-apps-deploy.yml@<sha> pin in .github/workflows/cd-publish.yml" >&2; exit 1; }
	@script="$$(mktemp)"; trap 'rm -f "$$script"' EXIT; \
	curl -fsSL --retry 3 -o "$$script" "$(SMOKE_SH_URL)" || { echo "smoke: can't fetch $(SMOKE_SH_URL)" >&2; exit 1; }; \
	bash "$$script" $(IMAGE_TAG) \
		"$$(terraform -chdir=$(TF_DIR) output -raw resource_group_name)" \
		$(IMAGE_REGISTRY)/finances \
		app:"$$(terraform -chdir=$(TF_DIR) output -raw container_app_name)" \
		job:"$$(terraform -chdir=$(TF_DIR) output -raw digest_job_name)" \
		job:"$$(terraform -chdir=$(TF_DIR) output -raw backup_job_name)"

url: ## Print the application's URL
	@custom="$$(terraform -chdir=$(TF_DIR) output -raw custom_domain_url)"; \
		if [ -n "$$custom" ]; then echo "$$custom"; \
		else terraform -chdir=$(TF_DIR) output -raw app_url; echo; fi

logs: ## Tail the deployed app's logs
	az containerapp logs show \
		--name "$$(terraform -chdir=$(TF_DIR) output -raw container_app_name)" \
		--resource-group "$$(terraform -chdir=$(TF_DIR) output -raw resource_group_name)" \
		--container finances --follow

secrets: ## Print the az commands that populate this project's Key Vault
	@vault="$$(terraform -chdir=$(TF_DIR) output -raw key_vault_name)"; \
		echo "az keyvault secret set --vault-name $$vault --name APP-PASSCODE --value <passcode>"; \
		echo "az keyvault secret set --vault-name $$vault --name RESEND-API-KEY --value <key>"; \
		echo "az keyvault secret set --vault-name $$vault --name DIGEST-EMAIL-TO --value <you@example.com>"; \
		echo "az keyvault secret set --vault-name $$vault --name R2-ACCESS-KEY-ID --value <r2 access key id>"; \
		echo "az keyvault secret set --vault-name $$vault --name R2-SECRET-ACCESS-KEY --value <r2 secret access key>"; \
		echo "uv run python -c 'from pyrage import x25519; print(x25519.Identity.generate())' | az keyvault secret set --vault-name $$vault --name BACKUP-AGE-DRILL-KEY --file /dev/stdin -o none"

# Both records must resolve before the apply that creates the certificate.
dns: ## Print the DNS records the custom domain needs
	@host="$$(terraform -chdir=$(TF_DIR) output -raw custom_domain_url | sed 's|^https://||')"; \
		if [ -z "$$host" ]; then echo "no custom_domain_name set; nothing to do"; exit 0; fi; \
		label="$${host%%.*}"; \
		echo "CNAME  $$label  ->  $$(terraform -chdir=$(TF_DIR) output -raw app_url | sed 's|^https://||')"; \
		echo "TXT    asuid.$$label  ->  $$(terraform -chdir=$(TF_DIR) output -raw custom_domain_verification_id)"

# The provider can't pass the managed certificate's id (azurerm#27362), so run
# this after any apply that recreated the domain or certificate.
bind-domain: ## Finish binding the managed certificate (manual, see #27362)
	@host="$$(terraform -chdir=$(TF_DIR) output -raw custom_domain_url | sed 's|^https://||')"; \
		if [ -z "$$host" ]; then echo "no custom_domain_name set; nothing to do"; exit 0; fi; \
		app="$$(terraform -chdir=$(TF_DIR) output -raw container_app_name)"; \
		rg="$$(terraform -chdir=$(TF_DIR) output -raw resource_group_name)"; \
		env_id="$$(az containerapp show --name "$$app" --resource-group "$$rg" --query properties.environmentId -o tsv)"; \
		cert_id="$$(az containerapp env certificate list --ids "$$env_id" --managed-certificates-only \
			--query "[?properties.subjectName=='$$host'].id | [0]" -o tsv)"; \
		az containerapp hostname bind --name "$$app" --resource-group "$$rg" \
			--hostname "$$host" --certificate "$$cert_id" --environment "$$env_id"

init: ## terraform init, without configuring the state backend
	terraform -chdir=$(TF_DIR) init -backend=false

fmt: ## terraform fmt -recursive
	terraform -chdir=$(TF_DIR) fmt -recursive

validate: init ## terraform init + validate (no Azure credentials needed)
	terraform -chdir=$(TF_DIR) validate

plan: ## terraform init + plan
	terraform -chdir=$(TF_DIR) init -reconfigure -backend-config=backends/$(ENV).hcl
	terraform -chdir=$(TF_DIR) plan -var-file=environments/$(ENV).tfvars

apply: ## terraform init + apply
	terraform -chdir=$(TF_DIR) init -reconfigure -backend-config=backends/$(ENV).hcl
	terraform -chdir=$(TF_DIR) apply -var-file=environments/$(ENV).tfvars
