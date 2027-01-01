# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Download Broker
author: Wilfried BARNAVON
version: 7.0.0.1
description: Composant du système ECHO : Download Broker.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 7.0.0.1: Ajout du heartbeat fichier /tmp/download_broker.heartbeat dans main() pour le healthcheck Docker.
# 6.45.1.1: Enregistrement du nom d'origine sans préfixe {fid}_ dans echo_resources.name pour les flux n8n, Browser et MCP.  # noqa: E501
# 5.231.37.1: Prise en charge de la Drop-Zone /mcp/ et validation hexadécimale stricte du préfixe fid.
# 5.226.18.0: Alignement sur le versioning global ECHO.
import asyncio
import os
import shutil
import sys
import time
import uuid
from pathlib import Path

# Dépendances ECHO (injectées via bind-mount readonly par stack-echo.yml)
sys.path.append("/app/backend/echo_libs")
from echo_state_manager import EchoStateManager  # noqa: E402
from echo_constants import FILE_INGESTION_STATUS, ECHO_USERS_ROOT, get_gemini_mime  # noqa: E402

_HEX_CHARS = frozenset("0123456789abcdef")
_HEARTBEAT_PATH = Path("/tmp/download_broker.heartbeat")
_POLL_INTERVAL_SECONDS = 3


def _clear_heartbeat() -> None:
    """Supprime un éventuel heartbeat résiduel au démarrage du processus."""
    try:
        _HEARTBEAT_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def _touch_heartbeat() -> None:
    """Met à jour le fichier heartbeat attestant la vivacité de la boucle."""
    _HEARTBEAT_PATH.write_text(f"{os.getpid()}\n", encoding="utf-8")


def _extract_hex_fid_and_rest(filename: str):
    """Extrait `(fid, rest)` si le nom commence par un préfixe hexadécimal de 8 caractères."""
    if "_" in filename:
        prefix, rest = filename.split("_", 1)
        low_prefix = prefix.lower()
        if len(low_prefix) == 8 and all(c in _HEX_CHARS for c in low_prefix) and rest:
            return low_prefix, rest
    return None, filename


