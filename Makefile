IMAGE ?= cost-exporter
TAG   ?= 0.1.0

.PHONY: help
help:
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  \033[36m%-14s\033[0m %s\n", $$1, $$2}'

.PHONY: venv
venv: ## Create a local virtualenv with dependencies
	python3 -m venv .venv && .venv/bin/pip install -q -r app/requirements.txt
	@echo "run: source .venv/bin/activate"

.PHONY: run
run: ## Run locally against your current kubectl context
	CONFIG_PATH=config/services.yaml python -m app.exporter

.PHONY: build
build: ## Build the container image
	docker build -t $(IMAGE):$(TAG) .

.PHONY: metrics
metrics: ## Curl the local metrics endpoint
	curl -s localhost:9109/metrics | grep svccost_ | head -30

.PHONY: tf-plan
tf-plan: ## Terraform plan for the AWS IAM/ECR side
	cd deploy/terraform && terraform init -upgrade && terraform plan

.PHONY: tf-apply
tf-apply: ## Terraform apply
	cd deploy/terraform && terraform apply
