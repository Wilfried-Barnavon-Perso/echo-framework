# SPDX-License-Identifier: Apache-2.0
# Copyright (c) 2026 ECHO Framework Contributors
"""
version: 7.0.0.1
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-08 (D2/SD2.4) — Création Clean Room Apache-2.0 du scheduler unifié (RRULE/CRON ZoneInfo, FIFO, coalescing, TTL 3h, cibles chat/persistent/existing/channel 1A+2A, _check_calendar_alerts).
"""

from __future__ import annotations

import asyncio
import datetime
import inspect
import json
import logging
import os
import random
import re
import time
import uuid
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dateutil.rrule import (
    HOURLY,
    MINUTELY,
    SECONDLY,
    rruleset,
    rrulestr,
)

import echo_channels
import echo_paths
import echo_turn_engine
from echo_constants import ECHO_AUTOMATION_CONTEXT, ECHO_AUTOMATION_QUEUE_MAX_WAIT_SEC
from echo_host_store import (
    HostAutomationRuns,
    HostAutomations,
    HostAuths,
    HostCalendarEvents,
    HostChatMessages,
    HostChats,
    HostConfig,
    HostFolders,
    HostNotifications,
    HostRuntime,
    HostUsers,
    is_channel_chat,
    is_internal_chat,
    is_saved_chat_id,
    open_webui_db,
)
from echo_window_manager import get_window_manager

logger = logging.getLogger(__name__)

# =============================================================================
# Constantes nommées du scheduler unifié
# =============================================================================

NS_PER_SECOND: int = 1_000_000_000
NS_PER_MINUTE: int = 60 * NS_PER_SECOND
DEFAULT_SCHEDULER_POLL_INTERVAL_SEC: int = 10
DEFAULT_TIMER_POLL_INTERVAL_SEC: int = 1
SCHEDULER_JITTER_MAX_SEC: float = 2.0
DEFAULT_CALENDAR_ALERT_LOOKAHEAD_MINUTES: int = 10
CALENDAR_ALERT_GRACE_BUFFER_SEC: int = 5
SCHEDULER_CLAIM_DUE_LIMIT: int = 10
SCHEDULER_QUEUED_CHATS_LIMIT: int = 50
RRULE_TIMEOUT_SECONDS: float = 2.0
RRULE_SUBDAILY_ALIGN_EPOCH_YEAR: int = 2000
RRULE_SUBDAILY_EMITTED_THRESHOLD: int = 100_000
CALENDAR_EXPAND_MAX_INSTANCES: int = 5000
CALENDAR_EXPAND_SCAN_MARGIN_DAYS: int = 1
DEFAULT_TIMEZONE_FALLBACK: str = "UTC"
AUTOMATION_QUEUE_MAX_WAIT_SEC: int = int(
    os.getenv("AUTOMATION_QUEUE_MAX_WAIT_SEC", str(ECHO_AUTOMATION_QUEUE_MAX_WAIT_SEC))
)
SCHEDULER_POLL_INTERVAL: int = max(
    1,
    int(
        os.getenv(
            "SCHEDULER_POLL_INTERVAL",
            os.getenv("AUTOMATION_POLL_INTERVAL", str(DEFAULT_SCHEDULER_POLL_INTERVAL_SEC)),
        )
    ),
)
TIMER_POLL_INTERVAL: int = max(
    1, int(os.getenv("TIMER_POLL_INTERVAL", str(DEFAULT_TIMER_POLL_INTERVAL_SEC)))
)
CALENDAR_ALERT_LOOKAHEAD_MINUTES: int = max(
    1,
    int(
        os.getenv(
            "CALENDAR_ALERT_LOOKAHEAD_MINUTES",
            str(DEFAULT_CALENDAR_ALERT_LOOKAHEAD_MINUTES),
        )
    ),
)

AUTOMATION_DEFAULT_TOKEN_EXPIRES_IN: str = "1h"
AUTOMATION_FALLBACK_TOKEN_EXPIRES_SEC: int = 3600
AUTOMATION_JWT_TOKEN_TYPE: str = "automation"
AUTOMATION_ALLOWED_OWNER_ROLES: frozenset[str] = frozenset({"user", "admin"})

AUTOMATION_TARGET_CHAT: str = "chat"
AUTOMATION_TARGET_NEW_CHAT: str = "new_chat"
AUTOMATION_TARGET_EXISTING_CHAT: str = "existing_chat"
AUTOMATION_TARGET_PERSISTENT_CHAT: str = "persistent_chat"
AUTOMATION_TARGET_CHANNEL: str = "channel"
AUTOMATION_VALID_TARGETS: frozenset[str] = frozenset(
    {
        AUTOMATION_TARGET_CHAT,
        AUTOMATION_TARGET_NEW_CHAT,
        AUTOMATION_TARGET_EXISTING_CHAT,
        AUTOMATION_TARGET_PERSISTENT_CHAT,
        AUTOMATION_TARGET_CHANNEL,
    }
)

AUTOMATION_RUN_STATUS_QUEUED: str = "queued"
AUTOMATION_RUN_STATUS_RUNNING: str = "running"
AUTOMATION_RUN_STATUS_SUCCESS: str = "success"
AUTOMATION_RUN_STATUS_ERROR: str = "error"

AUTOMATION_ERR_INTERRUPTED: str = "Interrupted by server restart"
AUTOMATION_ERR_QUEUE_TIMEOUT: str = "Queued automation timed out waiting for active chat task."
AUTOMATION_ERR_MISSING_CHAT: str = "Target conversation was deleted; automation paused."
AUTOMATION_ERR_TYPE_MISMATCH: str = "Target conversation type mismatch; automation paused."
AUTOMATION_ERR_CHANNEL_MASTER_ONLY: str = (
    "Channel automations can only be executed by the channel master."
)
AUTOMATION_ERR_CANCELLED: str = "Automation reply was cancelled"
AUTOMATION_ERR_INACTIVE_OWNER: str = "Automation owner account is inactive or unauthorized."
AUTOMATION_ERR_MISSING_TARGET_CHAT: str = "Target conversation ID is missing; automation paused."
AUTOMATION_ERR_INVALID_TARGET: str = "Unsupported automation target type."
AUTOMATION_ERR_NO_HANDLER: str = "Chat completion handler is not configured."
AUTOMATION_ERR_EMPTY_REPLY: str = "Automation did not produce a completed assistant reply."

CALENDAR_ALERT_EVENT_TYPE: str = "calendar.alert"
AUTOMATION_FAILED_EVENT_TYPE: str = "automation.run_failed"

CRON_FIELD_COUNT: int = 5
_CRON_MONTH_NAMES: dict[str, int] = {
    "JAN": 1,
    "FEB": 2,
    "MAR": 3,
    "APR": 4,
    "MAY": 5,
    "JUN": 6,
    "JUL": 7,
    "AUG": 8,
    "SEP": 9,
    "OCT": 10,
    "NOV": 11,
    "DEC": 12,
}
_CRON_DOW_NAMES: dict[str, int] = {
    "SUN": 0,
    "MON": 1,
    "TUE": 2,
    "WED": 3,
    "THU": 4,
    "FRI": 5,
    "SAT": 6,
}
_CRON_DOW_TO_RFC: tuple[str, ...] = ("SU", "MO", "TU", "WE", "TH", "FR", "SA")
_COUNT_PARAM_RE = re.compile(r"(?:^|[;\s])COUNT\s*=", re.IGNORECASE)
_FREQ_SECONDS_MAP: dict[int, int] = {
    SECONDLY: 1,
    MINUTELY: 60,
    HOURLY: 3600,
}

# État de sérialisation intra-processus du drain FIFO par chat_id
_draining_chats: set[str] = set()
_CHANNEL_AUTOMATION_RUNNER: Optional[Callable[..., Awaitable[Any]]] = None


# =============================================================================
# Exceptions & Moteur RRULE / CRON / Calendrier
# =============================================================================


class RecurrenceEvaluationTimeout(ValueError):
    """Levée lorsque l'évaluation d'une récurrence dépasse le budget temps."""


def resolve_timezone(tz_name: Optional[str]) -> Optional[ZoneInfo]:
    """Résout un identifiant IANA en `ZoneInfo`, ou retourne `None` si vide/invalide."""
    raw = str(tz_name or "").strip()
    if not raw:
        return None
    try:
        return ZoneInfo(raw)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        logger.warning("Fuseau horaire invalide ignoré : %r", raw)
        return None


def _parse_cron_atom(
    token: str,
    min_val: int,
    max_val: int,
    names: Optional[dict[str, int]] = None,
    *,
    wrap_dow: bool = False,
) -> int:
    cleaned = token.strip().upper()
    if names and cleaned in names:
        val = names[cleaned]
    else:
        if not re.fullmatch(r"\d+", cleaned):
            raise ValueError(f"Invalid cron value: {token!r}")
        val = int(cleaned)
    if val < min_val or val > max_val:
        raise ValueError(f"Cron value out of bounds ({min_val}..{max_val}): {token!r}")
    if wrap_dow and val == 7:
        return 0
    return val


