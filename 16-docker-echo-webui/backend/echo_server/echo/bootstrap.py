# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO V6 Declarative Lifespan Bootstrap
author: Wilfried BARNAVON
version: 7.0.0.1
description: Provisioning déclaratif au démarrage FastAPI remplaçant intégralement config-owui.sh.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Lot V7-10 — Transplantation découplée vers echo_server.echo (0 import open_webui).
# 6.68.21.1: Découplage total de sqlalchemy/open_webui.models/internal.db/config via echo_host_store (+ STATIC_DIR/upload_dir DIP et union pending_approval).  # noqa: E501
# 6.68.20.1: Enregistrement DIP de HostRuntime (_register_echo_host_runtime) et passage explicite de app à register_echo_audio_routes(app).
# 6.56.1.1: Synchronisation asynchrone non bloquante des tarifs models.dev et taux FX au démarrage (_sync_pricing_and_fx_background).
# 6.55.9.1: Initialisation fail-safe de audit.db via ensure_audit_db() au démarrage.

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import shutil
import time
import uuid
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from echo_server.echo.identity_bridge import (
    ensure_user_default_avatar,
    get_default_user_avatar_data_uri,
)
from echo_server.echo.runtime import (
    FUNCTION_SUBDIRS,
    TOOLS_SUBDIR,
    ensure_echo_sys_path,
    get_echo_plugin_root,
    load_echo_function_from_disk,
    load_echo_tool_from_disk,
)
from echo_server.auth import get_password_hash
from echo_server.env import STATIC_DIR

ensure_echo_sys_path()
from echo_host_store import (  # type: ignore  # noqa: E402
    HostAccessGrants as AccessGrants,
    HostAuths as Auths,
    HostConfig as Config,
    HostFunctionForm as FunctionForm,
    HostFunctionMeta as FunctionMeta,
    HostFunctions as Functions,
    HostModelMeta as ModelMeta,
    HostModelModel as ModelModel,
    HostModelParams as ModelParams,
    HostModels as Models,
    HostRuntime,
    HostToolForm as ToolForm,
    HostToolMeta as ToolMeta,
    HostTools as Tools,
    HostUsers as Users,
    ensure_chat_message_data_column,
    ensure_file_table_indexes_and_purge_legacy_content,
    is_sqlite_webui_db_available,
    resolve_upload_dir,
)

from echo_tool_specs import get_tool_specs  # type: ignore  # noqa: E402

log = logging.getLogger(__name__)

PUBLIC_READ_GRANT = [{"principal_type": "user", "principal_id": "*", "permission": "read"}]
_OWUI_I18N_PREFIX = "echo.owui."


def _build_plugins_i18n_index() -> dict[str, dict[str, dict[str, str]]]:
    """Construit l'index i18n {plugin_id: {lang: {meta_key: val}}}."""
    ensure_echo_sys_path()
    try:
        from echo_i18n import SUPPORTED_LANGS, get_catalog
    except Exception as exc:
        log.warning(
            "[ECHO-BOOTSTRAP] echo_i18n indisponible (%s), "
            "i18n plugins ignorée.",
            exc,
        )
        return {}

    index: dict[str, dict[str, dict[str, str]]] = {}
    prefix_len = len(_OWUI_I18N_PREFIX)
    for lang in SUPPORTED_LANGS:
        catalog = get_catalog(lang)
        if not isinstance(catalog, dict):
            continue
        for full_key, val in catalog.items():
            if not (
                isinstance(full_key, str)
                and full_key.startswith(_OWUI_I18N_PREFIX)
                and isinstance(val, str)
                and val.strip()
            ):
                continue
            rest = full_key[prefix_len:]
            dot_idx = rest.find(".")
            if dot_idx <= 0 or dot_idx >= len(rest) - 1:
                continue
            plugin_id = rest[:dot_idx]
            meta_key = rest[dot_idx + 1:]
            index.setdefault(plugin_id, {}).setdefault(
                lang, {}
            )[meta_key] = val
    return index


def _list_plugin_ids(directory: Path) -> list[str]:
    if not directory.is_dir():
        return []
    return sorted(
        p.stem
        for p in directory.glob("*.py")
        if p.is_file() and not p.name.startswith("_")
    )


