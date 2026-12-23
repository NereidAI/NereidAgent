# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0

# syntax=docker/dockerfile:1

FROM --platform=$BUILDPLATFORM public.ecr.aws/docker/library/golang:1.27.3-alpine3.24 AS builder

ARG ALPINE_MIRROR=""
RUN if [ -n "$ALPINE_MIRROR" ]; then \
        sed -i "s|https*://dl-cdn.alpinelinux.org|$ALPINE_MIRROR|g" /etc/apk/repositories; \
    fi \
    && apk add --no-cache git ca-certificates

ARG GOPROXY=""
ENV GOPROXY=${GOPROXY} \
    GOSUMDB=sum.golang.org \
    GOWORK=off

WORKDIR /build

COPY go.mod go.sum ./
RUN go mod download

COPY . .

ARG VERSION=0.0.0-dev
ARG GIT_SHA=dev
ARG TARGETOS
ARG TARGETARCH
RUN CGO_ENABLED=0 GOOS=${TARGETOS} GOARCH=${TARGETARCH} \
    go build -ldflags "-s -w -X main.Version=${VERSION} -X main.GitSHA=${GIT_SHA}" \
    -o nereid-agent ./cmd/nereid-agent \
    && mkdir -p /build/data/logs

FROM public.ecr.aws/docker/library/alpine:3.24.4

ARG VERSION=0.0.0-dev
ARG GIT_SHA=unknown
ARG BUILD_DATE=""

LABEL license='SPDX-License-Identifier: Apache-2.0' \
      copyright='Copyright (c) 2026: NereidAI' \
      org.opencontainers.image.title='nereidagent' \
      org.opencontainers.image.description='EdgeX Foundry Application Service for natural-language control via MCP and Device Connect' \
      org.opencontainers.image.vendor='NereidAI' \
      org.opencontainers.image.licenses='Apache-2.0' \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${GIT_SHA}" \
      org.opencontainers.image.created="${BUILD_DATE}" \
      org.opencontainers.image.source='https://github.com/NereidAI/NereidAgent' \
      org.opencontainers.image.url='https://github.com/NereidAI/NereidAgent' \
      org.opencontainers.image.documentation='https://github.com/NereidAI/NereidAgent#readme' \
      org.opencontainers.image.authors='NereidAI (https://github.com/NereidAI)'

WORKDIR /app

COPY LICENSE NOTICE /licenses/
COPY --from=builder /etc/ssl/cert.pem /etc/ssl/cert.pem
COPY --from=builder /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
COPY --from=builder /build/nereid-agent /app/nereid-agent
COPY res /app/res
COPY --from=builder --chown=1000:1000 /build/data /app/data

USER 1000

EXPOSE 59751

ENTRYPOINT ["/app/nereid-agent"]
CMD ["-cp=keeper.http://edgex-core-keeper:59890", "--registry"]