def _parse_cron_field(
    field: str,
    min_val: int,
    max_val: int,
    names: Optional[dict[str, int]] = None,
    *,
    wrap_dow: bool = False,
) -> tuple[bool, list[int]]:
    raw = field.strip().upper()
    if not raw:
        raise ValueError("Empty cron field")
    if raw == "*":
        return True, []

    values: set[int] = set()
    for part in raw.split(","):
        item = part.strip()
        if not item:
            raise ValueError(f"Empty token in cron field: {field!r}")
        step = 1
        if "/" in item:
            pieces = item.split("/")
            if len(pieces) != 2 or not re.fullmatch(r"\d+", pieces[1].strip()):
                raise ValueError(f"Invalid cron step expression: {item!r}")
            step = int(pieces[1].strip())
            if step <= 0:
                raise ValueError(f"Cron step must be positive: {item!r}")
            item = pieces[0].strip()

        if item == "*":
            start, end = min_val, (6 if wrap_dow else max_val)
        elif "-" in item:
            bounds = item.split("-")
            if len(bounds) != 2:
                raise ValueError(f"Invalid cron range: {item!r}")
            # Préserver 7 comme borne haute sur plage DOW avant repli sur 0
            start_raw = (
                names[bounds[0].strip().upper()]
                if names and bounds[0].strip().upper() in names
                else _parse_cron_atom(bounds[0], min_val, max_val, names, wrap_dow=False)
            )
            end_raw = (
                names[bounds[1].strip().upper()]
                if names and bounds[1].strip().upper() in names
                else _parse_cron_atom(bounds[1], min_val, max_val, names, wrap_dow=False)
            )
            if start_raw > end_raw:
                raise ValueError(f"Cron range start exceeds end: {item!r}")
            start, end = start_raw, end_raw
        else:
            single = _parse_cron_atom(item, min_val, max_val, names, wrap_dow=wrap_dow)
            if step == 1:
                values.add(single)
                continue
            start, end = single, (6 if wrap_dow else max_val)

        for v in range(start, end + 1, step):
            values.add(0 if (wrap_dow and v == 7) else v)

    if not values:
        raise ValueError(f"Cron field produced no values: {field!r}")
    return False, sorted(values)


def cron_to_rrule(expr: str) -> str:
    """Convertit une expression CRON 5 champs standard en chaîne RFC 5545 `RRULE:...`."""
    cleaned = str(expr or "").strip()
    tokens = cleaned.split()
    if len(tokens) != CRON_FIELD_COUNT:
        raise ValueError(f"Cron expression must contain exactly {CRON_FIELD_COUNT} fields")

    min_wild, minutes = _parse_cron_field(tokens[0], 0, 59)
    hour_wild, hours = _parse_cron_field(tokens[1], 0, 23)
    dom_wild, doms = _parse_cron_field(tokens[2], 1, 31)
    mon_wild, months = _parse_cron_field(tokens[3], 1, 12, names=_CRON_MONTH_NAMES)
    dow_wild, dows = _parse_cron_field(tokens[4], 0, 7, names=_CRON_DOW_NAMES, wrap_dow=True)

    # Sélection de la fréquence englobante garantissant un alignement indépendant de dtstart
    if min_wild and hour_wild and dom_wild and mon_wild and dow_wild:
        return "RRULE:FREQ=MINUTELY;BYSECOND=0"

    if not mon_wild:
        freq = "YEARLY"
    elif not dom_wild:
        freq = "MONTHLY"
    elif not dow_wild or not hour_wild:
        freq = "DAILY"
    else:
        freq = "HOURLY"

    parts = [f"FREQ={freq}"]
    if not mon_wild:
        parts.append("BYMONTH=" + ",".join(str(m) for m in months))
    if not dom_wild:
        parts.append("BYMONTHDAY=" + ",".join(str(d) for d in doms))
    if not dow_wild:
        parts.append("BYDAY=" + ",".join(_CRON_DOW_TO_RFC[d] for d in dows))
    if not hour_wild:
        parts.append("BYHOUR=" + ",".join(str(h) for h in hours))
    if not min_wild:
        parts.append("BYMINUTE=" + ",".join(str(m) for m in minutes))
    parts.append("BYSECOND=0")
    return "RRULE:" + ";".join(parts)


def _normalize_schedule_expr(expr: str) -> str:
    """Convertit un CRON 5 champs en RRULE, sinon renvoie la chaîne nettoyée."""
    stripped = str(expr or "").strip()
    if not stripped:
        return ""
    upper = stripped.upper()
    if "FREQ=" in upper or "RRULE" in upper or "DTSTART" in upper:
        return stripped
    if len(stripped.split()) == CRON_FIELD_COUNT:
        return cron_to_rrule(stripped)
    return stripped


def _strip_dtstart_lines(rule_str: str) -> str:
    kept = [
        line
        for line in str(rule_str or "").splitlines()
        if line.strip() and not line.strip().upper().startswith("DTSTART")
    ]
    return "\n".join(kept).strip()