async def _ensure_owner_admin_user() -> str:
    """Garantit l'existence d'un administrateur propriétaire sans compte de service factice."""
    admin_email = (os.getenv("WEBUI_ADMIN_EMAIL") or "admin@echo.local").strip().lower()
    admin_name = (os.getenv("WEBUI_ADMIN_NAME") or "ECHO Architect").strip()
    admin_password = os.getenv("WEBUI_ADMIN_PASSWORD") or os.getenv("ECHO_ADMIN_PASSWORD") or ""

    user = await Users.get_user_by_email(admin_email)
    if user is not None:
        if user.role != "admin":
            await Users.update_user_role_by_id(user.id, "admin")
        await ensure_user_default_avatar(user, gender="X")
        return user.id

    first_admin = await Users.get_super_admin_user()
    if first_admin is not None and not admin_password:
        await ensure_user_default_avatar(first_admin, gender="X")
        return first_admin.id

    pwd = admin_password or uuid.uuid4().hex
    hashed = await asyncio.to_thread(get_password_hash, pwd)
    created = await Auths.insert_new_auth(
        email=admin_email,
        password=hashed,
        name=admin_name,
        profile_image_url=get_default_user_avatar_data_uri(gender="X") or "/user.png",
        role="admin",
    )
    if created is None:
        raise RuntimeError(f"[ECHO-BOOTSTRAP] Impossible de créer l'administrateur initial ({admin_email})")
    log.info("[ECHO-BOOTSTRAP] Compte administrateur initialisé : %s (%s)", admin_email, created.id)
    return created.id


async def _sync_tools(root: Path, owner_id: str) -> list[str]:
    tools_dir = root / TOOLS_SUBDIR
    discovered_ids = _list_plugin_ids(tools_dir)
    if not tools_dir.is_dir():
        log.warning("[ECHO-BOOTSTRAP] Dossier tools introuvable (%s), synchronisation tools ignorée.", tools_dir)
        return []

    existing_tools = await Tools.get_tools()
    existing_map = {t.id: t for t in existing_tools}

    # Purge des outils ghosts absents du disque
    for old_id in set(existing_map.keys()) - set(discovered_ids):
        await Tools.delete_tool_by_id(old_id)
        log.info("[ECHO-BOOTSTRAP] Tool ghost purgé : %s", old_id)

    i18n_index = _build_plugins_i18n_index()
    synced_ids: list[str] = []
    for tool_id in discovered_ids:
        loaded = await load_echo_tool_from_disk(tool_id, sync_db_specs_on_reload=False)
        if loaded is None:
            continue
        instance, frontmatter, _mod, content, _reloaded = loaded
        name = frontmatter.get("title") or tool_id
        description = frontmatter.get("description") or name
        meta = ToolMeta(
            description=description,
            manifest=frontmatter,
            has_user_valves=hasattr(instance, "UserValves"),
            i18n=i18n_index.get(tool_id) or None,
        )
        specs = get_tool_specs(instance)

        if tool_id not in existing_map:
            form = ToolForm(
                id=tool_id,
                name=name,
                content=content,
                meta=meta,
                access_grants=PUBLIC_READ_GRANT,
                commit_message="ECHO V6 declarative bootstrap",
            )
            await Tools.insert_new_tool(owner_id, form, specs, module=instance)
        else:
            await Tools.update_tool_by_id(
                tool_id,
                {
                    "name": name,
                    "content": content,
                    "specs": specs,
                    "meta": meta.model_dump(),
                    "is_active": True,
                },
                user_id=owner_id,
                module=instance,
            )
        await AccessGrants.set_access_grants("tool", tool_id, PUBLIC_READ_GRANT)
        synced_ids.append(tool_id)

    return synced_ids


def _has_visible_valves(instance: Any) -> bool:
    """Retourne True si l'instance déclare au moins une Valve admin non masquée (hidden != True)."""
    valves_cls = getattr(instance, "Valves", None)
    if valves_cls is None:
        return False
    try:
        schema = (
            valves_cls.model_json_schema()
            if hasattr(valves_cls, "model_json_schema")
            else valves_cls.schema()
        )
    except Exception:
        return True
    props = schema.get("properties") or {}
    return any(
        not (isinstance(prop, dict) and prop.get("hidden") is True)
        for prop in props.values()
    )


