# Łącznik v2. Run from the repository root; every target reads .env (copy .env.example first).
#
#   make install      fresh .venv + dependencies (Python 3.11+)
#   make              portal + autopilot on http://localhost:8090 (phones: the LAN address it prints)
#   make stop         stop an old Łącznik server still holding port 8090 (it would keep serving old code)
#   make doctor       which models and speech engines answer
#   make test         the test suite (no network, no model needed)
#   make reset        wipe the database and load the demo relative to now
#   make verify       check the log's hash chain
#   make mcp          MCP server on stdio
#   make acp-install  register the JetBrains Air agent in ~/.jetbrains/acp.json

PY   ?= python3
VENV := .venv
BIN  := $(VENV)/bin
PORT ?= 8090
HOST ?= 0.0.0.0

.PHONY: all serve stop install test doctor reset seed verify mcp acp acp-install

all: serve

serve: $(BIN)/python
	@pid=$$(lsof -ti tcp:$(PORT) -sTCP:LISTEN 2>/dev/null | head -1); \
	if [ -n "$$pid" ]; then \
	  echo "Port $(PORT) is already in use by PID $$pid: $$(ps -o command= -p $$pid | cut -c1-90)"; \
	  echo "An old server keeps serving old code (no .env, missing pages). Stop it with: make stop"; exit 1; fi
	$(BIN)/python -m v2 serve --host $(HOST) --port $(PORT)

stop:
	@pids=$$(lsof -ti tcp:$(PORT) -sTCP:LISTEN 2>/dev/null); \
	if [ -z "$$pids" ]; then echo "nothing listens on port $(PORT)"; fi; \
	for pid in $$pids; do cmd=$$(ps -o command= -p $$pid); \
	  case "$$cmd" in *python*|*uvicorn*) kill $$pid && echo "stopped PID $$pid: $$(echo $$cmd | cut -c1-90)";; \
	  *) echo "port $(PORT) is used by PID $$pid ($$(echo $$cmd | cut -c1-60)), not a Python server: stop it yourself (docker ps / docker stop)";; \
	  esac; done

install:
	@$(PY) -c 'import sys; v = sys.version_info; sys.exit(0 if v >= (3, 11) else "Python 3.11+ needed, found %d.%d" % v[:2])'
	$(PY) -m venv --clear $(VENV)
	$(BIN)/python -m pip install --quiet --upgrade pip
	$(BIN)/python -m pip install --quiet -r requirements.txt
	@echo "done. next: cp .env.example .env (if you have none), then make doctor, then make"

$(BIN)/python:
	@echo "no .venv yet: run make install" && exit 1

test: $(BIN)/python
	$(BIN)/python -m pytest -q

doctor: $(BIN)/python
	$(BIN)/python -m v2 doctor

reset seed: $(BIN)/python
	$(BIN)/python -m v2 seed

verify: $(BIN)/python
	$(BIN)/python -m v2 verify

mcp: $(BIN)/python
	$(BIN)/python -m v2 mcp

acp: $(BIN)/python
	$(BIN)/python -m v2 acp

acp-install: $(BIN)/python
	$(BIN)/python -m v2 install-acp