def _parse_rule(s: str, now: Optional[datetime.datetime] = None):
    """Parse et normalise une règle RRULE/CRON avec alignement horloge sub-journalier."""
    normalized = _normalize_schedule_expr(s)
    if not normalized:
        raise ValueError("Recurrence rule cannot be empty")
    upper = normalized.upper()
    if "EXRULE" in upper:
        raise ValueError("EXRULE is not supported")

    parsed = rrulestr(normalized, ignoretz=True)
    if isinstance(parsed, rruleset):
        if len(parsed._rrule) > 1:
            raise ValueError("Only one RRULE is supported")
        if not parsed._rrule:
            raise ValueError("RRULESET must contain an RRULE")
        rule = parsed._rrule[0]
    else:
        rule = parsed

    if getattr(rule, "_interval", 1) < 1:
        raise ValueError("RRULE INTERVAL must be >= 1")

    has_dtstart = any(
        line.strip().upper().startswith("DTSTART") for line in normalized.splitlines()
    )
    anchor = (now if now is not None else datetime.datetime.now()).replace(tzinfo=None)
    freq = getattr(rule, "_freq", None)

    if freq in _FREQ_SECONDS_MAP:
        epoch = datetime.datetime(RRULE_SUBDAILY_ALIGN_EPOCH_YEAR, 1, 1)
        step_seconds = _FREQ_SECONDS_MAP[freq] * int(rule._interval)
        step_td = datetime.timedelta(seconds=step_seconds)
        by_min = getattr(rule, "_byminute", None) or (None,)
        by_sec = getattr(rule, "_bysecond", None) or (None,)
        multiplier = max(1, len(by_min)) * max(1, len(by_sec))

        if not has_dtstart:
            base = epoch
            if anchor >= base:
                steps = int((anchor - base).total_seconds() // step_seconds)
                aligned = base + (steps * step_td)
            else:
                aligned = anchor.replace(second=0, microsecond=0)
            return rrulestr(normalized, dtstart=aligned, ignoretz=True)

        start = rule._dtstart.replace(tzinfo=None)
        if anchor > start and getattr(rule, "_count", None) is None:
            emitted = ((anchor - start) // step_td) * multiplier
            if emitted > RRULE_SUBDAILY_EMITTED_THRESHOLD:
                # Préserve la phase par rapport au DTSTART initial tout en évitant un scan massif
                steps = int((anchor - start).total_seconds() // step_seconds)
                aligned = start + (max(0, steps - 1) * step_td)
                stripped = _strip_dtstart_lines(normalized)
                if stripped:
                    return rrulestr(stripped, dtstart=aligned, ignoretz=True)
        return parsed

    if not has_dtstart:
        return rrulestr(normalized, dtstart=anchor.replace(second=0, microsecond=0), ignoretz=True)
    return parsed


def _next_occurrences(s: str, now: datetime.datetime, n: int) -> list[datetime.datetime]:
    if n <= 0:
        return []
    rule = _parse_rule(s, now=now)
    results: list[datetime.datetime] = []
    cursor = now.replace(tzinfo=None)
    for _ in range(n):
        nxt = rule.after(cursor)
        if nxt is None:
            break
        results.append(nxt)
        cursor = nxt
    return results


async def _get_next_occurrences(
    s: str,
    now: datetime.datetime,
    n: int,
    *,
    timeout_sec: float = RRULE_TIMEOUT_SECONDS,
) -> list[datetime.datetime]:
    try:
        return await asyncio.wait_for(
            asyncio.to_thread(_next_occurrences, s, now, n),
            timeout=timeout_sec,
        )
    except (TimeoutError, asyncio.TimeoutError) as exc:
        raise RecurrenceEvaluationTimeout(
            f"Recurrence evaluation timed out after {timeout_sec}s"
        ) from exc


def _resolve_naive_now(
    tz: Optional[str] = None,
    now_dt: Optional[datetime.datetime] = None,
) -> tuple[datetime.datetime, Optional[ZoneInfo]]:
    zi = resolve_timezone(tz)
    if now_dt is not None:
        aware = now_dt.astimezone(zi) if (zi is not None and now_dt.tzinfo is not None) else now_dt
        return aware.replace(tzinfo=None), zi
    if zi is not None:
        return datetime.datetime.now(zi).replace(tzinfo=None), zi
    return datetime.datetime.now().replace(tzinfo=None), None


def _naive_to_epoch_ns(dt_naive: datetime.datetime, zi: Optional[ZoneInfo]) -> int:
    if zi is not None:
        aware = dt_naive.replace(tzinfo=zi)
    else:
        aware = dt_naive.astimezone()
    return int(aware.timestamp() * NS_PER_SECOND)


async def validate_rrule(
    s: str,
    tz: Optional[str] = None,
    *,
    timeout_sec: float = RRULE_TIMEOUT_SECONDS,
) -> None:
    """Valide une expression RRULE ou CRON 5 champs et vérifie qu'une occurrence future existe."""
    normalized = _normalize_schedule_expr(s)
    if not normalized:
        raise ValueError("Recurrence rule cannot be empty")
    upper = normalized.upper()
    has_dtstart = any(
        line.strip().upper().startswith("DTSTART") for line in normalized.splitlines()
    )
    if _COUNT_PARAM_RE.search(upper) and not has_dtstart:
        raise ValueError("RRULE with COUNT= requires an explicit DTSTART")

    now_naive, _ = _resolve_naive_now(tz)
    occs = await _get_next_occurrences(normalized, now_naive, 1, timeout_sec=timeout_sec)
    if not occs:
        raise ValueError("Recurrence rule has no future occurrences")


async def next_run_ns(
    s: str,
    tz: Optional[str] = None,
    *,
    now_dt: Optional[datetime.datetime] = None,
    timeout_sec: float = RRULE_TIMEOUT_SECONDS,
) -> Optional[int]:
    """Retourne le timestamp epoch en nanosecondes de la prochaine exécution."""
    now_naive, zi = _resolve_naive_now(tz, now_dt=now_dt)
    occs = await _get_next_occurrences(s, now_naive, 1, timeout_sec=timeout_sec)
    if not occs:
        return None
    return _naive_to_epoch_ns(occs[0], zi)


def schedule_start_ns(s: str, tz: Optional[str] = None) -> int:
    """Retourne le `_dtstart` effectif de la règle en nanosecondes epoch."""
    now_naive, zi = _resolve_naive_now(tz)
    parsed = _parse_rule(s, now=now_naive)
    rule = parsed._rrule[0] if isinstance(parsed, rruleset) else parsed
    dtstart = getattr(rule, "_dtstart", None) or now_naive
    return _naive_to_epoch_ns(dtstart.replace(tzinfo=None), zi)


async def next_n_runs_ns(
    s: str,
    n: int = 5,
    tz: Optional[str] = None,
    *,
    now_dt: Optional[datetime.datetime] = None,
    timeout_sec: float = RRULE_TIMEOUT_SECONDS,
) -> list[int]:
    """Retourne jusqu'à `n` prochains timestamps d'exécution en nanosecondes epoch."""
    now_naive, zi = _resolve_naive_now(tz, now_dt=now_dt)
    occs = await _get_next_occurrences(s, now_naive, n, timeout_sec=timeout_sec)
    return [_naive_to_epoch_ns(dt, zi) for dt in occs]


async def rrule_interval_seconds(
    s: str,
    *,
    timeout_sec: float = RRULE_TIMEOUT_SECONDS,
) -> Optional[int]:
    """Estime l'intervalle en secondes entre deux occurrences consécutives."""
    normalized = _normalize_schedule_expr(s)
    stripped = _strip_dtstart_lines(normalized)
    if not stripped:
        return None
    now_naive = datetime.datetime.now().replace(tzinfo=None)
    occs = await _get_next_occurrences(stripped, now_naive, 2, timeout_sec=timeout_sec)
    if len(occs) < 2:
        return None
    return int((occs[1] - occs[0]).total_seconds())


def expand_recurring_event(
    event_dict: dict[str, Any],
    range_start_ns: int,
    range_end_ns: int,
    tz: Optional[str] = None,
    max_instances: int = CALENDAR_EXPAND_MAX_INSTANCES,
) -> list[dict[str, Any]]:
    """Développe un événement calendrier récurrent (RRULE ou CRON 5 champs) sur `[range_start_ns, range_end_ns]`."""
    rrule_raw = event_dict.get("rrule")
    if not rrule_raw:
        return [event_dict]
    rrule_str = str(rrule_raw).strip()
    if not rrule_str:
        return [event_dict]
    if "EXRULE" in rrule_str.upper():
        logger.warning(
            "EXRULE non supporté pour l'événement calendrier %s", event_dict.get("id")
        )
        return [event_dict]

    try:
        normalized = _normalize_schedule_expr(rrule_str)
    except ValueError as exc:
        logger.warning(
            "Récurrence invalide pour l'événement calendrier %s : %s", event_dict.get("id"), exc
        )
        return [event_dict]

    user_tz = resolve_timezone(tz) or datetime.timezone.utc
    start_at_ns = int(event_dict["start_at"])
    end_at_raw = event_dict.get("end_at")
    event_length_ns = (
        max(0, int(end_at_raw) - start_at_ns) if end_at_raw is not None else 0
    )
    event_length = datetime.timedelta(seconds=event_length_ns / NS_PER_SECOND)

    original_start = datetime.datetime.fromtimestamp(
        start_at_ns / NS_PER_SECOND, tz=user_tz
    ).replace(tzinfo=None)
    range_start = datetime.datetime.fromtimestamp(
        int(range_start_ns) / NS_PER_SECOND, tz=user_tz
    ).replace(tzinfo=None)
    range_end = datetime.datetime.fromtimestamp(
        int(range_end_ns) / NS_PER_SECOND, tz=user_tz
    ).replace(tzinfo=None)

    stripped_rule = _strip_dtstart_lines(normalized)
    try:
        rule = rrulestr(stripped_rule, dtstart=original_start, ignoretz=True)
    except Exception as exc:
        logger.warning(
            "Échec parsing RRULE pour l'événement %s : %s", event_dict.get("id"), exc
        )
        return [event_dict]

    scan_start = (
        range_start
        - datetime.timedelta(days=CALENDAR_EXPAND_SCAN_MARGIN_DAYS)
        - event_length
    )
    instances: list[dict[str, Any]] = []
    previous_start: Optional[datetime.datetime] = None

    for occurrence_start in rule.xafter(scan_start, inc=True):
        if occurrence_start > range_end:
            break
        if previous_start is not None and occurrence_start == previous_start:
            break
        previous_start = occurrence_start

        instance_start_ns = int(occurrence_start.replace(tzinfo=user_tz).timestamp() * NS_PER_SECOND)
        instance_end_ns = (
            instance_start_ns + event_length_ns if end_at_raw is not None else None
        )
        effective_end = instance_end_ns if instance_end_ns is not None else instance_start_ns
        if effective_end < int(range_start_ns):
            continue
        if instance_start_ns > int(range_end_ns):
            break

        if len(instances) >= max_instances:
            logger.warning(
                "Plafond de %d instances atteint pour l'événement %s",
                max_instances,
                event_dict.get("id"),
            )
            break

        instances.append(
            {
                **event_dict,
                "start_at": instance_start_ns,
                "end_at": instance_end_ns,
                "instance_id": f"{event_dict['id']}_{instance_start_ns}",
            }
        )

    return instances


def ns_from_date(year: int, month: int, day: int, tz: Optional[str] = None) -> int:
    """Convertit une date calendaire (00:00:00 local ou `tz`) en nanosecondes epoch."""
    zi = resolve_timezone(tz)
    naive = datetime.datetime(year, month, day)
    return _naive_to_epoch_ns(naive, zi)


# =============================================================================
# Helper resolve_model_defaults & Enregistrement Runtime
# =============================================================================


def _extract_model_meta_and_info(model_entry: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    if model_entry is None:
        return {}, {}
    if isinstance(model_entry, dict):
        info = model_entry.get("info")
        if isinstance(info, dict):
            meta = info.get("meta") if isinstance(info.get("meta"), dict) else {}
            return meta, info
        meta = model_entry.get("meta") if isinstance(model_entry.get("meta"), dict) else {}
        return meta, model_entry
    info_obj = getattr(model_entry, "info", None)
    if info_obj is not None:
        meta_obj = getattr(info_obj, "meta", None)
        if isinstance(meta_obj, dict):
            return meta_obj, {}
        if meta_obj is not None and hasattr(meta_obj, "model_dump"):
            return meta_obj.model_dump(), {}
    meta_direct = getattr(model_entry, "meta", None)
    if isinstance(meta_direct, dict):
        return meta_direct, {}
    return {}, {}


async def resolve_model_defaults(app: Any, model_id: str) -> dict[str, Any]:
    """Résout les valeurs par défaut d'un modèle (`image_generation` et `code_interpreter` exclus)."""
    models_map = getattr(getattr(app, "state", None), "MODELS", None)
    model_entry = models_map.get(model_id) if isinstance(models_map, dict) else None
    meta, _ = _extract_model_meta_and_info(model_entry)

    tool_ids = list(meta.get("toolIds") or []) if isinstance(meta.get("toolIds"), list) else []
    filter_ids = (
        list(meta.get("defaultFilterIds") or [])
        if isinstance(meta.get("defaultFilterIds"), list)
        else []
    )
    terminal_id = meta.get("terminalId")

    capabilities = meta.get("capabilities") if isinstance(meta.get("capabilities"), dict) else {}
    features: dict[str, Any] = {}
    if capabilities.get("web_search", True) and bool(
        await HostConfig.get("web.search.enable", False)
    ):
        features["web_search"] = True

    return {
        "tool_ids": tool_ids,
        "filter_ids": filter_ids,
        "terminal_id": terminal_id,
        "features": features,
    }


def register_channel_automation_runner(
    runner: Optional[Callable[..., Awaitable[Any]]],
) -> None:
    """Enregistre un exécuteur personnalisé pour les automatisations ciblant un canal."""
    global _CHANNEL_AUTOMATION_RUNNER
    _CHANNEL_AUTOMATION_RUNNER = runner


def register_scheduler_on_host_runtime(app: Any = None) -> None:
    """Enregistre les hooks du scheduler auprès de `HostRuntime` et `echo_turn_engine`."""
    kwargs: dict[str, Any] = {"resolve_model_defaults": resolve_model_defaults}
    if app is not None:
        kwargs["app"] = app
    HostRuntime.register(**kwargs)
    echo_turn_engine.register_post_turn_drain_hook(drain_queued_automations_for_chat)


# =============================================================================
# Variables temporelles, messages, droits propriétaire & JWT interne
# =============================================================================


def build_automation_prompt_variables(
    user: Any,
    now_dt: Optional[datetime.datetime] = None,
) -> dict[str, str]:
    """Construit le dictionnaire des variables de template temporelles et utilisateur."""
    raw_tz = getattr(user, "timezone", None) or os.environ.get("TZ")
    zi = resolve_timezone(raw_tz)
    if zi is not None:
        now = now_dt.astimezone(zi) if now_dt is not None else datetime.datetime.now(zi)
        tz_name = str(zi)
    else:
        now = now_dt if now_dt is not None else datetime.datetime.now().astimezone()
        tz_name = getattr(now.tzinfo, "key", None) or now.tzname() or DEFAULT_TIMEZONE_FALLBACK

    variables: dict[str, str] = {
        "{{USER_NAME}}": str(getattr(user, "name", None) or ""),
        "{{USER_EMAIL}}": str(getattr(user, "email", None) or ""),
        "{{CURRENT_DATETIME}}": now.strftime("%Y-%m-%d %H:%M:%S"),
        "{{CURRENT_DATE}}": now.strftime("%Y-%m-%d"),
        "{{CURRENT_TIME}}": now.strftime("%H:%M:%S"),
        "{{CURRENT_WEEKDAY}}": now.strftime("%A"),
        "{{CURRENT_TIMEZONE}}": tz_name,
    }
    user_info = getattr(user, "info", None)
    if isinstance(user_info, dict):
        location = str(user_info.get("location") or "").strip()
        if location:
            variables["{{USER_LOCATION}}"] = location
    return variables


def build_automation_user_message(
    prompt: str,
    automation: Any,
    *,
    parent_id: Optional[str] = None,
    message_id: Optional[str] = None,
    timestamp: Optional[int] = None,
) -> dict[str, Any]:
    """Construit le message utilisateur injecté pour l'exécution d'une automatisation."""
    msg_id = message_id or str(uuid.uuid4())
    ts = int(timestamp) if timestamp is not None else int(time.time())
    return {
        "id": msg_id,
        "parentId": parent_id,
        "childrenIds": [],
        "role": "user",
        "content": str(prompt or ""),
        "timestamp": ts,
        "models": [],
        "meta": {
            "automation_id": getattr(automation, "id", None),
            "automation_name": getattr(automation, "name", None),
            "is_automation": True,
        },
    }


def _resolve_user_memory_pref(user: Any) -> Optional[bool]:
    settings = getattr(user, "settings", None)
    if settings is None:
        return None
    if hasattr(settings, "model_dump"):
        settings = settings.model_dump()
    if not isinstance(settings, dict):
        return None
    ui_cfg = settings.get("ui")
    if isinstance(ui_cfg, dict) and "memory" in ui_cfg and ui_cfg["memory"] is not None:
        return bool(ui_cfg["memory"])
    return None


async def build_chat_completion_form_data(
    automation: Any,
    user: Any,
    *,
    chat_id: str,
    messages: list[dict[str, Any]],
    model_id: str,
    model_defaults: dict[str, Any],
    message_id: Optional[str] = None,
    parent_id: Optional[str] = None,
) -> dict[str, Any]:
    """Construit le payload transmis à `app.state.CHAT_COMPLETION_HANDLER`."""
    raw_features = model_defaults.get("features") if isinstance(model_defaults, dict) else {}
    features: dict[str, Any] = {
        k: v
        for k, v in (raw_features or {}).items()
        if k not in ("image_generation", "code_interpreter")
    }

    memory_pref = _resolve_user_memory_pref(user)
    if memory_pref is None:
        default_ui_mem = await HostConfig.get("ui.default_interface_settings.memory", None)
        if default_ui_mem is None:
            default_ui = await HostConfig.get("ui.default_interface_settings", None)
            if isinstance(default_ui, dict) and "memory" in default_ui:
                default_ui_mem = default_ui.get("memory")
        if default_ui_mem is not None:
            memory_pref = bool(default_ui_mem)
        else:
            memory_pref = bool(await HostConfig.get("memories.enable", False))
    features["memory"] = bool(memory_pref)

    variables = build_automation_prompt_variables(user)
    auto_id = getattr(automation, "id", "")
    return {
        "model": model_id,
        "messages": list(messages),
        "stream": True,
        "chat_id": chat_id,
        "id": message_id or str(uuid.uuid4()),
        "parent_id": parent_id,
        "session_id": f"automation:{auto_id}",
        "automation_id": auto_id,
        "variables": variables,
        "tool_ids": list((model_defaults or {}).get("tool_ids") or []),
        "filter_ids": list((model_defaults or {}).get("filter_ids") or []),
        "terminal_id": (model_defaults or {}).get("terminal_id"),
        "features": features,
    }


async def _verify_automation_owner(
    automation: Any,
) -> tuple[Optional[Any], Optional[Any], Optional[str]]:
    owner_id = getattr(automation, "user_id", None)
    if not owner_id:
        return None, None, AUTOMATION_ERR_INACTIVE_OWNER
    user = await HostUsers.get_user_by_id(owner_id)
    auth = await HostAuths.get_auth_by_id(owner_id)
    if user is None or auth is None:
        return None, None, AUTOMATION_ERR_INACTIVE_OWNER
    if getattr(user, "role", None) not in AUTOMATION_ALLOWED_OWNER_ROLES:
        return None, None, AUTOMATION_ERR_INACTIVE_OWNER
    if not bool(getattr(auth, "active", False)):
        return None, None, AUTOMATION_ERR_INACTIVE_OWNER

    if getattr(user, "role", None) != "admin":
        user_info = getattr(user, "info", None)
        perms = user_info.get("permissions") if isinstance(user_info, dict) else None
        feat_perms = perms.get("features") if isinstance(perms, dict) else None
        if isinstance(feat_perms, dict) and "automations" in feat_perms:
            allowed = bool(feat_perms.get("automations"))
        else:
            allowed = bool(await HostConfig.get("user.permissions.features.automations", True))
        if not allowed:
            return None, None, AUTOMATION_ERR_INACTIVE_OWNER

    return user, auth, None


async def _mint_automation_token(user: Any, auth: Any) -> str:
    raw_ttl = await HostConfig.get(
        "automations.auth_token_expires_in", AUTOMATION_DEFAULT_TOKEN_EXPIRES_IN
    )
    raw_ttl_str = str(raw_ttl).strip() if raw_ttl is not None else AUTOMATION_DEFAULT_TOKEN_EXPIRES_IN
    if raw_ttl_str == "-1":
        expires_delta: Optional[datetime.timedelta] = None
    else:
        parsed_delta = echo_turn_engine.parse_duration(raw_ttl_str)
        expires_delta = (
            parsed_delta
            if parsed_delta is not None
            else datetime.timedelta(seconds=AUTOMATION_FALLBACK_TOKEN_EXPIRES_SEC)
        )

    payload = {
        "id": getattr(user, "id", ""),
        "typ": AUTOMATION_JWT_TOKEN_TYPE,
        "session_stamp": getattr(auth, "session_stamp", None),
    }
    return HostRuntime.create_token(payload, expires_delta=expires_delta)


def _make_internal_request(app: Any, token: str) -> SimpleNamespace:
    return SimpleNamespace(
        app=app,
        headers={"authorization": f"Bearer {token}"},
        state=SimpleNamespace(),
    )


async def _notify_automation_failure(
    automation: Any,
    error_message: str,
    *,
    run_id: Optional[str] = None,
    chat_id: Optional[str] = None,
) -> None:
    user_id = str(getattr(automation, "user_id", "") or "").strip()
    auto_id = str(getattr(automation, "id", "") or "").strip()
    auto_name = str(getattr(automation, "name", "") or auto_id)
    if not user_id or not auto_id:
        return
    event_key = f"automation:{auto_id}:failed:{run_id or int(time.time_ns())}"
    try:
        await HostNotifications.insert_notifications(
            recipients={user_id: AUTOMATION_FAILED_EVENT_TYPE},
            event_key=event_key,
            actor_id=user_id,
            resource_type="automation",
            resource_id=auto_id,
            object_type="automation_run" if run_id else "automation",
            object_id=run_id or auto_id,
            data={
                "automation_id": auto_id,
                "automation_name": auto_name,
                "run_id": run_id,
                "chat_id": chat_id,
                "error": error_message,
            },
        )
    except Exception as exc:
        logger.warning("Échec création notification échec automation %s : %s", auto_id, exc)

    wm = get_window_manager()
    try:
        await wm.send_toast(
            user_id,
            error_message,
            level="error",
            title=auto_name or "Automation",
            chat_id=chat_id or "",
        )
    except Exception as exc:
        logger.warning("Échec toast échec automation %s : %s", auto_id, exc)
    try:
        await wm.emit_notifications_changed(user_id)
    except Exception as exc:
        logger.warning("Échec emit_notifications_changed %s : %s", user_id, exc)
    try:
        await wm.broadcast(
            user_id,
            {
                "type": "automation:result",
                "automation_id": auto_id,
                "run_id": run_id,
                "chat_id": chat_id,
                "status": AUTOMATION_RUN_STATUS_ERROR,
                "error": error_message,
            },
        )
    except Exception as exc:
        logger.warning("Échec broadcast automation:result %s : %s", auto_id, exc)


async def _notify_automation_success(
    automation: Any,
    *,
    run_id: Optional[str] = None,
    chat_id: Optional[str] = None,
) -> None:
    user_id = str(getattr(automation, "user_id", "") or "").strip()
    auto_id = str(getattr(automation, "id", "") or "").strip()
    if not user_id or not auto_id:
        return
    try:
        await get_window_manager().broadcast(
            user_id,
            {
                "type": "automation:result",
                "automation_id": auto_id,
                "run_id": run_id,
                "chat_id": chat_id,
                "status": AUTOMATION_RUN_STATUS_SUCCESS,
            },
        )
    except Exception as exc:
        logger.warning("Échec broadcast automation:result success %s : %s", auto_id, exc)


# =============================================================================
# File FIFO, Coalescing, Exécution des cibles & Canal (1A + 2A)
# =============================================================================


async def _is_chat_busy(app: Any, chat_id: str) -> bool:
    if not chat_id:
        return False
    if await echo_turn_engine.get_turn_registry().has_active_tasks(None, chat_id):
        return True
    if await HostRuntime.has_active_tasks(None, chat_id):
        return True
    pending = await HostChatMessages.get_chat_ids_with_pending_approval([chat_id])
    if chat_id in pending:
        return True
    clone_lock = echo_paths._CHAT_CLONE_LOCKS.get(chat_id)
    if clone_lock is not None and clone_lock.locked():
        return True
    return False


def _extract_messages_map_from_chat(chat_obj: Any) -> dict[str, Any]:
    if chat_obj is None:
        return {}
    raw_chat = getattr(chat_obj, "chat", None)
    if isinstance(raw_chat, dict):
        history = raw_chat.get("history")
        if isinstance(history, dict) and isinstance(history.get("messages"), dict):
            return history["messages"]
    return {}


def _extract_current_id_from_chat(chat_obj: Any) -> Optional[str]:
    if chat_obj is None:
        return None
    raw_chat = getattr(chat_obj, "chat", None)
    if isinstance(raw_chat, dict):
        history = raw_chat.get("history")
        if isinstance(history, dict) and history.get("currentId"):
            return str(history["currentId"])
    return getattr(chat_obj, "current_message_id", None)


def _resolve_active_parent_id(chat_obj: Any) -> Optional[str]:
    """Remonte `parentId` si le dernier message assistant est vide et non terminé."""
    messages = _extract_messages_map_from_chat(chat_obj)
    current_id = _extract_current_id_from_chat(chat_obj)
    if not current_id or not isinstance(messages, dict):
        return current_id
    cur_msg = messages.get(current_id)
    if not isinstance(cur_msg, dict):
        return current_id
    if (
        cur_msg.get("role") == "assistant"
        and cur_msg.get("done") is False
        and not cur_msg.get("content")
        and not cur_msg.get("output")
    ):
        return cur_msg.get("parentId")
    return current_id


def _build_conversation_messages_for_handler(
    chat_obj: Any,
    user_msg: dict[str, Any],
) -> list[dict[str, Any]]:
    messages_map = _extract_messages_map_from_chat(chat_obj)
    if not messages_map:
        return [{"role": "user", "content": user_msg.get("content", "")}]
    chain: list[dict[str, Any]] = []
    cursor = user_msg.get("parentId")
    seen: set[str] = set()
    while cursor and cursor not in seen:
        seen.add(cursor)
        node = messages_map.get(cursor)
        if not isinstance(node, dict):
            break
        role = node.get("role")
        content = node.get("content")
        if role in ("user", "assistant", "system") and content is not None:
            chain.append({"role": role, "content": content})
        cursor = node.get("parentId")
    chain.reverse()
    chain.append({"role": "user", "content": user_msg.get("content", "")})
    return chain


async def _invoke_completion_handler(
    handler: Callable[..., Any],
    request: Any,
    form_data: dict[str, Any],
    user: Any,
) -> Any:
    sig = inspect.signature(handler)
    params = sig.parameters
    if "request" in params and "form_data" in params and "user" in params:
        result = handler(request=request, form_data=form_data, user=user)
    elif len(params) >= 3:
        result = handler(request, form_data, user)
    else:
        result = handler(request, form_data)
    if inspect.isawaitable(result):
        return await result
    return result


def _is_completed_assistant_reply(result: Any, chat_obj: Any, user_msg_id: str) -> bool:
    if isinstance(result, dict):
        choices = result.get("choices")
        if isinstance(choices, list) and choices:
            first = choices[0]
            if isinstance(first, dict):
                msg = first.get("message") or first.get("delta")
                if isinstance(msg, dict) and str(msg.get("content") or "").strip():
                    return True
        if str(result.get("content") or "").strip():
            return True
        if result.get("done") is True:
            return True
        if result.get("status") == AUTOMATION_RUN_STATUS_SUCCESS:
            return True

    messages_map = _extract_messages_map_from_chat(chat_obj)
    for msg in messages_map.values():
        if not isinstance(msg, dict):
            continue
        if msg.get("role") != "assistant":
            continue
        if user_msg_id and msg.get("parentId") != user_msg_id:
            continue
        if msg.get("done") is True and (
            str(msg.get("content") or "").strip() or bool(msg.get("output"))
        ):
            return True
    return False


def _get_automation_target(automation: Any) -> tuple[str, dict[str, Any]]:
    data = automation.data if isinstance(getattr(automation, "data", None), dict) else {}
    target = data.get("target") if isinstance(data.get("target"), dict) else {}
    target_type = str(target.get("type") or AUTOMATION_TARGET_CHAT).strip().lower()
    return target_type, target


def _get_automation_prompt(automation: Any) -> str:
    data = automation.data if isinstance(getattr(automation, "data", None), dict) else {}
    return str(data.get("prompt") or "")


def _get_automation_model_id(automation: Any) -> str:
    data = automation.data if isinstance(getattr(automation, "data", None), dict) else {}
    return str(data.get("model_id") or data.get("model") or "")


async def _fail_and_pause_automation(
    automation: Any,
    reason: str,
    *,
    run_id: Optional[str] = None,
    chat_id: Optional[str] = None,
) -> Optional[Any]:
    auto_id = getattr(automation, "id", "")
    await HostAutomations.pause_by_id(auto_id, reason=reason)
    if run_id:
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=reason
        )
        run = None
    else:
        run = await HostAutomationRuns.insert(
            auto_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=reason
        )
        run_id = getattr(run, "id", None)
    await _notify_automation_failure(automation, reason, run_id=run_id, chat_id=chat_id)
    return run


async def _execute_new_chat_turn(
    app: Any,
    automation: Any,
    user: Any,
    auth: Any,
    *,
    persist_target: bool = False,
) -> Optional[Any]:
    auto_id = automation.id
    prompt = _get_automation_prompt(automation)
    model_id = _get_automation_model_id(automation)
    folder_id = getattr(automation, "folder_id", None)

    if folder_id:
        folder = await HostFolders.get_folder_by_id_and_user_id(folder_id, user.id)
        if folder is None:
            await HostAutomations.clear_folder_ids(user.id, [folder_id])
            folder_id = None

    user_msg = build_automation_user_message(prompt, automation)
    chat_payload: dict[str, Any] = {
        "chat": {
            "title": getattr(automation, "name", None) or "Automation",
            "models": [model_id] if model_id else [],
            "history": {
                "messages": {user_msg["id"]: user_msg},
                "currentId": user_msg["id"],
            },
        },
        "folder_id": folder_id,
        "meta": {"automation_id": auto_id},
    }
    chat_obj = await HostChats.insert_new_chat(user.id, chat_payload)
    if chat_obj is None:
        return await _fail_and_pause_automation(automation, AUTOMATION_ERR_MISSING_CHAT)
    chat_id = chat_obj.id

    if persist_target:
        await HostAutomations.set_target_chat_id(auto_id, chat_id)

    try:
        await get_window_manager().emit_turn_meta(user.id, chat_id, "list", {})
    except Exception as exc:
        logger.warning("Échec emit_turn_meta list pour %s : %s", chat_id, exc)

    run = await HostAutomationRuns.insert(
        auto_id, AUTOMATION_RUN_STATUS_RUNNING, chat_id=chat_id
    )
    run_id = run.id

    handler = getattr(getattr(app, "state", None), "CHAT_COMPLETION_HANDLER", None)
    if not callable(handler):
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=AUTOMATION_ERR_NO_HANDLER
        )
        await _notify_automation_failure(
            automation, AUTOMATION_ERR_NO_HANDLER, run_id=run_id, chat_id=chat_id
        )
        return run

    token = await _mint_automation_token(user, auth)
    req = _make_internal_request(app, token)
    model_defaults = await resolve_model_defaults(app, model_id)
    form_data = await build_chat_completion_form_data(
        automation,
        user,
        chat_id=chat_id,
        messages=[{"role": "user", "content": prompt}],
        model_id=model_id,
        model_defaults=model_defaults,
        parent_id=user_msg["id"],
    )

    ctx_token = ECHO_AUTOMATION_CONTEXT.set(
        {
            "is_automation": True,
            "automation_id": auto_id,
            "run_id": run_id,
            "chat_id": chat_id,
            "user_id": user.id,
        }
    )
    try:
        result = await _invoke_completion_handler(handler, req, form_data, user)
    except asyncio.CancelledError:
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=AUTOMATION_ERR_CANCELLED
        )
        raise
    except Exception as exc:
        err_msg = str(exc)
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=err_msg
        )
        await _notify_automation_failure(automation, err_msg, run_id=run_id, chat_id=chat_id)
        return run
    finally:
        ECHO_AUTOMATION_CONTEXT.reset(ctx_token)

    refreshed_chat = await HostChats.get_chat_by_id(chat_id)
    if _is_completed_assistant_reply(result, refreshed_chat, user_msg["id"]):
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_SUCCESS, chat_id=chat_id
        )
        await _notify_automation_success(automation, run_id=run_id, chat_id=chat_id)
    else:
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=AUTOMATION_ERR_EMPTY_REPLY
        )
        await _notify_automation_failure(
            automation, AUTOMATION_ERR_EMPTY_REPLY, run_id=run_id, chat_id=chat_id
        )
    return run