async def _sync_functions(root: Path, owner_id: str) -> dict[str, list[str]]:
    by_type: dict[str, list[str]] = {k: [] for k in FUNCTION_SUBDIRS}
    any_dir_present = any((root / sub).is_dir() for sub in FUNCTION_SUBDIRS.values())
    if not any_dir_present:
        log.warning("[ECHO-BOOTSTRAP] Aucun dossier owui-{pipes,filters,actions,events} monté sous %s.", root)
        return by_type

    discovered: dict[str, str] = {}
    for expected_type, subdir in FUNCTION_SUBDIRS.items():
        for fid in _list_plugin_ids(root / subdir):
            discovered[fid] = expected_type

    existing_funcs = await Functions.get_functions()
    existing_map = {f.id: f for f in existing_funcs}

    # Purge automatique des fonctions ghosts absentes du disque
    obsolete_ids = set(existing_map.keys()) - set(discovered.keys())
    for old_id in sorted(obsolete_ids):
        discovered.pop(old_id, None)
        await Functions.delete_function_by_id(old_id)
        log.info("[ECHO-BOOTSTRAP] Function ghost purgée : %s", old_id)

    i18n_index = _build_plugins_i18n_index()
    for func_id, _dir_type in sorted(discovered.items()):
        loaded = await load_echo_function_from_disk(func_id)
        if loaded is None:
            continue
        instance, ftype, frontmatter, _mod, content, _reloaded = loaded
        name = frontmatter.get("title") or func_id
        description = frontmatter.get("description") or name
        meta_kwargs: dict[str, Any] = {
            "description": description,
            "manifest": frontmatter,
            "has_valves": _has_visible_valves(instance),
        }
        if func_i18n := i18n_index.get(func_id):
            meta_kwargs["i18n"] = func_i18n
        meta = FunctionMeta(**meta_kwargs)
        # Invariant ECHO : pipes, filters et actions sont globaux ; events ont is_global=False
        is_global = ftype != "event"

        if func_id not in existing_map:
            form = FunctionForm(
                id=func_id,
                name=name,
                content=content,
                meta=meta,
                commit_message="ECHO V6 declarative bootstrap",
            )
            await Functions.insert_new_function(owner_id, ftype, form, module=instance)
        await Functions.update_function_by_id(
            func_id,
            {
                "name": name,
                "type": ftype,
                "content": content,
                "meta": meta.model_dump(),
                "is_active": True,
                "is_global": is_global,
            },
            user_id=owner_id,
            module=instance,
        )
        by_type.setdefault(ftype, []).append(func_id)

    return by_type


async def _sync_master_model(
    root: Path,
    owner_id: str,
    tool_ids: list[str],
    by_type: dict[str, list[str]],
) -> str | None:
    config_dir = root / "config"
    model_cfg_path = config_dir / "model-config.json"
    if not model_cfg_path.is_file():
        log.warning("[ECHO-BOOTSTRAP] Fichier %s introuvable, sync modèle ignorée.", model_cfg_path)
        return None

    raw_cfg = json.loads(model_cfg_path.read_text(encoding="utf-8"))
    entry = raw_cfg[0] if isinstance(raw_cfg, list) and raw_cfg else raw_cfg
    if not isinstance(entry, dict) or not entry.get("id"):
        return None

    model_id = str(entry["id"])
    params_dict = dict(entry.get("params") or {})

    # Injection du Kernel Statique (system-prompt.xml + system-commands.xml)
    ensure_echo_sys_path()
    from echo_core import load_assembled_system_prompt  # type: ignore

    raw_fallback = None
    for sp_path in (
        config_dir / "system-prompt.xml",
        Path("/app/backend/data/system-prompt.xml"),
    ):
        if sp_path.is_file():
            raw_fallback = sp_path.read_text(encoding="utf-8")
            break
    assembled_sys = load_assembled_system_prompt(
        fallback_raw=raw_fallback,
        config_dir=str(config_dir) if config_dir.is_dir() else None,
    )
    if assembled_sys:
        params_dict["system"] = assembled_sys

    meta_dict = dict(entry.get("meta") or {})
    meta_dict.pop("_comment_resources", None)
    filter_ids = sorted(by_type.get("filter", []))
    action_ids = sorted(by_type.get("action", []))
    meta_dict["toolIds"] = sorted(tool_ids)
    meta_dict["filterIds"] = filter_ids
    meta_dict["defaultFilterIds"] = list(filter_ids)
    meta_dict["actionIds"] = action_ids

    # Encodage Data-URI de l'avatar local si disponible
    img_filename = entry.get("local_image_filename") or "logo-echo.png"
    img_candidates = [
        root / "echo-images" / img_filename,
        root / "_assets" / "images" / img_filename,
        Path(STATIC_DIR) / "favicon.png",
    ]
    for img_path in img_candidates:
        if img_path.is_file():
            b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
            meta_dict["profile_image_url"] = f"data:image/png;base64,{b64}"
            break

    now = int(time.time())
    model_obj = ModelModel(
        id=model_id,
        user_id=owner_id,
        base_model_id=entry.get("base_model_id"),
        name=entry.get("name", "Écho"),
        params=ModelParams.model_validate(params_dict),
        meta=ModelMeta.model_validate(meta_dict),
        access_grants=[],
        is_active=True,
        updated_at=now,
        created_at=now,
    )
    await Models.sync_models(owner_id, [model_obj])
    await AccessGrants.set_access_grants(
        "model",
        model_id,
        entry.get("access_grants") or PUBLIC_READ_GRANT,
    )
    return model_id


