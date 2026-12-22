# Optional desktop inference; never rebuilds the MacBook controller.
SHELL := /bin/bash
.SHELLFLAGS := -eu -o pipefail -c
COMPOSE ?= docker compose
TAILSCALE ?= tailscale
PYTHON ?= python3
DESKTOP_NODE ?= blackbox-inference
COMPANION_DESKTOP_PORT ?= 11434
.PHONY: desktop-up desktop-serve desktop-host remote-config
desktop-up:
	$(COMPOSE) -f bridge/compose.desktop.yaml up -d --wait ollama
	$(COMPOSE) -f bridge/compose.desktop.yaml run --rm --no-deps ollama-model-init
# Private tailnet only; restrict access to the MacBook in tailnet policy.
desktop-serve: desktop-up
	$(TAILSCALE) set --hostname="$(DESKTOP_NODE)"
	$(TAILSCALE) serve --bg http://127.0.0.1:$(COMPANION_DESKTOP_PORT)
# Resolve only the designated peer; never select an arbitrary PC.
desktop-host:
	@$(TAILSCALE) status --json | $(PYTHON) -c 'import json,sys; s=json.load(sys.stdin); name=sys.argv[1]; hosts={p.get("DNSName","").rstrip(".") for p in (s.get("Peer") or {}).values() if p.get("DNSName","").split(".")[0]==name}; sys.exit("Expected exactly one designated MagicDNS peer") if len(hosts)!=1 or s.get("BackendState")!="Running" else print(hosts.pop())' "$(DESKTOP_NODE)"
# Validation only; apply via existing guarded controller deployment.
remote-config:
	@host="$$( $(MAKE) --no-print-directory -s desktop-host )"; COMPANION_DESKTOP_HOST="$$host" $(COMPOSE) -f bridge/compose.yaml -f bridge/compose.remote-inference.yaml config --quiet

# Explicit release operations; none run as part of the default target.
RELEASE_REF ?= origin/frontend/media-first-product-migration
ROLLBACK_RECEIPT ?=
.PHONY: release-build release-audit release-archive release-snapshot deploy rollback
release-build:
	$(PYTHON) bridge/deploy.py build --ref "$(RELEASE_REF)"
release-audit:
	$(PYTHON) bridge/deploy.py audit
release-archive:
	$(PYTHON) bridge/deploy.py archive
release-snapshot:
	$(PYTHON) bridge/deploy.py snapshot
deploy:
	$(PYTHON) bridge/deploy.py deploy --ref "$(RELEASE_REF)"
rollback:
	$(PYTHON) bridge/deploy.py rollback --receipt "$(ROLLBACK_RECEIPT)"