async def _execute_queued_chat_turn(
    app: Any,
    automation: Any,
    run: Any,
    user: Any,
    auth: Any,
    chat_obj: Any,
    parent_id: Optional[str],
) -> None:
    chat_id = chat_obj.id
    run_id = run.id
    auto_id = automation.id
    prompt = _get_automation_prompt(automation)
    model_id = _get_automation_model_id(automation)

    handler = getattr(getattr(app, "state", None), "CHAT_COMPLETION_HANDLER", None)
    if not callable(handler):
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=AUTOMATION_ERR_NO_HANDLER
        )
        await _notify_automation_failure(
            automation, AUTOMATION_ERR_NO_HANDLER, run_id=run_id, chat_id=chat_id
        )
        return

    user_msg = build_automation_user_message(prompt, automation, parent_id=parent_id)
    await HostChats.append_message_to_chat_history_atomic(
        chat_id, user_msg["id"], user_msg, user_id=user.id
    )
    messages = _build_conversation_messages_for_handler(chat_obj, user_msg)
    token = await _mint_automation_token(user, auth)
    req = _make_internal_request(app, token)
    model_defaults = await resolve_model_defaults(app, model_id)
    form_data = await build_chat_completion_form_data(
        automation,
        user,
        chat_id=chat_id,
        messages=messages,
        model_id=model_id,
        model_defaults=model_defaults,
        parent_id=user_msg["id"],
    )

    ctx_token = ECHO_AUTOMATION_CONTEXT.set(
        {
            "is_automation": True,
            "automation_id": auto_id,
            "run_id": run_id,
            "chat_id": chat_id,
            "user_id": user.id,
        }
    )
    try:
        result = await _invoke_completion_handler(handler, req, form_data, user)
    except asyncio.CancelledError:
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=AUTOMATION_ERR_CANCELLED
        )
        raise
    except Exception as exc:
        err_msg = str(exc)
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=err_msg
        )
        await _notify_automation_failure(automation, err_msg, run_id=run_id, chat_id=chat_id)
        return
    finally:
        ECHO_AUTOMATION_CONTEXT.reset(ctx_token)

    refreshed_chat = await HostChats.get_chat_by_id(chat_id)
    if _is_completed_assistant_reply(result, refreshed_chat, user_msg["id"]):
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_SUCCESS, chat_id=chat_id
        )
        await _notify_automation_success(automation, run_id=run_id, chat_id=chat_id)
    else:
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=AUTOMATION_ERR_EMPTY_REPLY
        )
        await _notify_automation_failure(
            automation, AUTOMATION_ERR_EMPTY_REPLY, run_id=run_id, chat_id=chat_id
        )


