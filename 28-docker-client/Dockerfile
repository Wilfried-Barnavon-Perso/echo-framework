# syntax=docker/dockerfile:1
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
FROM echo-python-base:latest

WORKDIR /app

# Client léger SSH & protocoles sortants (sans Node.js, sans bwrap, sans Data Science)
RUN apt-get update && apt-get install -y --no-install-recommends openssh-client sshpass && \
    rm -rf /var/lib/apt/lists/*

# Copie de l'application
COPY worker_api.py /app/app.py

ENV TZ=Europe/Paris
ENV PYTHONUNBUFFERED=1

LABEL maintainer="Wilfried BARNAVON"
LABEL version="6.28.0.1"
LABEL description="ECHO Client Worker (SSH & Outbound Protocols)"

EXPOSE 5000

CMD ["python", "/app/app.py"]
