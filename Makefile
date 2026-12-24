export UV_PROJECT_ENVIRONMENT ?= .venv-rhcos
PORT ?= 8000

.PHONY: run venv test lint

run: export DTK_LOCAL_SNAPSHOT = $(UV_PROJECT_ENVIRONMENT)/dtk.json.gz
run: venv
	"$(UV_PROJECT_ENVIRONMENT)/bin/python" -m flask --app app run --host 127.0.0.1 --port "$(PORT)" --no-reload

venv:
	uv sync --locked --python 3.11 --group test

test: venv
	"$(UV_PROJECT_ENVIRONMENT)/bin/python" -m pytest -q

lint: venv
	"$(UV_PROJECT_ENVIRONMENT)/bin/ruff" check app.py rhcos_dashboard tests
	"$(UV_PROJECT_ENVIRONMENT)/bin/ruff" format --check app.py rhcos_dashboard tests

OC = oc -n layered-rhcos

.PHONY: openshift-builds build-base build-app

openshift-builds:
	$(OC) apply -f openshift/builds.yaml

build-base: openshift-builds
	@set -eu; archive=$$(mktemp); trap 'rm -f "$$archive"' EXIT; \
	tar -czf "$$archive" docker/Dockerfile.base pyproject.toml uv.lock; \
	$(OC) start-build layered-rhcos-base --from-archive="$$archive" --wait

build-app: openshift-builds
	@set -eu; archive=$$(mktemp); trap 'rm -f "$$archive"' EXIT; \
	tar -czf "$$archive" docker/Dockerfile app.py scripts/dtk.sql rhcos_dashboard/*.py templates/*.html static/css/*.css static/js/*.js static/images/*.svg; \
	$(OC) start-build layered-rhcos --from-archive="$$archive" --wait

.PHONY: deploy publish rollout

deploy: build-base
	$(MAKE) publish

publish: build-app
	$(MAKE) rollout

rollout:
	$(OC) apply -f openshift/access.yaml -f openshift/deployment.yaml
	$(OC) rollout status deployment/layered-rhcos --timeout=5m
	$(OC) apply -f openshift/refresh.yaml
	@$(OC) get route rhcos -o jsonpath='https://{.spec.host}{"\n"}'

# Export only DTK kernel metadata. BigQuery credentials stay on the operator's machine.
BQ_QUERY ?= python3 $(HOME)/.codex/skills/art-konflux-builds/scripts/query.py --max-rows 5000
.PHONY: sync-dtk
sync-dtk:
	@set -eu; dir=$$(mktemp -d); trap 'rm -rf "$$dir"' EXIT; \
	$(BQ_QUERY) < scripts/dtk.sql > "$$dir/dtk.json"; \
	python3 -c 'import json,sys; assert json.load(sys.stdin)[0]["nvr"]' < "$$dir/dtk.json"; \
	gzip "$$dir/dtk.json"; \
	$(OC) create configmap layered-rhcos-dtk --from-file="$$dir/dtk.json.gz" --dry-run=client -o yaml | $(OC) apply -f -

.PHONY: local-dtk
local-dtk: venv
	@set -eu; tmp=$$(mktemp "$(UV_PROJECT_ENVIRONMENT)/dtk.XXXXXX"); \
	trap 'rm -f "$$tmp"' EXIT; \
	$(OC) get configmap layered-rhcos-dtk -o 'jsonpath={.binaryData.dtk\.json\.gz}' | base64 -d > "$$tmp"; \
	gzip -t "$$tmp"; \
	mv "$$tmp" "$(UV_PROJECT_ENVIRONMENT)/dtk.json.gz"