async def _default_execute_channel_automation_turn(
    app: Any,
    automation: Any,
    run: Any,
    user: Any,
    auth: Any,
    chat_obj: Any,
    parent_id: Optional[str],
) -> None:
    """Exécution par défaut d'une automatisation sur canal partagé (règles 1A + 2A)."""
    chat_id = chat_obj.id
    run_id = run.id
    auto_id = automation.id

    # Re-vérification défensive 1A + 2A juste avant écriture/émission
    if not is_channel_chat(getattr(chat_obj, "meta", None)):
        await _fail_and_pause_automation(
            automation, AUTOMATION_ERR_TYPE_MISMATCH, run_id=run_id, chat_id=chat_id
        )
        return
    if getattr(chat_obj, "user_id", None) != getattr(user, "id", None):
        await _fail_and_pause_automation(
            automation, AUTOMATION_ERR_CHANNEL_MASTER_ONLY, run_id=run_id, chat_id=chat_id
        )
        return

    handler = getattr(getattr(app, "state", None), "CHAT_COMPLETION_HANDLER", None)
    if not callable(handler):
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=AUTOMATION_ERR_NO_HANDLER
        )
        await _notify_automation_failure(
            automation, AUTOMATION_ERR_NO_HANDLER, run_id=run_id, chat_id=chat_id
        )
        return

    prompt = _get_automation_prompt(automation)
    model_id = _get_automation_model_id(automation)
    user_msg = build_automation_user_message(prompt, automation, parent_id=parent_id)
    await HostChats.append_message_to_chat_history_atomic(
        chat_id, user_msg["id"], user_msg, user_id=user.id
    )

    channel_ctx = {
        "role": "echo_0",
        "channel_id": chat_id,
        "master_uid": user.id,
        "automation_id": auto_id,
        "is_automation": True,
    }
    try:
        echo_channels.seal_silent_channel_message(
            master_uid=user.id,
            channel_id=chat_id,
            message_id=user_msg["id"],
            text=prompt,
            speaker_name=str(getattr(user, "name", None) or "Utilisateur"),
            speaker_gender=getattr(user, "gender", "X") or "X",
            role_label="Maître",
            parent_id=parent_id,
            updated_at=user_msg.get("timestamp"),
            channel_ctx=channel_ctx,
        )
    except Exception as exc:
        logger.warning("Scellement silencieux canal ignoré pour %s : %s", chat_id, exc)

    try:
        await get_window_manager().emit_channel_message(
            user.id,
            chat_id,
            user_msg["id"],
            {user_msg["id"]: user_msg},
            current_id=user_msg["id"],
            author_user_id=user.id,
        )
    except Exception as exc:
        logger.warning("Échec emit_channel_message pour %s : %s", chat_id, exc)

    messages = _build_conversation_messages_for_handler(chat_obj, user_msg)
    token = await _mint_automation_token(user, auth)
    req = _make_internal_request(app, token)
    model_defaults = await resolve_model_defaults(app, model_id)
    form_data = await build_chat_completion_form_data(
        automation,
        user,
        chat_id=chat_id,
        messages=messages,
        model_id=model_id,
        model_defaults=model_defaults,
        parent_id=user_msg["id"],
    )
    form_data["metadata"] = {
        **(form_data.get("metadata") if isinstance(form_data.get("metadata"), dict) else {}),
        "asst_meta": {"is_echo0": True, "automation_id": auto_id},
    }

    chan_token = echo_channels.ECHO_CHANNEL_CONTEXT.set(channel_ctx)
    auto_token = ECHO_AUTOMATION_CONTEXT.set(
        {
            "is_automation": True,
            "automation_id": auto_id,
            "run_id": run_id,
            "chat_id": chat_id,
            "user_id": user.id,
            "is_channel": True,
        }
    )
    try:
        result = await _invoke_completion_handler(handler, req, form_data, user)
    except asyncio.CancelledError:
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=AUTOMATION_ERR_CANCELLED
        )
        raise
    except Exception as exc:
        err_msg = str(exc)
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=err_msg
        )
        await _notify_automation_failure(automation, err_msg, run_id=run_id, chat_id=chat_id)
        return
    finally:
        ECHO_AUTOMATION_CONTEXT.reset(auto_token)
        echo_channels.ECHO_CHANNEL_CONTEXT.reset(chan_token)

    refreshed_chat = await HostChats.get_chat_by_id(chat_id)
    if _is_completed_assistant_reply(result, refreshed_chat, user_msg["id"]):
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_SUCCESS, chat_id=chat_id
        )
        await _notify_automation_success(automation, run_id=run_id, chat_id=chat_id)
    else:
        await HostAutomationRuns.update_status(
            run_id, AUTOMATION_RUN_STATUS_ERROR, chat_id=chat_id, error=AUTOMATION_ERR_EMPTY_REPLY
        )
        await _notify_automation_failure(
            automation, AUTOMATION_ERR_EMPTY_REPLY, run_id=run_id, chat_id=chat_id
        )