async def _sync_global_configs(root: Path, app: FastAPI) -> int:
    config_dir = root / "config"
    updates: dict[str, Any] = {}

    settings_path = config_dir / "webui-settings.json"
    if settings_path.is_file():
        raw_settings = json.loads(settings_path.read_text(encoding="utf-8"))
        if isinstance(raw_settings, dict):
            for k, v in raw_settings.items():
                if k != "version":
                    updates[k] = v

    banners_path = config_dir / "webui-banners.json"
    if banners_path.is_file():
        raw_banners = json.loads(banners_path.read_text(encoding="utf-8"))
        banners_list = raw_banners.get("banners", []) if isinstance(raw_banners, dict) else raw_banners
        if isinstance(banners_list, list):
            now_ts = int(time.time())
            normalized = [
                {**b, "timestamp": b.get("timestamp") or now_ts}
                for b in banners_list
                if isinstance(b, dict)
            ]
            updates["ui.banners"] = normalized

    if updates:
        await Config.upsert(updates)
        from echo_server.app import initialize_runtime_config

        await initialize_runtime_config(app)
    return len(updates)


def _prepare_tmp_uploads_dir() -> None:
    """Crée et purge les résidus orphelins de TMPDIR s'il cible explicitement .tmp_uploads."""
    tmp_dir = os.environ.get("TMPDIR", "").strip()
    if not tmp_dir or os.path.basename(os.path.normpath(tmp_dir)) != ".tmp_uploads":
        return

    try:
        os.makedirs(tmp_dir, exist_ok=True)
        for entry in os.scandir(tmp_dir):
            try:
                if entry.is_dir(follow_symlinks=False):
                    shutil.rmtree(entry.path)
                else:
                    os.unlink(entry.path)
            except OSError as exc:
                log.warning(
                    "[ECHO-BOOTSTRAP] Purge résidu upload impossible (%s): %s",
                    entry.path,
                    exc,
                )
    except OSError as exc:
        log.warning(
            "[ECHO-BOOTSTRAP] Préparation TMPDIR impossible (%s): %s",
            tmp_dir,
            exc,
        )


_FILE_HYGIENE_CONFIG_KEY = "echo.file_content_hygiene_v1"
_FILE_TABLE_INDEX_DDL = (
    "CREATE INDEX IF NOT EXISTS ix_file_created_at_id ON file (created_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_file_user_id_created_at_id ON file (user_id, created_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_file_updated_at_id ON file (updated_at DESC, id DESC)",
    "CREATE INDEX IF NOT EXISTS ix_file_user_id_updated_at_id ON file (user_id, updated_at DESC, id DESC)",
)


async def _ensure_chat_message_schema() -> bool:
    """Garantit la présence de la colonne JSON `data` sur chat_message pour SQLite (#34689)."""
    if not is_sqlite_webui_db_available():
        return False
    try:
        added = await asyncio.to_thread(ensure_chat_message_data_column)
        if added:
            log.info("[ECHO-BOOTSTRAP] Colonne chat_message.data ajoutée (SQLite).")
        return bool(added)
    except Exception as exc:
        log.warning("[ECHO-BOOTSTRAP] Vérification schéma chat_message ignorée: %s", exc)
    return False


