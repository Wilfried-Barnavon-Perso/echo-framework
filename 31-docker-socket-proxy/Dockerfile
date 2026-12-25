# syntax=docker/dockerfile:1
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
FROM echo-python-base:latest

WORKDIR /app

COPY docker_proxy.py /app/docker_proxy.py

ENV TZ=UTC
ENV PYTHONUNBUFFERED=1

LABEL maintainer="Wilfried BARNAVON"
LABEL version="6.56.1.1"
LABEL description="ECHO Docker Socket Proxy (L7 Allowlist)"

EXPOSE 2375

CMD ["python", "-u", "/app/docker_proxy.py"]