async def execute_automation(app: Any, automation: Any) -> Optional[Any]:
    """Orchestre le lancement d'une automatisation avec coalescing et routage par cible."""
    auto_id = getattr(automation, "id", "")
    if not auto_id:
        return None
    if await HostAutomations.has_inflight_run(auto_id):
        return None

    target_type, target = _get_automation_target(automation)
    if target_type not in AUTOMATION_VALID_TARGETS:
        return await _fail_and_pause_automation(automation, AUTOMATION_ERR_INVALID_TARGET)

    user, auth, owner_err = await _verify_automation_owner(automation)
    if owner_err is not None or user is None or auth is None:
        return await _fail_and_pause_automation(
            automation, owner_err or AUTOMATION_ERR_INACTIVE_OWNER
        )

    if target_type in (AUTOMATION_TARGET_CHAT, AUTOMATION_TARGET_NEW_CHAT):
        return await _execute_new_chat_turn(app, automation, user, auth, persist_target=False)

    if target_type == AUTOMATION_TARGET_PERSISTENT_CHAT:
        existing_cid = str(target.get("chat_id") or "").strip()
        if not existing_cid:
            return await _execute_new_chat_turn(app, automation, user, auth, persist_target=True)
        chat_obj = await HostChats.get_chat_by_id(existing_cid)
        if chat_obj is None:
            return await _fail_and_pause_automation(automation, AUTOMATION_ERR_MISSING_CHAT)
        if (
            not is_saved_chat_id(existing_cid)
            or is_internal_chat(getattr(chat_obj, "meta", None))
            or is_channel_chat(getattr(chat_obj, "meta", None))
            or getattr(chat_obj, "user_id", None) != getattr(automation, "user_id", None)
        ):
            return await _fail_and_pause_automation(
                automation, AUTOMATION_ERR_TYPE_MISMATCH, chat_id=existing_cid
            )
        run = await HostAutomationRuns.insert(
            auto_id, AUTOMATION_RUN_STATUS_QUEUED, chat_id=existing_cid
        )
        await drain_queued_automations_for_chat(existing_cid, app=app)
        return run

    if target_type == AUTOMATION_TARGET_EXISTING_CHAT:
        chat_id = str(target.get("chat_id") or "").strip()
        if not chat_id:
            return await _fail_and_pause_automation(automation, AUTOMATION_ERR_MISSING_TARGET_CHAT)
        chat_obj = await HostChats.get_chat_by_id(chat_id)
        if chat_obj is None:
            return await _fail_and_pause_automation(automation, AUTOMATION_ERR_MISSING_CHAT)
        if (
            not is_saved_chat_id(chat_id)
            or is_internal_chat(getattr(chat_obj, "meta", None))
            or is_channel_chat(getattr(chat_obj, "meta", None))
            or getattr(chat_obj, "user_id", None) != getattr(automation, "user_id", None)
        ):
            return await _fail_and_pause_automation(
                automation, AUTOMATION_ERR_TYPE_MISMATCH, chat_id=chat_id
            )
        run = await HostAutomationRuns.insert(
            auto_id, AUTOMATION_RUN_STATUS_QUEUED, chat_id=chat_id
        )
        await drain_queued_automations_for_chat(chat_id, app=app)
        return run

    # target_type == AUTOMATION_TARGET_CHANNEL (règle 1A : Maître du canal uniquement)
    channel_id = str(target.get("channel_id") or target.get("chat_id") or "").strip()
    if not channel_id:
        return await _fail_and_pause_automation(automation, AUTOMATION_ERR_MISSING_TARGET_CHAT)
    chat_obj = await HostChats.get_chat_by_id(channel_id)
    if chat_obj is None:
        return await _fail_and_pause_automation(automation, AUTOMATION_ERR_MISSING_CHAT)
    if (
        not is_saved_chat_id(channel_id)
        or is_internal_chat(getattr(chat_obj, "meta", None))
        or not is_channel_chat(getattr(chat_obj, "meta", None))
    ):
        return await _fail_and_pause_automation(
            automation, AUTOMATION_ERR_TYPE_MISMATCH, chat_id=channel_id
        )
    if getattr(chat_obj, "user_id", None) != getattr(automation, "user_id", None):
        return await _fail_and_pause_automation(
            automation, AUTOMATION_ERR_CHANNEL_MASTER_ONLY, chat_id=channel_id
        )

    run = await HostAutomationRuns.insert(
        auto_id, AUTOMATION_RUN_STATUS_QUEUED, chat_id=channel_id
    )
    await drain_queued_automations_for_chat(channel_id, app=app)
    return run


