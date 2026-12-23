# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0

-include local.mk

.PHONY: build clean test vet lint verify docker docker-dev up logs help

BINARY := nereid-agent
REGISTRY ?= ghcr.io/nereidai
VERSION ?= $(shell ref=$$(git describe --tags --exact-match 2>/dev/null) && echo "$${ref#v}" || echo 0.0.0-dev)
IMAGE_NAME := nereidagent
IMAGE := $(REGISTRY)/$(IMAGE_NAME)
DOCKER := $(shell docker info >/dev/null 2>&1 && echo docker || echo "sudo docker")
GIT_SHA ?= $(shell git rev-parse --short HEAD 2>/dev/null || echo unknown)
BUILD_TS := $(shell date -u +%Y%m%d-%H%M)
BUILD_DATE := $(shell date -u +%Y-%m-%dT%H:%M:%SZ)
LDFLAGS := -ldflags "-X main.Version=$(VERSION) -X main.GitSHA=$(GIT_SHA)"

build:
	CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build $(LDFLAGS) -o $(BINARY) ./cmd/nereid-agent

build-local:
	CGO_ENABLED=0 go build $(LDFLAGS) -o $(BINARY) ./cmd/nereid-agent

clean:
	rm -f $(BINARY) coverage.out
	rm -rf dist

test:
	go test -v ./...

vet:
	go vet ./...

lint:
	golangci-lint run --timeout=120s

verify:
	@unformatted="$$(gofmt -l cmd internal)"; \
	if [ -n "$$unformatted" ]; then \
		echo "The following files are not gofmt-clean:"; \
		echo "$$unformatted"; \
		exit 1; \
	fi
	$(MAKE) vet
	$(MAKE) lint
	$(MAKE) test
	$(MAKE) build

PLATFORMS ?= linux/amd64,linux/arm64
IMAGE_ARCHIVE ?= dist/images/nereidagent-$(VERSION)-multiarch.oci.tar
IMAGE_BUILD_ARGS = --build-arg GOPROXY=$(GOPROXY) \
	--build-arg ALPINE_MIRROR=$(ALPINE_MIRROR) \
	--build-arg VERSION=$(VERSION) \
	--build-arg GIT_SHA=$(GIT_SHA) \
	--build-arg BUILD_DATE=$(BUILD_DATE) \
	-t $(IMAGE):$(VERSION) \
	-t $(IMAGE):$(VERSION)-$(BUILD_TS) \
	-t $(IMAGE):$(VERSION)-$(GIT_SHA) .

docker:
	mkdir -p $(dir $(IMAGE_ARCHIVE))
	$(DOCKER) buildx build --platform $(PLATFORMS) --output type=oci,dest=$(IMAGE_ARCHIVE) $(IMAGE_BUILD_ARGS)
	@echo "Built OCI archive: $(IMAGE_ARCHIVE)"

docker-dev:
	$(DOCKER) build \
		--build-arg GOPROXY=$(GOPROXY) \
		--build-arg ALPINE_MIRROR=$(ALPINE_MIRROR) \
		--build-arg VERSION=$(VERSION) \
		--build-arg GIT_SHA=$(GIT_SHA) \
		--build-arg BUILD_DATE=$(BUILD_DATE) \
		-t $(IMAGE):$(VERSION) .
	@echo "Built local image tag only: $(IMAGE):$(VERSION)"

ENV_FILE ?= .env
COMPOSE = $(DOCKER) compose
ifneq ($(wildcard $(ENV_FILE)),)
COMPOSE += --env-file "$(ENV_FILE)"
endif

up:
	$(COMPOSE) up -d

logs:
	$(COMPOSE) logs -f --tail=100 nereid-agent

help:
	@echo "Available targets:"
	@echo "  build, build-local, test, vet, lint, verify"
	@echo "  docker, docker-dev, up, logs"

GOPROXY ?=
ALPINE_MIRROR ?=
