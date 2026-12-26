.PHONY: help analyze pull push update-mapping test test-cloud lint lint-fix sync-iphone infra-build infra-diff infra-deploy rebuild-index ingest-check analyze-cloud edit-config mcp-token mcp-token-remove set-api-keys

ICLOUD_DEST := $(HOME)/Library/Mobile Documents/iCloud~is~workflow~my~workflows/Documents/omni-pilot

# A variable's text exactly as typed, single-quoted for the shell: $(value) keeps make from
# expanding $ in it, and each ' becomes '"'"'. Food names can hold quotes, colons and $.
shell_quote = '$(subst ','"'"',$(value $(1)))'

help:
	@echo "Available commands:"
	@echo "  make analyze FILE=<path> - Analyze micronutrient intake (with HTML report)"
	@echo "  make pull                - Download data files and MacroFactor exports from S3"
	@echo "  make push                - Upload changed data files to S3"
	@echo "  make update-mapping FOOD=<name> QUERY=<text> - Set a food's USDA lookup text (\"skip\" excludes it)"
	@echo "  make test                - Run tests with pytest"
	@echo "  make test-cloud          - Run the tests of the cloud backend and its AWS stacks"
	@echo "  make lint                - Lint code with ruff"
	@echo "  make lint-fix            - Lint and auto-fix issues with ruff"
	@echo "  make sync-iphone         - Sync repo code to iCloud for the a-Shell (iPhone) copy"
	@echo "  make infra-diff          - Build the functions and show pending changes to the AWS stacks (STACK=<name> for one)"
	@echo "  make infra-deploy        - Build the functions and deploy the AWS stacks (STACK=<name> for one)"
	@echo "  make rebuild-index       - Build the Health Index in AWS again from all archived files"
	@echo "  make ingest-check        - Process missed files and look up missing foods now, and email about problems"
	@echo "  make analyze-cloud       - Print all nutrients over the archived history (START= and END= for certain days; switched off for now)"
	@echo "  make edit-config NAME=supplements - Edit supplements or reference_ranges in S3 (FROM=<file> for the first upload)"
	@echo "  make mcp-token NAME=<client>        - Make a token for an MCP client and copy it to the clipboard"
	@echo "  make mcp-token-remove NAME=<client> - Remove a client's token"
	@echo "  make set-api-keys        - Store the USDA and Gemini keys for the food lookups in AWS"

analyze:
ifndef FILE
	$(error FILE is not set. Usage: make analyze FILE=data/your-export.xlsx)
endif
	@test -f "$(FILE)" || (echo "Error: File '$(FILE)' does not exist." && exit 1)
	PYTHONPATH=src uv run python -m omni_pilot.cli analyze "$(FILE)" --html

pull:
	PYTHONPATH=src uv run python -m omni_pilot.cli pull --exports

push:
	PYTHONPATH=src uv run python -m omni_pilot.cli push

update-mapping:
ifndef FOOD
	$(error FOOD is not set. Usage: make update-mapping FOOD="Haferflocken" QUERY="cereals, oats, dry")
endif
ifndef QUERY
	$(error QUERY is not set. Usage: make update-mapping FOOD="Haferflocken" QUERY="cereals, oats, dry")
endif
	PYTHONPATH=src uv run python -m omni_pilot.cli update-mapping $(call shell_quote,FOOD) $(call shell_quote,QUERY)

test:
	uv run pytest

test-cloud:
	uv run --group cloud pytest tests_cloud
	uv run --group infra pytest infra/tests

lint:
	uv run ruff check .

lint-fix:
	uv run ruff check --fix .

infra-build:
	./infra/build.sh

infra-diff: infra-build
	cd infra && cdk diff $(STACK)

infra-deploy: infra-build
	cd infra && cdk deploy $(or $(STACK),--all)

rebuild-index:
	PYTHONPATH=src uv run --group cloud python -m omni_pilot_cloud.commands rebuild-index

ingest-check:
	PYTHONPATH=src uv run --group cloud python -m omni_pilot_cloud.commands ingest-check

analyze-cloud:
	PYTHONPATH=src uv run --group cloud python -m omni_pilot_cloud.commands analyze $(if $(value START),--start=$(call shell_quote,START)) $(if $(value END),--end=$(call shell_quote,END))

edit-config:
ifndef NAME
	$(error NAME is not set. Usage: make edit-config NAME=supplements)
endif
	PYTHONPATH=src uv run --group cloud python -m omni_pilot_cloud.commands edit-config $(if $(value FROM),--from=$(call shell_quote,FROM)) -- $(call shell_quote,NAME)

mcp-token:
ifndef NAME
	$(error NAME is not set. Usage: make mcp-token NAME=claude)
endif
	PYTHONPATH=src uv run --group cloud python -m omni_pilot_cloud.commands mcp-token -- $(call shell_quote,NAME)

mcp-token-remove:
ifndef NAME
	$(error NAME is not set. Usage: make mcp-token-remove NAME=claude)
endif
	PYTHONPATH=src uv run --group cloud python -m omni_pilot_cloud.commands mcp-token-remove -- $(call shell_quote,NAME)

set-api-keys:
	PYTHONPATH=src uv run --group cloud python -m omni_pilot_cloud.commands set-api-keys

sync-iphone:
	uv pip compile pyproject.toml -o requirements.txt
	rsync -av --delete \
		--exclude='.git/' \
		--exclude='.venv/' \
		--exclude='__pycache__/' \
		--exclude='*.pyc' \
		--exclude='.DS_Store' \
		--exclude='reports/' \
		--exclude='.worktrees/' \
		--exclude='data/' \
		--exclude='infra/' \
		--exclude='src/omni_pilot_cloud/' \
		--exclude='tests_cloud/' \
		--exclude='db/' \
		--exclude='config/settings.yaml' \
		--exclude='config/food_mappings.yaml' \
		--exclude='config/supplements.yaml' \
		--exclude='config/custom_foods.yaml' \
		--exclude='config/exercise_aliases.yaml' \
		./ "$(ICLOUD_DEST)/"