async def drain_queued_automations_for_chat(chat_id: str, app: Any = None) -> int:
    """Dépile en FIFO les runs en attente pour `chat_id` (signature compatible 1 argument)."""
    if not chat_id or chat_id in _draining_chats:
        return 0
    eff_app = app if app is not None else HostRuntime.get_app()
    _draining_chats.add(chat_id)
    processed = 0
    max_wait_ns = AUTOMATION_QUEUE_MAX_WAIT_SEC * NS_PER_SECOND

    try:
        while True:
            run_to_exec = None
            automation = None
            user = None
            auth = None
            chat_obj = None
            parent_id: Optional[str] = None
            expected_channel = False

            async with echo_turn_engine.get_chat_turn_lock(chat_id):
                if await _is_chat_busy(eff_app, chat_id):
                    break
                run = await HostAutomationRuns.get_next_queued_for_chat(chat_id)
                if run is None:
                    break

                # TTL 3h sur la file d'attente
                if (time.time_ns() - int(run.created_at or 0)) > max_wait_ns:
                    await HostAutomationRuns.update_status(
                        run.id,
                        AUTOMATION_RUN_STATUS_ERROR,
                        chat_id=chat_id,
                        error=AUTOMATION_ERR_QUEUE_TIMEOUT,
                    )
                    auto_tmp = await HostAutomations.get_by_id(run.automation_id)
                    if auto_tmp is not None:
                        await _notify_automation_failure(
                            auto_tmp,
                            AUTOMATION_ERR_QUEUE_TIMEOUT,
                            run_id=run.id,
                            chat_id=chat_id,
                        )
                    continue

                automation = await HostAutomations.get_by_id(run.automation_id)
                if automation is None or not bool(getattr(automation, "is_active", False)):
                    await HostAutomationRuns.update_status(
                        run.id,
                        AUTOMATION_RUN_STATUS_ERROR,
                        chat_id=chat_id,
                        error=AUTOMATION_ERR_INACTIVE_OWNER,
                    )
                    continue

                user, auth, owner_err = await _verify_automation_owner(automation)
                if owner_err is not None or user is None or auth is None:
                    await _fail_and_pause_automation(
                        automation,
                        owner_err or AUTOMATION_ERR_INACTIVE_OWNER,
                        run_id=run.id,
                        chat_id=chat_id,
                    )
                    continue

                chat_obj = await HostChats.get_chat_by_id(chat_id)
                if chat_obj is None:
                    await _fail_and_pause_automation(
                        automation,
                        AUTOMATION_ERR_MISSING_CHAT,
                        run_id=run.id,
                        chat_id=chat_id,
                    )
                    continue

                target_type, _ = _get_automation_target(automation)
                expected_channel = target_type == AUTOMATION_TARGET_CHANNEL
                chat_meta = getattr(chat_obj, "meta", None)
                if (
                    not is_saved_chat_id(chat_id)
                    or is_internal_chat(chat_meta)
                    or is_channel_chat(chat_meta) != expected_channel
                ):
                    await _fail_and_pause_automation(
                        automation,
                        AUTOMATION_ERR_TYPE_MISMATCH,
                        run_id=run.id,
                        chat_id=chat_id,
                    )
                    continue

                if getattr(chat_obj, "user_id", None) != getattr(automation, "user_id", None):
                    reason = (
                        AUTOMATION_ERR_CHANNEL_MASTER_ONLY
                        if expected_channel
                        else AUTOMATION_ERR_TYPE_MISMATCH
                    )
                    await _fail_and_pause_automation(
                        automation, reason, run_id=run.id, chat_id=chat_id
                    )
                    continue

                parent_id = _resolve_active_parent_id(chat_obj)
                await HostAutomationRuns.update_status(
                    run.id, AUTOMATION_RUN_STATUS_RUNNING, chat_id=chat_id
                )
                run_to_exec = run

            if run_to_exec is None:
                continue

            # Verrou de tour relâché avant l'appel effectif au modèle / runner canal
            if expected_channel:
                runner = _CHANNEL_AUTOMATION_RUNNER or _default_execute_channel_automation_turn
                await runner(eff_app, automation, run_to_exec, user, auth, chat_obj, parent_id)
            else:
                await _execute_queued_chat_turn(
                    eff_app, automation, run_to_exec, user, auth, chat_obj, parent_id
                )
            processed += 1
    finally:
        _draining_chats.discard(chat_id)

    return processed


