ROOT := $(abspath $(dir $(lastword $(MAKEFILE_LIST))))
AGENT_URL ?= http://127.0.0.1:8080
BRIDGE_TOKEN ?= dev-bridge-token-change-me
API_TOKEN ?= dev-api-token-change-me
AGENT_WORKSPACE_HOST ?= $(ROOT)/target-workspace
BRIDGE_WORKSPACE ?=

.PHONY: help agent-up agent-down agent-local bridge bridge-prod bridge-awake bridge-windows \
	smoke smoke-agent test-agent e2e vm-deploy

help:
	@echo "Targets:"
	@echo "  make agent-up        - Docker agent on Linux (:8080)"
	@echo "  make agent-local     - Local uvicorn agent"
	@echo "  make bridge-prod     - Claude Code bridge (any OS)"
	@echo "  make bridge-windows  - Print Windows Server install commands"
	@echo "  make smoke / e2e     - Tests"
	@echo "  make vm-deploy       - ./deploy/vm/deploy.sh"

agent-up:
	cd "$(ROOT)/agent" && AGENT_WORKSPACE_HOST="$(AGENT_WORKSPACE_HOST)" BRIDGE_TOKEN=$(BRIDGE_TOKEN) API_TOKEN=$(API_TOKEN) docker compose up -d --build
	@echo "Agent UI: $(AGENT_URL)/  Health: $(AGENT_URL)/health"

agent-down:
	cd $(ROOT)/agent && docker compose down

PY ?= $(shell if [ -x $(ROOT)/.venv313/bin/python ]; then echo $(ROOT)/.venv313/bin/python; elif command -v python3.13 >/dev/null; then echo python3.13; else echo python3; fi)
PIP ?= $(shell if [ -x $(ROOT)/.venv313/bin/pip ]; then echo $(ROOT)/.venv313/bin/pip; else echo pip3; fi)

agent-local:
	cd $(ROOT)/agent && mkdir -p data/logs data/checkpoints "$(AGENT_WORKSPACE_HOST)" && \
	  PYTHONPATH=$(ROOT)/agent \
	  DATABASE_URL=sqlite:///$(ROOT)/agent/data/agent.db \
	  DATA_DIR=$(ROOT)/agent/data \
	  WORKSPACE_PATH="$(AGENT_WORKSPACE_HOST)" \
	  LEGACY_MISSION_ENABLED=false LIVING_SYSTEM_ENABLED=false WATCHDOG_PRODUCT_SERVICES=false \
	  API_TOKEN=$(API_TOKEN) BRIDGE_TOKEN=$(BRIDGE_TOKEN) \
	  ENABLE_SCHEDULER=true \
	  $(PY) -m uvicorn app.main:app --host 0.0.0.0 --port 8080

bridge:
	$(PIP) install -q -r $(ROOT)/bridge/requirements.txt && \
	  AGENT_URL=$(AGENT_URL) BRIDGE_TOKEN=$(BRIDGE_TOKEN) \
	  BRIDGE_WORKSPACE="$(BRIDGE_WORKSPACE)" \
	  ALLOW_DEV_TOKENS=1 \
	  $(PY) $(ROOT)/bridge/bridge_client.py $(if $(DRY_RUN),--dry-run --no-require-claude,)

bridge-prod:
	$(PIP) install -q -r $(ROOT)/bridge/requirements.txt && \
	  AGENT_URL=$(AGENT_URL) BRIDGE_TOKEN=$(BRIDGE_TOKEN) \
	  BRIDGE_WORKSPACE="$(BRIDGE_WORKSPACE)" \
	  BRIDGE_REQUIRE_CLAUDE=1 \
	  $(PY) $(ROOT)/bridge/bridge_client.py --require-claude

bridge-awake:
	chmod +x $(ROOT)/bridge/keep-awake.sh && \
	  AGENT_URL=$(AGENT_URL) BRIDGE_TOKEN=$(BRIDGE_TOKEN) \
	  BRIDGE_WORKSPACE="$(BRIDGE_WORKSPACE)" \
	  $(ROOT)/bridge/keep-awake.sh

bridge-windows:
	@echo "On Windows Server (PowerShell as Admin):"
	@echo "  cd bridge\\windows"
	@echo "  .\\Start-IapTunnel.ps1 -Instance cloudops-agent -Zone us-central1-a"
	@echo "  \$$env:AGENT_URL='http://127.0.0.1:8080'; \$$env:BRIDGE_TOKEN='…'"
	@echo "  .\\Install-BridgeService.ps1"

test-agent:
	$(PIP) install -q -r $(ROOT)/agent/requirements.txt && \
	  cd "$(ROOT)" && $(PY) -m pytest -q agent/tests

smoke-agent: test-agent
	@echo "agent unit smoke OK"

smoke: smoke-agent

e2e:
	cd "$(ROOT)/company-console" && npm ci && npm run build
	cd "$(ROOT)" && $(PY) scripts/smoke-ui.py

seed:
	curl -s -X POST -H "Authorization: Bearer $(API_TOKEN)" $(AGENT_URL)/api/mission/seed | $(PY) -m json.tool

tick:
	curl -s -X POST -H "Authorization: Bearer $(API_TOKEN)" $(AGENT_URL)/api/mission/tick | $(PY) -m json.tool

living-status:
	curl -s -H "Authorization: Bearer $(API_TOKEN)" $(AGENT_URL)/api/living/status | $(PY) -m json.tool

living-tick:
	curl -s -X POST -H "Authorization: Bearer $(API_TOKEN)" $(AGENT_URL)/api/living/tick | $(PY) -m json.tool

start-prod:
	chmod +x $(ROOT)/scripts/start-production.sh && $(ROOT)/scripts/start-production.sh

company-console:
	cd $(ROOT)/company-console && npm install && npm run dev -- -H 0.0.0.0 -p 3100

company-tick:
	curl -s -X POST -H "Authorization: Bearer $(API_TOKEN)" $(AGENT_URL)/api/company/tick | $(PY) -m json.tool

company-overview:
	curl -s -H "Authorization: Bearer $(API_TOKEN)" $(AGENT_URL)/api/company/overview | $(PY) -m json.tool

power-status:
	curl -s -H "Authorization: Bearer $(API_TOKEN)" $(AGENT_URL)/api/power/status | $(PY) -m json.tool

power-burst:
	curl -s -X POST -H "Authorization: Bearer $(API_TOKEN)" $(AGENT_URL)/api/power/burst | $(PY) -m json.tool

vm-deploy:
	@echo "Export BRIDGE_TOKEN, AGENT_OPERATOR_KEYS, DATABASE_URL, GCP_PROJECT_ID, GCS_ARCHIVE_BUCKET, and GIT_REMOTE_URL."
	@echo "./scripts/start-production.sh   # or ./deploy/vm/deploy.sh --iap INSTANCE --zone ZONE"