async def _ensure_file_table_indexes_and_hygiene(run_hygiene: bool = True) -> dict[str, Any]:
    """Crée les index composites sur la table file et purge data.content en mode bypass RAG."""
    stats: dict[str, Any] = {"indexes_ok": False, "hygiene_applied": False, "rows_cleaned": 0}
    if not is_sqlite_webui_db_available():
        return stats

    should_purge = False
    if run_hygiene:
        try:
            already_done = bool(await Config.get(_FILE_HYGIENE_CONFIG_KEY))
            bypass_rag = bool(await Config.get("rag.bypass_embedding_and_retrieval"))
            should_purge = (not already_done) and bypass_rag
        except Exception as exc:
            log.warning("[ECHO-BOOTSTRAP] Lecture config hygiène file ignorée: %s", exc)

    try:
        cleaned = await asyncio.to_thread(
            ensure_file_table_indexes_and_purge_legacy_content,
            _FILE_TABLE_INDEX_DDL,
            should_purge,
        )
        stats["indexes_ok"] = True
        stats["rows_cleaned"] = int(cleaned or 0)
    except Exception as exc:
        log.warning("[ECHO-BOOTSTRAP] Maintenance index/hygiène table file ignorée: %s", exc)
        return stats

    if should_purge:
        try:
            await Config.upsert({_FILE_HYGIENE_CONFIG_KEY: True})
            stats["hygiene_applied"] = True
            log.info(
                "[ECHO-BOOTSTRAP] Hygiène file.data.content terminée (%d lignes nettoyées).",
                stats["rows_cleaned"],
            )
        except Exception as exc:
            log.warning("[ECHO-BOOTSTRAP] Persistance flag hygiène file ignorée: %s", exc)

    return stats


async def _run_echo_migrations() -> dict[str, Any]:
    """Exécute les migrations ponctuelles 14-owui-libs/migrations/ non encore enregistrées dans webui.db."""
    if not is_sqlite_webui_db_available():
        return {"skipped_env": True}
    try:
        from echo_migrations import APPLIED_MIGRATIONS_CONFIG_KEY, run_pending_migrations  # type: ignore

        existing = await Config.get(APPLIED_MIGRATIONS_CONFIG_KEY, default=[])
        applied_list = [str(x) for x in existing] if isinstance(existing, list) else []
        report = await asyncio.to_thread(run_pending_migrations, applied_list)
        newly = report.get("newly_applied") or []
        if newly:
            merged = applied_list + [m for m in newly if m not in applied_list]
            await Config.upsert({APPLIED_MIGRATIONS_CONFIG_KEY: merged})
            log.info("[ECHO-BOOTSTRAP] Migrations appliquées : %s", newly)
        if report.get("error"):
            log.error("[ECHO-BOOTSTRAP] Échec migration (pré-vol ou exécution) : %s", report["error"])
        return report
    except Exception as exc:
        log.error("[ECHO-BOOTSTRAP] Erreur chargeur migrations : %s", exc)
        return {"error": str(exc)}


def _resolve_echo_images_dir(root: Path) -> Path | None:
    """Résout le répertoire source des visuels ECHO (_assets/images ou echo-images)."""
    candidates = [
        root / "echo-images",
        root / "_assets" / "images",
    ]
    parents = Path(__file__).resolve().parents
    if len(parents) > 4:
        candidates.append(parents[4] / "_assets" / "images")

    for candidate in candidates:
        if candidate.is_dir() and (
            (candidate / "logo-echo.png").is_file()
            or (candidate / "logo-echo-medium.png").is_file()
        ):
            return candidate
    return None


