# Copyright (C) 2026 NereidAI
# SPDX-License-Identifier: Apache-2.0
# Python 3.10: the only version where the EdgeX Python SDK actually runs
# (it fails on 3.11); device-connect-agent-tools imports on 3.10 despite
# declaring >=3.11 (see requirements.txt).
FROM python:3.10-slim AS builder

ARG VERSION=0.0.0-dev
ARG GIT_SHA=dev

WORKDIR /build
COPY requirements.txt ./
RUN pip install --no-cache-dir --ignore-requires-python -r requirements.txt

COPY . .
RUN pip install --no-cache-dir --no-deps -e .

FROM python:3.10-slim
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
COPY --from=builder /usr/local/lib/python3.10/site-packages /usr/local/lib/python3.10/site-packages
COPY --from=builder /build/nereid_agent /app/nereid_agent
COPY res /app/res

USER 1000
EXPOSE 59751
ENTRYPOINT ["python", "-m", "nereid_agent.main"]
