# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
-include local.mk

.PHONY: install test lint verify docker up logs help

PYTHON ?= python3.10
VERSION ?= $(shell ref=$$(git describe --tags --exact-match 2>/dev/null) && echo "$${ref#v}" || echo 0.0.0-dev)
GIT_SHA ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo unknown)
IMAGE ?= ghcr.io/nereidai/nereidagent:$(VERSION)
DOCKER := $(shell docker info >/dev/null 2>&1 && echo docker || echo "sudo docker")

install:
	$(PYTHON) -m pip install --ignore-requires-python -r requirements.txt -e ".[dev]"

test:
	$(PYTHON) -m pytest -q

lint:
	$(PYTHON) -m py_compile $(shell find nereid_agent -name '*.py')

verify: lint test

docker:
	$(DOCKER) build --build-arg VERSION=$(VERSION) --build-arg GIT_SHA=$(GIT_SHA) -t $(IMAGE) .

up:
	$(DOCKER) compose up -d

logs:
	$(DOCKER) compose logs -f --tail=100 nereid-agent

help:
	@echo "Available targets: install, test, lint, verify, docker, up, logs"