def _sync_branding_assets(
    root: Path,
    app: FastAPI | None = None,
    static_dir: Path | None = None,
) -> dict[str, Any]:
    """Synchronise les visuels de branding ECHO et dérivés PWA dans STATIC_DIR."""
    images_dir = _resolve_echo_images_dir(root)
    if images_dir is None:
        log.warning(
            "[ECHO-BOOTSTRAP] Répertoire images ECHO introuvable (root=%s), branding ignoré.",
            root,
        )
        return {
            "synced": False,
            "reason": "images_dir_not_found",
            "files": [],
            "version": "",
        }

    target_dir = Path(static_dir) if static_dir is not None else STATIC_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    from echo_server.echo.identity_bridge import GENDER_AVATAR_FILES

    generated: list[str] = []
    for src_name, dst_name in (
        ("logo-echo.png", "favicon.png"),
        ("logo-echo-medium.png", "echo-icon-512.png"),
        (GENDER_AVATAR_FILES["X"], "user.png"),
        *((fname, fname) for fname in GENDER_AVATAR_FILES.values()),
    ):
        src_path = images_dir / src_name
        if src_path.is_file():
            shutil.copyfile(src_path, target_dir / dst_name)
            generated.append(dst_name)

    try:
        from PIL import Image  # type: ignore

        resampling = getattr(Image, "Resampling", Image).LANCZOS
        for src_name, dst_name, mode, size in (
            ("logo-echo-medium.png", "echo-icon-192.png", "RGBA", (192, 192)),
            ("logo-echo-medium.png", "apple-touch-icon.png", "RGBA", (180, 180)),
            ("logo-echo-full.png", "splash.png", "RGB", (1024, 1024)),
        ):
            src_path = images_dir / src_name
            if src_path.is_file():
                with Image.open(src_path) as img:
                    resized = img.convert(mode).resize(size, resampling)
                    resized.save(target_dir / dst_name, format="PNG", optimize=True)
                generated.append(dst_name)

        favicon_src = images_dir / "logo-echo.png"
        if favicon_src.is_file():
            with Image.open(favicon_src) as img:
                img.convert("RGBA").save(
                    target_dir / "favicon.ico",
                    format="ICO",
                    sizes=[(16, 16), (32, 32), (48, 48)],
                )
            generated.append("favicon.ico")
    except Exception as exc:
        log.warning("[ECHO-BOOTSTRAP] Génération des dérivés Pillow ignorée: %s", exc)

    hasher = hashlib.sha256()
    for src_name in (
        "logo-echo.png",
        "logo-echo-medium.png",
        "logo-echo-full.png",
        *GENDER_AVATAR_FILES.values(),
    ):
        src_path = images_dir / src_name
        if src_path.is_file():
            hasher.update(src_path.read_bytes())
    branding_version = hasher.hexdigest()[:8]

    if app is not None:
        app.state.echo_branding_version = branding_version

    return {
        "synced": True,
        "source": str(images_dir),
        "target": str(target_dir),
        "files": sorted(generated),
        "version": branding_version,
    }


async def _sync_vendor_assets_background() -> None:
    """Synchronise en arrière-plan les assets CDN locaux sans bloquer le démarrage."""
    try:
        ensure_echo_sys_path()
        import echo_assets  # type: ignore

        mode = echo_assets.get_assets_mode()
        if mode in ("local_only", "cdn_only"):
            log.info("[ECHO-BOOTSTRAP] Sync vendor assets ignorée (ECHO_ASSETS_MODE=%s).", mode)
            return

        stats = await asyncio.to_thread(echo_assets.sync_vendor_assets, None, True)
        log.info("[ECHO-BOOTSTRAP] Sync vendor assets terminée : %s", stats)
    except Exception as exc:
        log.warning("[ECHO-BOOTSTRAP] Sync vendor assets ignorée : %s", exc)


async def _sync_pricing_and_fx_background() -> None:
    """Synchronise en arrière-plan les tarifs models.dev et taux FX sans bloquer le démarrage."""
    try:
        ensure_echo_sys_path()
        from echo_pricing import sync_pricing_and_fx  # type: ignore

        stats = await sync_pricing_and_fx(force=False)
        log.info("[ECHO-BOOTSTRAP] Sync pricing/FX terminée : %s", stats)
    except Exception as exc:
        log.warning("[ECHO-BOOTSTRAP] Sync pricing/FX ignorée : %s", exc)