async def process_downloads():
    dl_root = Path("/app/downloads")
    if not dl_root.exists():
        dl_root.mkdir(parents=True, exist_ok=True)

    try:
        os.chmod(str(dl_root), 0o777)
    except Exception:
        pass

    for uid_dir in dl_root.iterdir():
        if not uid_dir.is_dir() or uid_dir.name.startswith((".", "_")):
            continue
        try:
            os.chmod(str(uid_dir), 0o777)
        except Exception:
            pass

        uid = uid_dir.name

        for cid_dir in uid_dir.iterdir():
            if not cid_dir.is_dir() or cid_dir.name.startswith((".", "_")):
                continue
            try:
                os.chmod(str(cid_dir), 0o777)
            except Exception:
                pass

            cid = cid_dir.name

            # Garbage Collection : Vérification Vault
            vault_cid_dir = Path(ECHO_USERS_ROOT) / uid / "chats" / cid
            if not vault_cid_dir.exists():
                shutil.rmtree(cid_dir)  # Purge de la branche morte
                continue

            global_files_dir = Path(ECHO_USERS_ROOT) / uid / "files"
            global_files_dir.mkdir(parents=True, exist_ok=True)

            chat_files_dir = vault_cid_dir / "files"
            chat_files_dir.mkdir(parents=True, exist_ok=True)

            # 1. GESTION DES FLUX N8N
            n8n_dir = cid_dir / "n8n"
            if n8n_dir.exists() and n8n_dir.is_dir():
                for wf_dir in n8n_dir.iterdir():
                    if not wf_dir.is_dir():
                        continue
                    wf_id = wf_dir.name
                    for file_path in wf_dir.iterdir():
                        if not file_path.is_file():
                            continue

                        # Sécurité MTime (Fichier complètement fermé par N8N, délai de 3.0s)
                        if time.time() - file_path.stat().st_mtime < 3.0:
                            continue

                        fid = uuid.uuid4().hex[:8]
                        safe_name = f"{fid}_{wf_id}_{file_path.name}"
                        dest_path = global_files_dir / safe_name

                        # Politique de non-écrasement
                        while dest_path.exists():
                            fid = uuid.uuid4().hex[:8]
                            safe_name = f"{fid}_{wf_id}_{file_path.name}"
                            dest_path = global_files_dir / safe_name

                        try:
                            shutil.move(str(file_path), str(dest_path))
                            chat_symlink = chat_files_dir / safe_name
                            if not chat_symlink.exists():
                                os.symlink(str(dest_path), str(chat_symlink))
                        except Exception as e:
                            print(f"Erreur déplacement fichier N8N {file_path.name}: {e}")
                            continue

                        mime, _ = get_gemini_mime(str(dest_path))
                        state = EchoStateManager(user_id=uid, chat_id=cid)
                        state.save_resource(
                            id=fid,
                            name=file_path.name,
                            resource_type="binary",
                            status=FILE_INGESTION_STATUS.get("PENDING_INGESTION", "pending_ingestion"),
                            mime=mime,
                            storage_path=str(dest_path),
                        )
                        print(f"Fichier N8N {safe_name} ingéré.")

            # 2. GESTION DES FLUX BROWSER
            browser_dir = cid_dir / "browser"
            if browser_dir.exists() and browser_dir.is_dir():
                for file_path in browser_dir.iterdir():
                    if not file_path.is_file() or file_path.name.endswith(".part"):
                        continue

                    # Sécurité MTime (Fichier complètement fermé par Playwright, délai de 3.0s)
                    if time.time() - file_path.stat().st_mtime < 3.0:
                        continue

                    filename = file_path.name
                    if "_" not in filename:
                        continue
                    fid, orig_name = filename.split("_", 1)

                    # Déplacement atomique vers le Vault Global
                    dest_path = global_files_dir / filename
                    try:
                        shutil.move(str(file_path), str(dest_path))
                        # Création du leurre symbolique dans le chat
                        chat_symlink = chat_files_dir / filename
                        if not chat_symlink.exists():
                            os.symlink(str(dest_path), str(chat_symlink))
                    except Exception as e:
                        print(f"Erreur déplacement fichier {filename}: {e}")
                        continue  # Réessai au prochain cycle

                    # Sérialisation SQLite
                    mime, _ = get_gemini_mime(str(dest_path))
                    state = EchoStateManager(user_id=uid, chat_id=cid)
                    state.save_resource(
                        id=fid,
                        name=orig_name,
                        resource_type="binary",
                        status=FILE_INGESTION_STATUS.get("PENDING_INGESTION", "pending_ingestion"),
                        mime=mime,
                        storage_path=str(dest_path),
                    )
                    print(f"Fichier {filename} ingéré et enregistré pour {uid}/{cid}.")

            # 3. GESTION DES FLUX MCP (Microsoft 365, Google Workspace, etc.)
            mcp_dir = cid_dir / "mcp"
            if mcp_dir.exists() and mcp_dir.is_dir():
                for file_path in mcp_dir.iterdir():
                    if not file_path.is_file() or file_path.name.endswith(".part"):
                        continue

                    # Sécurité MTime (Fichier complètement fermé, délai de 3.0s)
                    if time.time() - file_path.stat().st_mtime < 3.0:
                        continue

                    raw_name = file_path.name
                    fid, base_rest = _extract_hex_fid_and_rest(raw_name)
                    if fid is not None:
                        safe_name = f"{fid}_{base_rest}"
                    else:
                        fid = uuid.uuid4().hex[:8]
                        safe_name = f"{fid}_{base_rest}"

                    dest_path = global_files_dir / safe_name
                    while dest_path.exists():
                        fid = uuid.uuid4().hex[:8]
                        safe_name = f"{fid}_{base_rest}"
                        dest_path = global_files_dir / safe_name

                    try:
                        shutil.move(str(file_path), str(dest_path))
                        chat_symlink = chat_files_dir / safe_name
                        if not chat_symlink.exists():
                            os.symlink(str(dest_path), str(chat_symlink))
                    except Exception as e:
                        print(f"Erreur déplacement fichier MCP {raw_name}: {e}")
                        continue

                    mime, _ = get_gemini_mime(str(dest_path))
                    state = EchoStateManager(user_id=uid, chat_id=cid)
                    state.save_resource(
                        id=fid,
                        name=base_rest,
                        resource_type="binary",
                        status=FILE_INGESTION_STATUS.get("PENDING_INGESTION", "pending_ingestion"),
                        mime=mime,
                        storage_path=str(dest_path),
                    )
                    print(f"Fichier MCP {safe_name} ingéré et enregistré pour {uid}/{cid}.")


async def main():
    print("ECHO Download Broker démarré...")
    _clear_heartbeat()
    while True:
        await process_downloads()
        _touch_heartbeat()
        await asyncio.sleep(_POLL_INTERVAL_SECONDS)  # Polling réactif mais doux


if __name__ == "__main__":
    asyncio.run(main())
