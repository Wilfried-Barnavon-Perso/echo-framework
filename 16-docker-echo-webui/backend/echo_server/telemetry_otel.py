# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V7 OpenTelemetry Conditional Instrumentation
author: Wilfried BARNAVON
version: 7.0.0.1
description: Initialisation OTel conditionnelle sans SQLAlchemy, Redis ni requests (Étage 2).
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-09 — Création de telemetry_otel.py (ENABLE_OTEL lazy, tag_span_user).

from __future__ import annotations

import logging
from typing import Any

from echo_server import env

log = logging.getLogger(__name__)

__all__ = ["setup_otel", "tag_span_user"]


def _parse_otlp_headers(raw: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    for pair in (raw or "").split(","):
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        if k.strip():
            headers[k.strip()] = v.strip()
    return headers


def setup_otel(app: Any) -> bool:
    """Active OpenTelemetry uniquement si ENABLE_OTEL et un endpoint OTLP sont configurés."""
    if not env.ENABLE_OTEL or not env.OTEL_EXPORTER_OTLP_ENDPOINT:
        return False
    try:
        from opentelemetry import trace
        from opentelemetry.sdk.resources import SERVICE_NAME, Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        endpoint = env.OTEL_EXPORTER_OTLP_ENDPOINT
        headers = _parse_otlp_headers(env.OTEL_EXPORTER_OTLP_HEADERS)
        if endpoint.startswith(("http://", "https://")):
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            exporter = OTLPSpanExporter(endpoint=endpoint, headers=headers or None)
        else:
            from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter as GrpcExporter

            exporter = GrpcExporter(
                endpoint=endpoint,
                insecure=env.OTEL_EXPORTER_OTLP_INSECURE,
                headers=headers or None,
            )

        provider = TracerProvider(resource=Resource({SERVICE_NAME: env.OTEL_SERVICE_NAME}))
        provider.add_span_processor(BatchSpanProcessor(exporter))
        trace.set_tracer_provider(provider)

        for mod_name, instr_cls in (
            ("opentelemetry.instrumentation.fastapi", "FastAPIInstrumentor"),
            ("opentelemetry.instrumentation.httpx", "HTTPXClientInstrumentor"),
            ("opentelemetry.instrumentation.aiohttp_client", "AioHttpClientInstrumentor"),
        ):
            try:
                mod = __import__(mod_name, fromlist=[instr_cls])
                cls = getattr(mod, instr_cls)
                if instr_cls == "FastAPIInstrumentor":
                    cls.instrument_app(app)
                else:
                    cls().instrument()
            except Exception as exc:
                log.debug("[ECHO-OTEL] Instrumentation %s ignorée: %s", instr_cls, exc)
        return True
    except Exception as exc:
        log.warning("[ECHO-OTEL] Initialisation OTel ignorée: %s", exc)
        return False


def tag_span_user(user: Any, auth_type: str = "jwt") -> None:
    """Annote le span OTel courant avec l'identité utilisateur si OTel est actif."""
    if not env.ENABLE_OTEL or user is None:
        return
    try:
        from opentelemetry import trace

        span = trace.get_current_span()
        if span is not None and span.is_recording():
            span.set_attribute("client.user.id", str(getattr(user, "id", "")))
            span.set_attribute("client.user.email", str(getattr(user, "email", "")))
            span.set_attribute("client.user.role", str(getattr(user, "role", "")))
            span.set_attribute("client.auth.type", auth_type)
    except Exception:
        pass