def _register_echo_host_runtime(app: FastAPI) -> None:
    """Enregistre les callbacks runtime hôtes dans echo_host_store.HostRuntime (DIP)."""
    from echo_scheduler import resolve_model_defaults  # type: ignore
    from echo_turn_engine import get_turn_registry  # type: ignore
    from echo_window_manager import get_window_manager  # type: ignore

    from echo_server.auth import create_token, decode_token, is_valid_token
    from echo_server.models_registry import get_all_models

    turn_registry = get_turn_registry()

    async def _decode_and_validate(token: str, redis: Any = None) -> str | None:
        decoded = decode_token(token)
        if not decoded or not await is_valid_token(token, decoded=decoded):
            return None
        uid = decoded.get("id")
        return str(uid) if uid else None

    async def _emit_socket_event(event: str, data: Any, room: str | None = None, **kwargs: Any) -> None:
        wm = get_window_manager()
        payload = data if (event == "events" and isinstance(data, dict)) else {"type": event, "data": data}
        owner_uid = str(
            kwargs.get("owner_uid")
            or (data.get("user_id") if isinstance(data, dict) else "")
            or ""
        )
        if room:
            chat_id = room.removeprefix("chat:")
            await wm.broadcast_to_chat(owner_uid, chat_id, payload)
        else:
            await wm.broadcast(owner_uid, payload)

    async def _has_active_tasks(redis_or_chat_id: Any, chat_id: str | None = None) -> bool:
        return await turn_registry.has_active_tasks(redis_or_chat_id, chat_id)

    async def _get_response_streams_by_chat_id(redis_or_chat_id: Any, chat_id: str | None = None) -> list[dict[str, Any]]:
        return await turn_registry.get_live_streams_by_chat_id(redis_or_chat_id, chat_id)

    async def _get_pending_interaction_chat_ids(chat_ids: list[str]) -> set[str]:
        try:
            return set(get_window_manager().get_pending_interaction_chat_ids(chat_ids) or ())
        except Exception:
            return set()

    HostRuntime.register(
        app=app,
        static_dir=STATIC_DIR,
        upload_dir=resolve_upload_dir(),
        decode_and_validate_token=_decode_and_validate,
        create_token=create_token,
        emit_socket_event=_emit_socket_event,
        has_active_tasks=_has_active_tasks,
        get_response_streams_by_chat_id=_get_response_streams_by_chat_id,
        get_pending_socket_interaction_chat_ids=_get_pending_interaction_chat_ids,
        get_all_models=get_all_models,
        resolve_model_defaults=resolve_model_defaults,
    )


async def bootstrap_echo_runtime(app: FastAPI) -> dict[str, Any]:
    """Point d'entrée unique exécuté dans le lifespan de FastAPI."""
    ensure_echo_sys_path()
    _register_echo_host_runtime(app)
    _prepare_tmp_uploads_dir()
    try:
        from echo_audit import ensure_audit_db  # type: ignore

        await asyncio.to_thread(ensure_audit_db)
    except Exception as exc:
        log.warning(
            "[ECHO-BOOTSTRAP] Initialisation audit.db ignorée: %s",
            exc,
        )
    try:
        from echo_audio import register_echo_audio_routes  # type: ignore

        register_echo_audio_routes(app)
    except Exception as exc:
        log.warning(
            "[ECHO-BOOTSTRAP] Montage routes audio /echo/v1 ignoré: %s",
            exc,
        )
    root = get_echo_plugin_root()
    branding_stats = _sync_branding_assets(root, app=app)
    if not root.is_dir():
        await _ensure_chat_message_schema()
        await _ensure_file_table_indexes_and_hygiene(run_hygiene=False)
        log.info("[ECHO-BOOTSTRAP] Racine %s absente (mode test/hors conteneur), bootstrap ignoré.", root)
        return {"skipped": True, "root": str(root), "branding": branding_stats}

    owner_id = await _ensure_owner_admin_user()
    tool_ids = await _sync_tools(root, owner_id)
    by_type = await _sync_functions(root, owner_id)
    model_id = await _sync_master_model(root, owner_id, tool_ids, by_type)
    cfg_count = await _sync_global_configs(root, app)
    file_db_stats = await _ensure_file_table_indexes_and_hygiene(run_hygiene=True)
    await _ensure_chat_message_schema()
    migrations_stats = await _run_echo_migrations()

    app.state.vendor_assets_sync_task = asyncio.create_task(_sync_vendor_assets_background())
    app.state.pricing_sync_task = asyncio.create_task(_sync_pricing_and_fx_background())
    summary = {
        "skipped": False,
        "owner_id": owner_id,
        "tools_count": len(tool_ids),
        "functions_by_type": {k: len(v) for k, v in by_type.items()},
        "model_id": model_id,
        "config_keys_synced": cfg_count,
        "file_db": file_db_stats,
        "migrations": migrations_stats,
        "branding": branding_stats,
        "vendor_assets_sync_scheduled": True,
        "pricing_sync_scheduled": True,
    }
    app.state.echo_bootstrap_summary = summary
    log.info("[ECHO-BOOTSTRAP] Provisioning déclaratif terminé : %s", summary)
    return summary