# =============================================================================
# Alertes Calendrier (_check_calendar_alerts)
# =============================================================================


def _claim_calendar_event_alert_sync(
    event_id: str,
    expected_start_at: int,
    *,
    db_path: Optional[str] = None,
) -> bool:
    """Marque atomiquement un événement calendrier comme alerté pour `expected_start_at`."""
    if not event_id:
        return False
    now_ns = int(time.time_ns())
    with open_webui_db(readonly=False, db_path=db_path) as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            row = conn.execute(
                "SELECT start_at, is_cancelled, meta FROM calendar_event WHERE id = ? LIMIT 1",
                (event_id,),
            ).fetchone()
            if row is None:
                conn.rollback()
                return False
            if int(row["is_cancelled"] or 0) != 0:
                conn.rollback()
                return False
            if int(row["start_at"]) != int(expected_start_at):
                conn.rollback()
                return False
            raw_meta = row["meta"]
            meta: dict[str, Any] = {}
            if raw_meta:
                try:
                    parsed = json.loads(raw_meta)
                    if isinstance(parsed, dict):
                        meta = parsed
                except (ValueError, TypeError):
                    meta = {}
            if meta.get("alerted_at") == int(expected_start_at):
                conn.rollback()
                return False
            meta["alerted_at"] = int(expected_start_at)
            conn.execute(
                "UPDATE calendar_event SET meta = ?, updated_at = ? WHERE id = ?",
                (json.dumps(meta, ensure_ascii=False), now_ns, event_id),
            )
            conn.commit()
            return True
        except Exception:
            conn.rollback()
            raise


async def _check_calendar_alerts(
    app: Any = None,
    *,
    now_ns: Optional[int] = None,
    db_path: Optional[str] = None,
) -> int:
    """Détecte les événements calendrier imminents et diffuse alertes + notifications."""
    del app
    eff_now_ns = int(now_ns) if now_ns is not None else int(time.time_ns())
    lookahead_ns = CALENDAR_ALERT_LOOKAHEAD_MINUTES * NS_PER_MINUTE
    grace_ns = (SCHEDULER_POLL_INTERVAL + CALENDAR_ALERT_GRACE_BUFFER_SEC) * NS_PER_SECOND
    events = await HostCalendarEvents.get_upcoming_events(eff_now_ns, lookahead_ns, grace_ns)
    wm = get_window_manager()
    alerted_count = 0

    for cal_event in events:
        meta = getattr(cal_event, "meta", None)
        if isinstance(meta, dict) and meta.get("alerted_at") == int(cal_event.start_at):
            continue
        claimed = await asyncio.to_thread(
            _claim_calendar_event_alert_sync,
            cal_event.id,
            int(cal_event.start_at),
            db_path=db_path,
        )
        if not claimed:
            continue

        minutes_until = max(0, round((int(cal_event.start_at) - eff_now_ns) / NS_PER_MINUTE))
        event_key = f"calendar:{cal_event.id}:{int(cal_event.start_at)}"
        data = {
            "event_id": cal_event.id,
            "calendar_id": cal_event.calendar_id,
            "title": cal_event.title,
            "description": getattr(cal_event, "description", None) or "",
            "location": getattr(cal_event, "location", None) or "",
            "start_at": int(cal_event.start_at),
            "minutes_until": minutes_until,
        }
        try:
            await HostNotifications.insert_notifications(
                recipients={cal_event.user_id: CALENDAR_ALERT_EVENT_TYPE},
                event_key=event_key,
                actor_id=cal_event.user_id,
                resource_type="calendar",
                resource_id=cal_event.calendar_id,
                object_type="calendar_event",
                object_id=cal_event.id,
                data=data,
            )
        except Exception as exc:
            logger.warning("Échec notification alerte calendrier %s : %s", cal_event.id, exc)

        try:
            await wm.emit_calendar_alert(
                cal_event.user_id,
                event_id=cal_event.id,
                title=cal_event.title,
                start_at=int(cal_event.start_at),
                minutes_until=minutes_until,
                calendar_id=cal_event.calendar_id,
                description=data["description"],
                location=data["location"],
            )
            await wm.emit_notifications_changed(cal_event.user_id)
        except Exception as exc:
            logger.warning("Échec diffusion WM alerte calendrier %s : %s", cal_event.id, exc)
        alerted_count += 1

    return alerted_count


# =============================================================================
# Boucle unifiée du scheduler
# =============================================================================


async def _sleep_interruptible(
    seconds: float,
    stop_event: Optional[asyncio.Event],
) -> None:
    if seconds <= 0:
        return
    if stop_event is None:
        await asyncio.sleep(seconds)
        return
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=seconds)
    except (TimeoutError, asyncio.TimeoutError):
        return


async def scheduler_worker_loop(
    app: Any,
    *,
    stop_event: Optional[asyncio.Event] = None,
    max_iterations: Optional[int] = None,
) -> None:
    """Boucle unifiée exécutant les automatisations dues, la file FIFO et les alertes calendrier."""
    try:
        await HostAutomations.fail_stale_inflight_on_startup()
    except Exception as exc:
        logger.warning("Échec nettoyage initial des runs en vol : %s", exc)

    iterations = 0
    next_poll_at = 0.0
    try:
        while True:
            if stop_event is not None and stop_event.is_set():
                break
            if max_iterations is not None and iterations >= max_iterations:
                break

            now_mono = time.monotonic()
            if iterations == 0 or now_mono >= next_poll_at:
                try:
                    if bool(await HostConfig.get("automations.enable", True)):
                        due_list = await HostAutomations.claim_due(
                            time.time_ns(), limit=SCHEDULER_CLAIM_DUE_LIMIT
                        )
                        for automation in due_list:
                            try:
                                await execute_automation(app, automation)
                            except asyncio.CancelledError:
                                raise
                            except Exception as exc:
                                logger.warning(
                                    "Erreur exécution automation %s : %s",
                                    getattr(automation, "id", "?"),
                                    exc,
                                )

                        queued_chats = await HostAutomationRuns.list_queued_chat_ids(
                            limit=SCHEDULER_QUEUED_CHATS_LIMIT
                        )
                        for cid in queued_chats:
                            try:
                                await drain_queued_automations_for_chat(cid, app=app)
                            except asyncio.CancelledError:
                                raise
                            except Exception as exc:
                                logger.warning("Erreur drain FIFO chat %s : %s", cid, exc)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Erreur cycle automations du scheduler : %s", exc)

                try:
                    if bool(await HostConfig.get("calendar.enable", True)):
                        await _check_calendar_alerts(app)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning("Erreur cycle calendrier du scheduler : %s", exc)

                next_poll_at = time.monotonic() + SCHEDULER_POLL_INTERVAL + random.uniform(
                    0.0, SCHEDULER_JITTER_MAX_SEC
                )
                iterations += 1
                if max_iterations is not None and iterations >= max_iterations:
                    break

            await _sleep_interruptible(TIMER_POLL_INTERVAL, stop_event)
    except asyncio.CancelledError:
        logger.info("Boucle scheduler arrêtée proprement (CancelledError).")
        raise
