# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Explorateur de l'Espace Personnel
author: Wilfried BARNAVON
version: 6.61.1.1
description: Composant système interne : ECHO Explorateur de l'Espace Personnel.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.61.1.1: Support explicite du MIME natif audio/m4a dans _get_ffmpeg_muxer_and_mime.
# 6.61.0.1: Priorisation de l'extension réelle dans _get_ffmpeg_muxer_and_mime (fix .m4a/.aac/.flac/.ogg/.opus/.webm), capture stderr FFmpeg, logs warning et remontée multimodal_analysis_error.
# 6.51.3.1: Consolidation multi-moteurs EchoEngineRouter, schema SQLite v4 et hygiene KISS/SSOT.
# 6.49.4.1: Consolidation multimédia dans consult_multimedia_file, pack 'files' à la demande et allègement docstrings.
# 6.40.0.1: Retrait des pensées transmises (include_thoughts=False), détection stricte réponse vide/bloquée, prompts MIME dédiés et marqueurs PDF.

import io
import os
import re
import sys
import json
import math
import struct
import shutil
import base64
import hashlib
import asyncio
import logging
import contextlib
import contextvars
from typing import AsyncGenerator, Dict, List, Any, Literal, Optional, Tuple, Union
from pydantic import BaseModel, Field
from fastapi.responses import HTMLResponse

# Importations ECHO Standard
sys.path.append("/app/backend/echo_libs")
from echo_events import EchoEvents  # noqa: E402
import echo_i18n  # noqa: E402
from echo_core import wrap_tool_output, echo_tool  # noqa: E402
from echo_paths import (  # noqa: E402
    extract_clean_filename,
    resolve_extended_file_path,
    save_embed_binary_asset,
)
from engines import describe_empty_llm_response, dispatch_tool_cascade, register_memory_stream, release_memory_stream  # noqa: E402
from echo_http import load_image_as_base64  # noqa: E402
from echo_ui import EchoUI  # noqa: E402
from echo_constants import (  # noqa: E402
    ECHO_MAX_CONCURRENT_MULTIMODAL_SEGMENTS,
    ECHO_MAX_CONTEXT_SIZE,
    ECHO_MULTIMODAL_MAX_BYTES,
    ECHO_THINKING_TOOL_SPECIALIST,
    ECHO_UPLOADS_TRANSIT_DIR,
    ECHO_VIDEO_DEFAULT_FPS,
    ECHO_VIDEO_MAX_FPS,
    ECHO_VIDEO_MIN_FPS,
    ECHO_VIDEO_SKIP_NOREF_MAX_FPS,
    get_generation_config,
    get_gemini_mime,
    is_text_mime,
)
from echo_prompts import (  # noqa: E402
    SYS_EXPLORE_SENSORY,
    SYS_EXPLORE_SENSORY_AUDIO,
    SYS_EXPLORE_SENSORY_DOCUMENT,
    SYS_EXPLORE_SENSORY_IMAGE,
    SYS_EXPLORER_PROBE,
    USR_EXPLORE_SENSORY,
)
from echo_subagent_hub import extract_response_parts_and_text  # noqa: E402


ECHO_TOOL_PACK = "files"

logger = logging.getLogger("ECHO-FILE-EXPLORER")
# Contexte isolé par tâche asyncio transportant le détail d'échec FFmpeg sans modifier la signature 4-tuple existante.
_LAST_MEDIA_EXTRACT_ERROR: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar(
    "_echo_last_media_extract_error",
    default=None,
)


class Tools:
    class Valves(BaseModel):
        PROBE_TIMEOUT: int = Field(default=120, description="Délai d'attente maximum (secondes) pour le sondage sémantique.")
        MAX_READ_SIZE_KB: int = Field(default=16, description="Taille maximale (en Ko) pour la lecture brute (RAW).")
        MAX_MULTIMODAL_SIZE_KB: int = Field(
            default=ECHO_MULTIMODAL_MAX_BYTES // 1024,
            description="Taille maximale (en Ko) pour l'injection multimédia (défaut: 30 MiB).",
        )
        MAX_CONCURRENT_TRANSCODES: int = Field(default=1, description="Nombre maximal de transcodages FFmpeg simultanés (anti-saturation CPU/RAM multi-chat).")
        MAX_CONCURRENT_SEGMENTS: int = Field(
            default=ECHO_MAX_CONCURRENT_MULTIMODAL_SEGMENTS,
            description="Nombre maximal global de segments multimodaux (<= 30 Mo) analysés en parallèle vers Gemini.",
        )

    def __init__(self):
        self.valves = self.Valves()
        self.uploads_dir = ECHO_UPLOADS_TRANSIT_DIR

    def _resolve_extended_file_path(
        self,
        uid: str,
        cid: Optional[str],
        target: str,
        workspace: Optional[str] = None,
    ) -> Optional[str]:
        """Résout le chemin d'un fichier local (ID Registre, ID Upload, Nom de fichier ou Workspace 'main'/'plans'/'generated'/'sandbox')."""
        return resolve_extended_file_path(
            user_id=uid,
            chat_id=cid,
            target=target,
            workspace=workspace,
            uploads_dir=self.uploads_dir,
        )

    @echo_tool(on_demand=False)
    async def read_raw_file_content(
        self,
        file_id: str,
        start_line: int = 1,
        end_line: int = 100,
        output_mode: Literal["text", "base64", "hex"] = "text",
        byte_offset: int = 0,
        __user__: dict = {},
        __metadata__: dict = {},
        __event_emitter__: Any = None,
        __event_call__: Any = None,
    ) -> Any:
        """Lit un fichier de l'Espace Personnel (Uploads, Codex `main`, `plans`, `generated` ou `sandbox`) par lignes ou offset binaire."""
        events = EchoEvents(__event_emitter__, __event_call__)
        uid = __user__.get("id", "anonymous")
        cid = __metadata__.get("chat_id") if __metadata__ else None
        fpath = self._resolve_extended_file_path(uid, cid, file_id)
        if not fpath:
            return wrap_tool_output(
                text="❌ Fichier introuvable.",
                status={"status": "error", "error_code": "file_not_found"},
            )

        size = os.path.getsize(fpath)
        if byte_offset > size:
            return wrap_tool_output(
                text="❌ Offset invalide.",
                status={"status": "error", "error_code": "invalid_offset"},
            )

        MAX_CHARS = self.valves.MAX_READ_SIZE_KB * 1024
        safe_name = extract_clean_filename(fpath)
        lang = echo_i18n.resolve_backend_lang(
            user_id=None if uid in ("system", "anonymous") else uid,
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        await events.status(
            echo_i18n.t("echo.tool.explorer.reading_file", lang, filename=safe_name)
        )

        try:
            new_offset = byte_offset
            mime, _ = get_gemini_mime(fpath)
            ext = os.path.splitext(fpath)[1].lower()
            is_text = is_text_mime(mime, ext)

            warning_msg = ""
            if output_mode == "text" and not is_text:
                warning_msg = (
                    f"\n\n[ATTENTION SYSTÈME ECHO]\n"
                    f"Ce fichier est un binaire ({mime}). Si le texte extrait ci-dessus est illisible, incomplet ou ne correspond pas aux attentes, "
                    f"le Modèle a la STRICTE INTERDICTION de boucler en rappelant l'outil avec d'autres lignes/offsets.\n"
                    f"=> Le Modèle DOIT utiliser output_mode='base64' pour une injection multimodale native (PDF/Images/Media), "
                    f"ou déléguer l'analyse via `consult_multimedia_file` (`query` pour extraction ciblée, ou sans `query` pour distillation descriptive complète)."
                )

            if output_mode == "text":
                lines = []
                with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                    f.seek(byte_offset)

                    if byte_offset == 0:
                        if start_line > 1:
                            for _ in range(start_line - 1):
                                if not f.readline(MAX_CHARS):
                                    break

                        total_read = 0
                        for i in range(start_line, end_line + 1):
                            line = f.readline(MAX_CHARS)
                            if not line:
                                break

                            # Détection de la troncature d'une ligne trop longue
                            if len(line) == MAX_CHARS and not line.endswith("\n"):
                                f.readline()  # purge le reste de la ligne dans le flux
                                line += " [...tronqué]"

                            total_read += len(line)
                            clean_line = line.replace("\x00", "").rstrip("\r\n")
                            lines.append(f"{i} | {clean_line}")
                            if total_read >= MAX_CHARS:
                                lines.append(f"... [Tronqué : limite de {self.valves.MAX_READ_SIZE_KB} Ko atteinte]")
                                break
                        new_offset = f.tell()
                        res_text = (
                            f"--- CONTENU TEXTE (Lignes {start_line} à {end_line}, Offset 0 à {new_offset}) ---\n\n"
                            + "\n".join(lines)
                            + warning_msg
                        )
                    else:
                        # Lecture brute par offset (évite l'hallucination des lignes virtuelles)
                        raw_chunk = f.read(MAX_CHARS).replace("\x00", "")
                        lines.append(raw_chunk)
                        new_offset = f.tell()
                        res_text = f"--- CONTENU TEXTE (Offset {byte_offset} à {new_offset}) ---\n\n" + raw_chunk + warning_msg
            elif output_mode == "base64":
                with open(fpath, "rb") as f:
                    f.seek(byte_offset)
                    content = base64.b64encode(f.read(12288)).decode("utf-8")
                    new_offset = f.tell()
                res_text = f"--- CONTENU BASE64 ---\n\n{content}"
            else:
                with open(fpath, "rb") as f:
                    f.seek(byte_offset)
                    import binascii
                    content = binascii.hexlify(f.read(8192), sep=" ", bytes_per_sep=2).decode("utf-8")
                    new_offset = f.tell()
                res_text = f"--- CONTENU HEXADECIMAL ---\n\n{content}"

            await events.status(
                echo_i18n.t("echo.tool.explorer.read_done", lang), done=True
            )
            return wrap_tool_output(
                text=res_text,
                status={"status": "success", "new_offset": str(new_offset), "total_size": str(size)},
            )
        except Exception as e:
            return wrap_tool_output(
                text=f"❌ Erreur : {str(e)}",
                status={"status": "error", "error_code": "read_error"},
            )

    @staticmethod
    def _parse_timecode_to_seconds(raw: Optional[Union[str, int, float]]) -> Optional[float]:
        """Parse un repère temporel (secondes, '12.5s', 'MM:SS(.mmm)', 'HH:MM:SS(.mmm)') en secondes."""
        if raw is None:
            return None
        if isinstance(raw, bool):
            raise ValueError("Un booléen n'est pas un repère temporel valide.")
        if isinstance(raw, (int, float)):
            val = float(raw)
            if not math.isfinite(val) or val < 0.0:
                raise ValueError(f"Repère temporel invalide : {raw!r}")
            return val
        if not isinstance(raw, str):
            raise ValueError(f"Type de repère temporel non supporté : {type(raw).__name__}")
        s = raw.strip()
        if not s:
            return None
        if ":" in s:
            parts = [p.strip() for p in s.split(":")]
            if len(parts) == 2:
                h = 0
                m_str, sec_str = parts
            elif len(parts) == 3:
                h_str, m_str, sec_str = parts
                if not re.fullmatch(r"\d+", h_str):
                    raise ValueError(f"Heures invalides dans le repère temporel : {raw!r}")
                h = int(h_str)
            else:
                raise ValueError(f"Format horaire invalide : {raw!r}")
            if not re.fullmatch(r"\d+", m_str) or not re.fullmatch(r"\d+(?:\.\d+)?", sec_str):
                raise ValueError(f"Minutes ou secondes invalides dans le repère temporel : {raw!r}")
            m = int(m_str)
            sec = float(sec_str)
            if not (0 <= m < 60) or not math.isfinite(sec) or not (0.0 <= sec < 60.0):
                raise ValueError(f"Composantes temporelles hors bornes [0..59] : {raw!r}")
            total = h * 3600.0 + m * 60.0 + sec
            if not math.isfinite(total) or total < 0.0:
                raise ValueError(f"Repère temporel hors bornes : {raw!r}")
            return total
        num_str = s[:-1].strip() if s.lower().endswith("s") else s
        try:
            val = float(num_str)
        except ValueError as exc:
            raise ValueError(f"Repère temporel numérique invalide : {raw!r}") from exc
        if not math.isfinite(val) or val < 0.0:
            raise ValueError(f"Repère temporel négatif ou non fini : {raw!r}")
        return val

    @staticmethod
    def _parse_fps_fraction(raw: Optional[str]) -> Optional[float]:
        """Parse une fraction FPS ('30000/1001') ou un flottant ('25') dans l'intervalle (0.0, 1000.0]."""
        if raw is None:
            return None
        s = str(raw).strip()
        if not s:
            return None
        try:
            if "/" in s:
                parts = s.split("/")
                if len(parts) != 2:
                    return None
                num = float(parts[0].strip())
                den = float(parts[1].strip())
                if not math.isfinite(num) or not math.isfinite(den) or den <= 0.0:
                    return None
                val = num / den
            else:
                val = float(s)
        except (ValueError, ZeroDivisionError):
            return None
        if not math.isfinite(val) or val <= 0.0 or val > 1000.0:
            return None
        return val

    @staticmethod
    def _format_hms(seconds: float, include_ms: bool = False) -> str:
        """Formate un nombre de secondes en HH:MM:SS (ou HH:MM:SS.mmm si include_ms=True et ms > 0)."""
        if not include_ms:
            total = max(0, int(round(seconds)))
            h, rem = divmod(total, 3600)
            m, s = divmod(rem, 60)
            return f"{h:02d}:{m:02d}:{s:02d}"
        total_ms = max(0, int(round(seconds * 1000.0)))
        total_sec, ms = divmod(total_ms, 1000)
        h, rem = divmod(total_sec, 3600)
        m, s = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}" if ms > 0 else f"{h:02d}:{m:02d}:{s:02d}"

    @classmethod
    def _shift_timestamps(cls, text: str, offset_sec: float) -> str:
        """Recale dynamiquement les horodatages [HH:MM:SS(.mmm)] ou [MM:SS(.mmm)] d'un rapport selon l'offset temporel."""
        if not text or offset_sec <= 0:
            return text
        offset_has_ms = abs(offset_sec - round(offset_sec)) > 1e-3

        def _parse_and_shift(ts_str: str) -> str:
            parts = ts_str.split(":")
            if len(parts) == 3:
                sec = int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
            else:
                sec = int(parts[0]) * 60 + float(parts[1])
            use_ms = ("." in ts_str) or offset_has_ms
            return cls._format_hms(sec + offset_sec, include_ms=use_ms)

        def _replacer(match: re.Match) -> str:
            t1 = _parse_and_shift(match.group(1))
            t2 = match.group(2)
            if t2:
                return f"[{t1} - {_parse_and_shift(t2)}]"
            return f"[{t1}]"

        return re.sub(
            r"\[(\d{1,2}:\d{2}(?::\d{2})?(?:\.\d{1,3})?)(?:\s*-\s*(\d{1,2}:\d{2}(?::\d{2})?(?:\.\d{1,3})?))?\]",
            _replacer,
            text,
        )

    _FFMPEG_BIN: Optional[str] = None
    _FFMPEG_SEMAPHORES: Dict[int, Tuple[int, asyncio.Semaphore]] = {}
    _SEGMENT_SEMAPHORES: Dict[int, Tuple[int, asyncio.Semaphore]] = {}
    _FFMPEG_INIT_LOCKS: Dict[int, asyncio.Lock] = {}

    @staticmethod
    def _get_loop_semaphore(
        registry: Dict[int, Tuple[int, asyncio.Semaphore]], limit: int
    ) -> asyncio.Semaphore:
        """Retourne un sémaphore lié à la boucle événementielle courante, recréé si la limite change."""
        safe_limit = max(1, int(limit))
        loop_id = id(asyncio.get_running_loop())
        entry = registry.get(loop_id)
        if entry is None or entry[0] != safe_limit:
            sem = asyncio.Semaphore(safe_limit)
            registry[loop_id] = (safe_limit, sem)
            return sem
        return entry[1]

    def _get_ffmpeg_semaphore(self) -> asyncio.Semaphore:
        """
        Retourne le sémaphore global de régulation des transcodages FFmpeg concurrents.
        Empêche l'effondrement CPU et les pics OOM RAM (N * 30 Mo) en environnement multi-utilisateur / multi-chat
        en sérialisant les extractions lourdes à l'échelle du worker Open WebUI.
        """
        limit = max(1, int(getattr(self.valves, "MAX_CONCURRENT_TRANSCODES", 1)))
        return self._get_loop_semaphore(Tools._FFMPEG_SEMAPHORES, limit)

    def _get_segment_semaphore(self) -> asyncio.Semaphore:
        """Retourne le sémaphore global de régulation des segments multimodaux analysés en parallèle."""
        limit = max(
            1,
            int(getattr(self.valves, "MAX_CONCURRENT_SEGMENTS", ECHO_MAX_CONCURRENT_MULTIMODAL_SEGMENTS)),
        )
        return self._get_loop_semaphore(Tools._SEGMENT_SEMAPHORES, limit)

    @classmethod
    def _get_ffmpeg_init_lock(cls) -> asyncio.Lock:
        """Retourne le verrou d'initialisation FFmpeg lié à la boucle événementielle courante."""
        loop_id = id(asyncio.get_running_loop())
        lock = cls._FFMPEG_INIT_LOCKS.get(loop_id)
        if lock is None:
            lock = asyncio.Lock()
            cls._FFMPEG_INIT_LOCKS[loop_id] = lock
        return lock

    @staticmethod
    async def _acquire_or_abort(sem: asyncio.Semaphore, abort_event: asyncio.Event) -> bool:
        """Tente d'acquérir `sem` tout en interrompant l'attente si `abort_event` est déclenché."""
        if abort_event.is_set():
            return False
        acq_task = asyncio.create_task(sem.acquire())
        abort_task = asyncio.create_task(abort_event.wait())
        try:
            _, pending = await asyncio.wait(
                {acq_task, abort_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for p in pending:
                p.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
            if abort_event.is_set():
                if (
                    acq_task.done()
                    and not acq_task.cancelled()
                    and acq_task.exception() is None
                    and acq_task.result()
                ):
                    sem.release()
                return False
            return True
        except BaseException:
            for t in (acq_task, abort_task):
                if not t.done():
                    t.cancel()
            await asyncio.gather(acq_task, abort_task, return_exceptions=True)
            if (
                acq_task.done()
                and not acq_task.cancelled()
                and acq_task.exception() is None
                and acq_task.result()
            ):
                sem.release()
            raise

    @staticmethod
    def _lower_posix_priority() -> None:
        """Abaisse la priorité d'ordonnancement CPU du sous-processus au niveau le plus bas (nice +19) sous Linux/POSIX."""
        try:
            os.nice(19)
        except Exception:
            pass

    @classmethod
    def _get_low_priority_subprocess_kwargs(cls) -> dict:
        """
        Construit les arguments plateforme de `asyncio.create_subprocess_exec` pour exécuter FFmpeg
        en priorité CPU minimale (`os.nice(19)` sous Linux/Docker, `IDLE_PRIORITY_CLASS` sous Windows),
        garantissant que la boucle événementielle Open WebUI, FastAPI et SQLite restent toujours prioritaires.
        """
        if os.name == "nt":
            return {"creationflags": 0x00000040}  # IDLE_PRIORITY_CLASS
        if hasattr(os, "nice"):
            return {"preexec_fn": cls._lower_posix_priority}
        return {}

    async def _ensure_ffmpeg_bin(self) -> str:
        """
        Résout le chemin de l'exécutable ffmpeg (natif ou statique via imageio-ffmpeg).
        Sur open-webui:main-slim dépourvu de /usr/bin/ffmpeg, provisionne imageio-ffmpeg à chaud si nécessaire.
        """
        if Tools._FFMPEG_BIN and os.path.exists(Tools._FFMPEG_BIN):
            return Tools._FFMPEG_BIN

        async with self._get_ffmpeg_init_lock():
            if Tools._FFMPEG_BIN and os.path.exists(Tools._FFMPEG_BIN):
                return Tools._FFMPEG_BIN

            sys_ffmpeg = shutil.which("ffmpeg")
            if sys_ffmpeg:
                Tools._FFMPEG_BIN = sys_ffmpeg
                return sys_ffmpeg

            try:
                import imageio_ffmpeg
                exe = await asyncio.to_thread(imageio_ffmpeg.get_ffmpeg_exe)
                if exe and os.path.exists(exe):
                    Tools._FFMPEG_BIN = exe
                    return exe
            except ImportError:
                try:
                    proc = await asyncio.create_subprocess_exec(
                        sys.executable, "-m", "pip", "install", "--quiet",
                        "--break-system-packages", "imageio-ffmpeg",
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    await asyncio.wait_for(proc.communicate(), timeout=60.0)
                    import imageio_ffmpeg
                    exe = await asyncio.to_thread(imageio_ffmpeg.get_ffmpeg_exe)
                    if exe and os.path.exists(exe):
                        Tools._FFMPEG_BIN = exe
                        return exe
                except Exception:
                    pass
            except Exception:
                pass

            return "ffmpeg"

    async def _probe_media_info(self, fpath: str) -> Tuple[Optional[float], Optional[float]]:
        """Sonde la durée (en secondes) et le FPS vidéo natif d'un média via ffprobe ou ffmpeg."""
        duration: Optional[float] = None
        native_fps: Optional[float] = None

        ffprobe_bin = shutil.which("ffprobe")
        if ffprobe_bin:
            try:
                proc = await asyncio.create_subprocess_exec(
                    ffprobe_bin,
                    "-v", "error",
                    "-show_entries", "format=duration:stream=codec_type,avg_frame_rate,r_frame_rate",
                    "-of", "json",
                    fpath,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
                raw_json = stdout.decode("utf-8", errors="ignore").strip()
                if raw_json:
                    data = json.loads(raw_json)
                    fmt_dur = (data.get("format") or {}).get("duration")
                    if fmt_dur and str(fmt_dur) != "N/A":
                        dur = float(fmt_dur)
                        if math.isfinite(dur) and dur > 0:
                            duration = dur
                    for stream in data.get("streams") or []:
                        if (stream.get("codec_type") or "").lower() == "video":
                            native_fps = (
                                self._parse_fps_fraction(stream.get("avg_frame_rate"))
                                or self._parse_fps_fraction(stream.get("r_frame_rate"))
                            )
                            break
            except Exception:
                pass

        if duration is None or native_fps is None:
            ffmpeg_bin = await self._ensure_ffmpeg_bin()
            try:
                proc = await asyncio.create_subprocess_exec(
                    ffmpeg_bin, "-hide_banner", "-i", fpath,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                _, stderr = await asyncio.wait_for(proc.communicate(), timeout=15.0)
                err_txt = stderr.decode("utf-8", errors="ignore")
                if duration is None:
                    m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err_txt)
                    if m_dur:
                        dur = int(m_dur.group(1)) * 3600 + int(m_dur.group(2)) * 60 + float(m_dur.group(3))
                        if math.isfinite(dur) and dur > 0:
                            duration = dur
                if native_fps is None:
                    for line in err_txt.splitlines():
                        if "Video:" in line:
                            m_fps = re.search(r"(\d+(?:\.\d+)?)\s*fps", line)
                            if not m_fps:
                                m_fps = re.search(r"(\d+(?:\.\d+)?)\s*tbr", line)
                            if m_fps:
                                val = float(m_fps.group(1))
                                if math.isfinite(val) and 0.0 < val <= 1000.0:
                                    native_fps = val
                            break
            except Exception:
                pass

        return duration, native_fps

    async def _probe_media_duration(self, fpath: str) -> Optional[float]:
        """Sonde la durée exacte (en secondes) d'un flux audio ou vidéo via _probe_media_info."""
        duration, _ = await self._probe_media_info(fpath)
        return duration

    @staticmethod
    def _get_ffmpeg_muxer_and_mime(mime: str, ext: str) -> Tuple[List[str], str]:
        """Sélectionne le conteneur streamable sur stdout (pipe:1) adapté au flux audio ou vidéo."""
        ext = (ext or "").lower()
        if mime.startswith("audio/"):
            # Prioriser l'extension réelle pour choisir le conteneur FFmpeg adapté au flux source.
            if ext in (".aac", ".m4a"):
                return ["-f", "adts"], "audio/aac"
            if ext in (".ogg", ".opus"):
                return ["-f", "ogg"], "audio/ogg"
            if ext == ".flac":
                return ["-f", "flac"], "audio/flac"
            if ext == ".wav":
                return ["-f", "wav"], "audio/wav"
            if ext == ".mp3":
                return ["-f", "mp3"], "audio/mp3"
            if mime in ("audio/aac", "audio/mp4", "audio/x-m4a", "audio/m4a"):
                return ["-f", "adts"], "audio/aac"
            if mime in ("audio/ogg", "audio/opus"):
                return ["-f", "ogg"], "audio/ogg"
            if mime == "audio/flac":
                return ["-f", "flac"], "audio/flac"
            if mime in ("audio/wav", "audio/x-wav"):
                return ["-f", "wav"], "audio/wav"
            if mime in ("audio/mp3", "audio/mpeg"):
                return ["-f", "mp3"], "audio/mp3"
            return ["-f", "matroska"], "audio/webm"

        # Prioriser l'extension réelle : get_gemini_mime() normalise .webm/.mov/.mpeg en video/mp4 pour Gemini.
        if ext in (".webm", ".mkv"):
            return ["-f", "matroska"], "video/webm"
        if ext in (".mpeg", ".mpg", ".ts"):
            return ["-f", "mpegts"], "video/mpeg"
        if mime == "video/webm":
            return ["-f", "matroska"], "video/webm"
        if mime in ("video/mpeg", "video/mp2t"):
            return ["-f", "mpegts"], "video/mpeg"
        return [
            "-f", "mp4",
            "-movflags", "frag_keyframe+empty_moov+default_base_moof",
            "-frag_duration", "5000000",
        ], "video/mp4"

    @staticmethod
    def _trim_fmp4_to_max_bytes(
        buf: bytearray,
        max_bytes: int,
        target_fps: float = ECHO_VIDEO_DEFAULT_FPS,
    ) -> Tuple[Optional[bytes], float]:
        """
        Tronque un buffer fMP4 en mémoire vive exactement à la fin du dernier couple complet
        (moof + mdat) inférieur ou égal à max_bytes, et calcule la durée vidéo exacte extraite selon target_fps.
        """
        safe_fps = max(float(target_fps), ECHO_VIDEO_MIN_FPS)
        pos = 0
        last_valid_end = 0
        video_frames = 0
        has_moov = False
        buf_len = len(buf)

        while pos + 8 <= buf_len and pos <= max_bytes:
            sz, btype = struct.unpack(">I4s", buf[pos:pos + 8])
            if sz < 8 or pos + sz > max_bytes or pos + sz > buf_len:
                break
            if btype == b"moov":
                has_moov = True
            elif btype == b"moof":
                mpos = pos + 8
                mend = pos + sz
                frag_vframes = 0
                while mpos + 8 <= mend:
                    msz, mtype = struct.unpack(">I4s", buf[mpos:mpos + 8])
                    if msz < 8 or mpos + msz > mend:
                        break
                    if mtype == b"traf":
                        tpos = mpos + 8
                        tend = mpos + msz
                        is_vid = False
                        while tpos + 8 <= tend:
                            tsz, ttype = struct.unpack(">I4s", buf[tpos:tpos + 8])
                            if tsz < 8 or tpos + tsz > tend:
                                break
                            if ttype == b"tfhd" and tsz >= 16:
                                tid = struct.unpack(">I", buf[tpos + 12:tpos + 16])[0]
                                is_vid = (tid == 1)
                            elif ttype == b"trun" and is_vid and tsz >= 16:
                                frag_vframes += struct.unpack(">I", buf[tpos + 12:tpos + 16])[0]
                            tpos += tsz
                    mpos += msz

                if pos + sz + 8 <= buf_len:
                    next_sz, next_type = struct.unpack(">I4s", buf[pos + sz:pos + sz + 8])
                    frag_end = pos + sz + next_sz
                    if next_type == b"mdat" and next_sz >= 8 and frag_end <= max_bytes and frag_end <= buf_len:
                        video_frames += frag_vframes
                        last_valid_end = frag_end
                        pos = frag_end
                        continue
                break
            pos += sz

        if has_moov and last_valid_end > 0 and video_frames > 0:
            return bytes(buf[:last_valid_end]), float(video_frames) / safe_fps
        return None, 0.0

    async def _extract_media_segment_bytes(
        self,
        fpath: str,
        mime: str,
        start_sec: float,
        end_sec: float,
        max_bytes: int,
        allow_overflow: bool = False,
        target_fps: float = ECHO_VIDEO_DEFAULT_FPS,
    ) -> Tuple[Optional[bytes], str, int, float]:
        """
        Extrait une tranche [start_sec, end_sec] 100% en mémoire vive via FFmpeg (pipe:1) sous régulation CPU/RAM :
        - Vidéo : décimation temporelle à target_fps (-vf fps=...) en résolution spatiale native intacte + piste audio copiée bit-à-bit (-c:a copy),
          saut conditionnel des trames non-référencées au décodage (-skip_frame noref si fps <= ECHO_VIDEO_SKIP_NOREF_MAX_FPS), bridage à 2 threads CPU,
          priorité OS minimale (nice 19 / IDLE_PRIORITY_CLASS) et sérialisation inter-chats via sémaphore (_get_ffmpeg_semaphore).
        - Audio : copie binaire directe (-c copy).
        Retourne (raw_bytes, out_mime, status_code, actual_duration_sec) où status_code vaut :
          0 = succès, 1 = dépassement max_bytes (overflow VBR), -1 = EOF ou erreur.
        """
        ext = os.path.splitext(fpath)[1].lower()
        muxer_args, out_mime = self._get_ffmpeg_muxer_and_mime(mime, ext)
        ffmpeg_bin = await self._ensure_ffmpeg_bin()
        seg_duration = max(0.1, end_sec - start_sec)
        is_video = mime.startswith("video/")
        safe_fps = max(ECHO_VIDEO_MIN_FPS, min(float(target_fps), ECHO_VIDEO_MAX_FPS))
        # Optimisation CPU : en entrée vidéo à bas FPS, -skip_frame noref court-circuite les B-frames non-référencées ;
        # au-delà de ECHO_VIDEO_SKIP_NOREF_MAX_FPS, il est désactivé pour préserver toutes les B-frames.
        input_args = (
            ["-threads", "2", "-skip_frame", "noref"]
            if (is_video and safe_fps <= ECHO_VIDEO_SKIP_NOREF_MAX_FPS)
            else (["-threads", "2"] if is_video else [])
        )
        fps_expr = f"{safe_fps:.3f}".rstrip("0").rstrip(".")
        gop_size = str(max(10, int(round(safe_fps * 2.0))))
        codec_args = (
            [
                "-filter_threads", "1",
                "-vf", f"fps={fps_expr},scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-pix_fmt", "yuv420p",
                "-c:v", "libx264",
                "-preset", "veryfast",
                "-qp", "26",
                "-g", gop_size,
                "-bf", "0",
                "-threads", "2",
                "-c:a", "copy",
            ]
            if is_video
            else ["-c", "copy"]
        )
        prio_kwargs = self._get_low_priority_subprocess_kwargs()
        _LAST_MEDIA_EXTRACT_ERROR.set(None)

        async def _run_ffmpeg(m_args: List[str], fmt_mime: str) -> Tuple[Optional[bytes], int, float]:
            muxer_name = m_args[1] if len(m_args) > 1 else " ".join(m_args)
            cmd = [
                ffmpeg_bin,
                "-hide_banner",
                "-loglevel", "error",
                "-ss", f"{start_sec:.3f}",
                "-t", f"{seg_duration:.3f}",
                *input_args,
                "-i", fpath,
                *codec_args,
                *m_args,
                "pipe:1",
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **prio_kwargs,
            )
            # Drainer stderr en parallèle pour éviter tout blocage pipe et préserver le diagnostic d'échec.
            proc_stderr = getattr(proc, "stderr", None)
            stderr_task = asyncio.create_task(proc_stderr.read()) if proc_stderr is not None else None
            buf = bytearray()
            overflow = False

            async def _collect_stderr() -> str:
                if stderr_task is None:
                    return ""
                try:
                    raw_err = await stderr_task
                    return raw_err.decode("utf-8", errors="replace").strip()[:500]
                except Exception:
                    return ""

            try:
                while True:
                    chunk = await proc.stdout.read(65536)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if not allow_overflow and len(buf) > max_bytes:
                        overflow = True
                        proc.kill()
                        break
                await proc.wait()
            except Exception as exc:
                try:
                    proc.kill()
                    await proc.wait()
                except Exception:
                    pass
                if stderr_task is not None and not stderr_task.done():
                    stderr_task.cancel()
                    await asyncio.gather(stderr_task, return_exceptions=True)
                err_msg = f"ffmpeg exception ({muxer_name}): {exc}"
                _LAST_MEDIA_EXTRACT_ERROR.set(err_msg)
                logger.warning(
                    "Échec extraction segment FFmpeg (%s) sur %s [%.3fs +%.3fs]",
                    err_msg, fpath, start_sec, seg_duration,
                )
                return None, -1, 0.0

            if overflow:
                if stderr_task is not None and not stderr_task.done():
                    stderr_task.cancel()
                    await asyncio.gather(stderr_task, return_exceptions=True)
                if fmt_mime == "video/mp4":
                    trimmed, trimmed_dur = self._trim_fmp4_to_max_bytes(buf, max_bytes, target_fps=safe_fps)
                    min_trimmed_dur = min(5.0, max(1.0, seg_duration * 0.25))
                    if trimmed is not None and trimmed_dur >= min_trimmed_dur:
                        return trimmed, 0, trimmed_dur
                return None, 1, 0.0

            stderr_txt = await _collect_stderr()
            if proc.returncode != 0 or len(buf) == 0:
                err_msg = f"ffmpeg rc={proc.returncode}, muxer={muxer_name}, bytes={len(buf)}"
                if stderr_txt:
                    err_msg += f", stderr={stderr_txt}"
                _LAST_MEDIA_EXTRACT_ERROR.set(err_msg)
                logger.warning(
                    "Échec extraction segment FFmpeg (%s) sur %s [%.3fs +%.3fs]",
                    err_msg, fpath, start_sec, seg_duration,
                )
                return None, -1, 0.0
            _LAST_MEDIA_EXTRACT_ERROR.set(None)
            return bytes(buf), 0, seg_duration

        async with self._get_ffmpeg_semaphore():
            data, code, actual_dur = await _run_ffmpeg(muxer_args, out_mime)
            if code == 1:
                return None, out_mime, 1, 0.0
            if data is None and is_video and muxer_args[1] != "matroska":
                # Fallback conteneur universel Matroska (conservant strictement -c:a copy) si le codec audio source est incompatible avec fMP4
                out_mime = "video/webm"
                data, code, actual_dur = await _run_ffmpeg(["-f", "matroska"], out_mime)
                if code == 1:
                    return None, out_mime, 1, 0.0
            return data, out_mime, code, actual_dur

    async def _iter_pdf_memory_segments(
        self, fpath: str, max_bytes: int
    ) -> AsyncGenerator[Tuple[str, str, float, Optional[str], bool], None]:
        """Segmente un PDF volumineux (> MAX_MULTIMODAL_SIZE_KB) par lots de pages en O(1) RAM (io.BytesIO)."""
        fh = None
        yielded_any = False
        try:
            def _open_pdf():
                from pypdf import PdfReader
                stream = open(fpath, "rb")
                try:
                    reader = PdfReader(stream)
                    return stream, reader, len(reader.pages)
                except Exception:
                    stream.close()
                    raise

            fh, reader, total_pages = await asyncio.to_thread(_open_pdf)
            if total_pages == 0:
                yield f"___ECHO_STREAM_FILE___{fpath}___", "application/pdf", 0.0, None, False
                return

            def _build_next_batch(start_idx: int) -> Tuple[bytes, str, int]:
                from pypdf import PdfWriter
                writer = PdfWriter()
                last_valid_bytes = b""
                for idx in range(start_idx, total_pages):
                    writer.add_page(reader.pages[idx])
                    bio = io.BytesIO()
                    writer.write(bio)
                    cur_bytes = bio.getvalue()
                    if len(cur_bytes) > max_bytes and len(writer.pages) > 1:
                        return last_valid_bytes, f"Pages {start_idx + 1}-{idx}/{total_pages}", idx
                    last_valid_bytes = cur_bytes
                return last_valid_bytes, f"Pages {start_idx + 1}-{total_pages}/{total_pages}", total_pages

            cur_idx = 0
            while cur_idx < total_pages:
                raw_pdf, label, cur_idx = await asyncio.to_thread(_build_next_batch, cur_idx)
                has_more = cur_idx < total_pages
                marker = register_memory_stream(raw_pdf)
                yielded_any = True
                yield marker, "application/pdf", 0.0, label, has_more
        except Exception:
            if not yielded_any:
                yield f"___ECHO_STREAM_FILE___{fpath}___", "application/pdf", 0.0, None, False
            else:
                raise
        finally:
            if fh is not None:
                try:
                    fh.close()
                except Exception:
                    pass

    async def _iter_in_memory_segments(
        self,
        fpath: str,
        mime: str,
        start_sec: Optional[float] = None,
        end_sec: Optional[float] = None,
        effective_fps: float = ECHO_VIDEO_DEFAULT_FPS,
        duration: Optional[float] = None,
    ) -> AsyncGenerator[Tuple[str, str, float, Optional[str], bool], None]:
        """
        Générateur JIT de segments multimodaux en mémoire vive :
        - Fast-Path Zéro-RAM sur fichier direct si aucune fenêtre temporelle, Taille <= MAX_MULTIMODAL_SIZE_KB et Durée <= plafond tokens.
        - Segmentation en mémoire vive (FFmpeg pipe:1 ou pypdf BytesIO) sur [start_sec, end_sec] avec troncature fMP4 zéro-perte ou dichotomie.
        """
        max_bytes = self.valves.MAX_MULTIMODAL_SIZE_KB * 1024
        file_size = os.path.getsize(fpath)

        is_av = mime.startswith(("audio/", "video/"))
        is_video = mime.startswith("video/")
        if is_av and duration is None:
            duration = await self._probe_media_duration(fpath)

        base_max_duration_sec = float(int(2700 * (ECHO_MAX_CONTEXT_SIZE / 1048576)))
        max_duration_sec = (
            max(10.0, base_max_duration_sec / max(effective_fps, 1.0))
            if is_video
            else base_max_duration_sec
        )
        has_time_window = (start_sec is not None) or (end_sec is not None)

        # 1. Fast-Path : Pas de fenêtre temporelle, Taille <= plafond octets et Durée <= plafond tokens
        if (not has_time_window) and file_size <= max_bytes and (duration is None or duration <= max_duration_sec):
            yield f"___ECHO_STREAM_FILE___{fpath}___", mime, 0.0, None, False
            return

        # 2. Segmentation PDF en mémoire vive
        if mime == "application/pdf" and file_size > max_bytes:
            async with contextlib.aclosing(self._iter_pdf_memory_segments(fpath, max_bytes)) as pdf_iter:
                async for seg in pdf_iter:
                    yield seg
            return

        # 3. Segmentation Audio/Vidéo en mémoire vive (sans recouvrement : overlap = 0)
        if is_av:
            win_start = start_sec if start_sec is not None else 0.0
            win_end = end_sec if end_sec is not None else duration
            if win_end is not None and win_end > win_start:
                if is_video:
                    step_sec = max_duration_sec
                else:
                    bps = (file_size / duration) if (duration and duration > 0) else 0.0
                    safe_target_bytes = int(max_bytes * 0.85)
                    step_by_size = (safe_target_bytes / bps) if bps > 0 else max_duration_sec
                    step_sec = max(15.0, min(max_duration_sec, step_by_size))

                queue: List[Tuple[float, float]] = []
                cur = win_start
                while cur < win_end:
                    nxt = min(win_end, cur + step_sec)
                    queue.append((cur, nxt))
                    if nxt >= win_end:
                        break
                    cur = nxt
                unknown_end = False
            else:
                # Si la borne de fin est inconnue (Duration: N/A et end_sec absent), progresse par fenêtres jusqu'à EOF
                step_sec = max_duration_sec if is_video else 300.0
                queue = [(win_start, win_start + step_sec)]
                unknown_end = True

            min_split_span = max(2.0, min(10.0, 10.0 / max(effective_fps, 1.0)))
            yielded_any = False
            while queue:
                s_sec, e_sec = queue.pop(0)
                span = e_sec - s_sec
                can_split = span > min_split_span
                raw_bytes, seg_mime, status_code, actual_dur = await self._extract_media_segment_bytes(
                    fpath,
                    mime,
                    s_sec,
                    e_sec,
                    max_bytes,
                    allow_overflow=not can_split,
                    target_fps=effective_fps,
                )
                if status_code == 1 and can_split:
                    # Subdivision dichotomique bout-à-bout (sans recouvrement) si le flux non-fMP4 extrait dépasse 30 Mo
                    mid = (s_sec + e_sec) / 2.0
                    queue.insert(0, (mid, e_sec))
                    queue.insert(0, (s_sec, mid))
                    continue
                if raw_bytes:
                    effective_end = min(e_sec, s_sec + actual_dur) if actual_dur > 0 else e_sec
                    if can_split and (e_sec - effective_end) > 1.0:
                        queue.insert(0, (effective_end, e_sec))
                    is_full_single = (
                        (not has_time_window)
                        and (not unknown_end)
                        and (s_sec == 0.0)
                        and (duration is not None and effective_end >= duration - 1.0)
                        and (len(queue) == 0)
                    )
                    if unknown_end and not queue and len(raw_bytes) > 4096:
                        queue.append((effective_end, effective_end + step_sec))
                    has_more = bool(queue)
                    marker = register_memory_stream(raw_bytes)
                    if is_full_single:
                        label = None
                    elif has_time_window and len(queue) == 0 and abs(s_sec - win_start) < 1e-3:
                        label = (
                            f"Extrait [{self._format_hms(s_sec, include_ms=True)} - "
                            f"{self._format_hms(effective_end, include_ms=True)}]"
                        )
                    else:
                        label = f"Segment [{self._format_hms(s_sec)} - {self._format_hms(effective_end)}]"
                    yielded_any = True
                    yield marker, seg_mime, s_sec, label, has_more
                else:
                    err_detail = _LAST_MEDIA_EXTRACT_ERROR.get() or ""
                    if unknown_end and yielded_any:
                        break
                    is_empty_tail_eof = (
                        yielded_any and
                        (not err_detail or "rc=0," in err_detail) and
                        span <= 1.0
                    )
                    msg = (
                        f"Extraction FFmpeg impossible sur [{self._format_hms(s_sec)} - {self._format_hms(e_sec)}] "
                        f"({seg_mime}) : {err_detail or 'flux vide'}"
                    )
                    logger.warning("Segment multimodal en échec : %s (fichier=%s)", msg, fpath)
                    if not is_empty_tail_eof:
                        raise RuntimeError(msg)
            return

        # 4. Fallback de sécurité si un binaire non-segmentable dépasse MAX_MULTIMODAL_SIZE_KB
        if file_size > max_bytes:
            raise ValueError(
                f"Max Size Exceeded : Le fichier ({file_size / (1024 * 1024):.1f} Mo) dépasse la limite autorisée "
                f"de {self.valves.MAX_MULTIMODAL_SIZE_KB / 1024:.1f} Mo et son format ({mime}) ne supporte pas la segmentation."
            )
        yield f"___ECHO_STREAM_FILE___{fpath}___", mime, 0.0, None, False

    async def _call_apollo_with_heartbeat(
        self,
        payload: dict,
        uid: str,
        metadata: dict,
        events: EchoEvents,
    ) -> Tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
        """
        Exécute de façon factorisée l'appel EchoGeminiClient.call_cascade sur MODEL_APOLLO
        avec gestion des timeouts et validation stricte de la réponse.
        Retourne (clean_text, model_used, reason, error_msg).
        """
        cid = metadata.get("chat_id") if isinstance(metadata, dict) else None
        cascade_task = asyncio.create_task(
            dispatch_tool_cascade(
                target_model_key="MODEL_APOLLO",
                payload=payload,
                user_id=uid,
                chat_id=cid,
                metadata=metadata,
                events=events,
                timeout=self.valves.PROBE_TIMEOUT,
                include_thoughts=False,
                override_thinking=ECHO_THINKING_TOOL_SPECIALIST,
            )
        )

        try:
            await cascade_task
        except asyncio.CancelledError:
            if not cascade_task.done():
                cascade_task.cancel()
            await asyncio.gather(cascade_task, return_exceptions=True)
            raise
        except Exception as e:
            return None, None, None, str(e)

        if cascade_task.exception():
            return None, None, None, str(cascade_task.exception())

        data, model_used, reason = cascade_task.result()
        if not data:
            return None, model_used, reason, "Cascade épuisée : aucun modèle disponible."

        target = data.get("response") if isinstance(data, dict) and isinstance(data.get("response"), dict) else data
        if not isinstance(target, dict):
            return None, model_used, reason, "Réponse invalide du modèle."

        candidates = target.get("candidates") or []
        if not isinstance(candidates, list) or not candidates or not isinstance(candidates[0], dict):
            diag = describe_empty_llm_response(data)
            err_msg = diag["summary"] if diag["kind"] != "empty" else "Réponse vide du modèle."
            return None, model_used, reason, err_msg

        raw_parts = (candidates[0].get("content") or {}).get("parts") or []
        if not isinstance(raw_parts, list) or not raw_parts:
            diag = describe_empty_llm_response(data)
            err_msg = diag["summary"] if diag["kind"] != "empty" else "Réponse vide du modèle."
            return None, model_used, reason, err_msg

        sentinel = "__ECHO_EMPTY_MULTIMODAL_RESPONSE__"
        _, clean = extract_response_parts_and_text(target, fallback_error=sentinel)
        if not clean or clean == sentinel:
            diag = describe_empty_llm_response(data)
            err_msg = (
                diag["summary"]
                if diag["kind"] != "empty"
                else "Réponse vide du modèle (aucun contenu textuel exploitable)."
            )
            return None, model_used, reason, err_msg

        return clean, model_used, reason, None

    async def _execute_multimodal_analysis(
        self,
        file_id: str,
        user_prompt: str,
        mode: Literal["probe", "sensory"],
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        fps: Optional[float] = None,
        __user__: dict = {},
        __metadata__: dict = {},
        __event_emitter__: Any = None,
        __event_call__: Any = None,
    ) -> Any:
        """
        Pipeline maître factorisé pour `consult_multimedia_file` (modes "probe" et "sensory").
        Gère la validation temporelle/FPS, la résolution multi-espaces, le streaming Zéro-RAM ou la segmentation
        Map-Reduce en mémoire vive, le recalage chronologique des timestamps et la synthèse de consolidation.
        """
        try:
            start_sec = self._parse_timecode_to_seconds(start_time)
            end_sec = self._parse_timecode_to_seconds(end_time)
        except ValueError as exc:
            return wrap_tool_output(
                text=f"❌ Plage temporelle invalide : {exc}",
                status={"status": "error", "error_code": "invalid_time_range"},
            )
        if start_sec is not None and end_sec is not None and end_sec <= start_sec:
            return wrap_tool_output(
                text=(
                    f"❌ Plage temporelle invalide : end_time ({end_sec:g}s) "
                    f"doit être strictement supérieur à start_time ({start_sec:g}s)."
                ),
                status={"status": "error", "error_code": "invalid_time_range"},
            )
        if fps is not None:
            try:
                fps_val = float(fps)
                if isinstance(fps, bool) or not math.isfinite(fps_val) or fps_val <= 0.0:
                    raise ValueError("fps doit être un nombre fini strictement positif.")
            except (TypeError, ValueError) as exc:
                return wrap_tool_output(
                    text=f"❌ Paramètre fps invalide : {exc}",
                    status={"status": "error", "error_code": "invalid_fps"},
                )

        events = EchoEvents(__event_emitter__, __event_call__)
        uid = __user__.get("id", "system") if __user__ else "system"
        cid = __metadata__.get("chat_id") if __metadata__ else None
        fpath = self._resolve_extended_file_path(uid, cid, file_id)
        if not fpath:
            return wrap_tool_output(
                text="❌ Fichier introuvable.",
                status={"status": "error", "error_code": "file_not_found"},
            )

        mime, supported = get_gemini_mime(fpath)
        if not supported:
            return wrap_tool_output(
                text=f"❌ Type {mime} non supporté.",
                status={"status": "error", "error_code": "unsupported_mime", "mime": mime},
            )

        safe_name = extract_clean_filename(fpath)
        is_av = mime.startswith(("audio/", "video/"))
        is_video = mime.startswith("video/")
        duration: Optional[float] = None
        native_fps: Optional[float] = None
        effective_fps: float = ECHO_VIDEO_DEFAULT_FPS
        fps_clamped = False
        param_warnings: List[str] = []

        if not is_av:
            if start_sec is not None or end_sec is not None:
                param_warnings.append(f"Plage temporelle ignorée pour un fichier non audio/vidéo ({mime}).")
                start_sec = None
                end_sec = None
            if fps is not None:
                param_warnings.append(f"Paramètre fps ignoré pour un fichier non vidéo ({mime}).")
        else:
            duration, native_fps = await self._probe_media_info(fpath)
            if duration is not None and start_sec is not None and start_sec >= duration:
                return wrap_tool_output(
                    text=(
                        f"❌ Plage temporelle hors limites : start_time ({start_sec:g}s) "
                        f">= durée du média ({duration:.3f}s)."
                    ),
                    status={
                        "status": "error",
                        "error_code": "time_range_out_of_bounds",
                        "duration_sec": round(duration, 3),
                    },
                )
            if duration is not None and end_sec is not None and end_sec > duration:
                param_warnings.append(
                    f"end_time ({end_sec:g}s) borné à la durée du média ({duration:.3f}s)."
                )
                end_sec = duration
            if is_video:
                max_allowed_fps = (
                    min(native_fps, ECHO_VIDEO_MAX_FPS)
                    if (native_fps is not None and native_fps > 0)
                    else ECHO_VIDEO_MAX_FPS
                )
                requested_fps = float(fps) if fps is not None else ECHO_VIDEO_DEFAULT_FPS
                effective_fps = round(max(ECHO_VIDEO_MIN_FPS, min(requested_fps, max_allowed_fps)), 2)
                fps_clamped = (fps is not None) and (abs(effective_fps - requested_fps) > 1e-3)
                if fps_clamped:
                    param_warnings.append(
                        f"FPS demandé {requested_fps:g} ramené à {effective_fps:g} fps "
                        f"(plage autorisée [{ECHO_VIDEO_MIN_FPS:g}, {max_allowed_fps:g}] fps)."
                    )
            elif fps is not None:
                param_warnings.append("Paramètre fps ignoré pour un flux audio.")

        if mode == "sensory":
            if is_video:
                system_prompt = SYS_EXPLORE_SENSORY.format(filename=safe_name)
            elif mime.startswith("audio/"):
                system_prompt = SYS_EXPLORE_SENSORY_AUDIO.format(filename=safe_name)
            elif mime.startswith("image/"):
                system_prompt = SYS_EXPLORE_SENSORY_IMAGE.format(filename=safe_name)
            else:
                system_prompt = SYS_EXPLORE_SENSORY_DOCUMENT.format(filename=safe_name)
        else:
            system_prompt = SYS_EXPLORER_PROBE

        seg_sem = self._get_segment_semaphore()
        abort_event = asyncio.Event()
        first_error: Optional[str] = None
        segment_results: Dict[int, dict] = {}
        segment_tasks: List[asyncio.Task] = []
        launched_count = 0
        completed_count = 0
        is_multi_segment = False
        prefix_err = "❌ Erreur de l'agent sensoriel" if mode == "sensory" else "❌ Erreur Sonde"
        lang = echo_i18n.resolve_backend_lang(
            user_id=None if uid in ("system", "anonymous") else uid,
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        status_err = (
            echo_i18n.t("echo.tool.explorer.sensory_error", lang)
            if mode == "sensory"
            else echo_i18n.t("echo.tool.explorer.probe_error", lang)
        )

        try:
            init_hb = (
                echo_i18n.t("echo.tool.explorer.sensory_preparing", lang, filename=safe_name)
                if mode == "sensory"
                else echo_i18n.t("echo.tool.explorer.probe_preparing", lang, filename=safe_name)
            )
            await events.status(init_hb, False)

            last_status_msg: Optional[str] = None

            async def _emit_progress(msg: str) -> None:
                nonlocal last_status_msg
                if msg != last_status_msg:
                    last_status_msg = msg
                    await events.status(msg, False)

            def _launch_segment_task(
                cur_idx: int,
                data_marker: str,
                seg_mime: str,
                start_offset_sec: float,
                seg_label: Optional[str],
                seg_prompt: str,
            ) -> asyncio.Task:
                released = False

                def _release_resources() -> None:
                    nonlocal released
                    if released:
                        return
                    released = True
                    if data_marker.startswith("___ECHO_STREAM_MEM___"):
                        release_memory_stream(data_marker)
                    seg_sem.release()

                async def _process_segment() -> None:
                    nonlocal first_error, completed_count
                    try:
                        media_part: Dict[str, Any] = {
                            "inline_data": {"mime_type": seg_mime, "data": data_marker}
                        }
                        if is_video and abs(effective_fps - ECHO_VIDEO_DEFAULT_FPS) > 1e-3:
                            media_part["videoMetadata"] = {"fps": effective_fps}
                        payload = {
                            "contents": [
                                {
                                    "role": "user",
                                    "parts": [
                                        {"text": seg_prompt},
                                        media_part,
                                    ],
                                }
                            ],
                            "generationConfig": get_generation_config("MODEL_APOLLO", override_thinking=ECHO_THINKING_TOOL_SPECIALIST),
                            "systemInstruction": {"parts": [{"text": system_prompt}]},
                        }
                        meta_copy = dict(__metadata__) if isinstance(__metadata__, dict) else __metadata__
                        clean, model_used, reason, err = await self._call_apollo_with_heartbeat(
                            payload=payload,
                            uid=uid,
                            metadata=meta_copy,
                            events=events,
                        )
                        if err:
                            logger.warning(
                                "Échec analyse segment %d (%s, %s) : %s",
                                cur_idx, safe_name, seg_label or "complet", err,
                            )
                            if first_error is None:
                                first_error = err
                            abort_event.set()
                            return
                        segment_results[cur_idx] = {
                            "label": seg_label,
                            "clean": self._shift_timestamps(clean or "", start_offset_sec),
                            "model_used": model_used,
                            "reason": reason,
                        }
                        completed_count += 1
                        if is_multi_segment:
                            await _emit_progress(
                                echo_i18n.t(
                                    "echo.tool.explorer.sensory_segment_progress",
                                    lang,
                                    filename=safe_name,
                                    completed=completed_count,
                                    launched=launched_count,
                                )
                                if mode == "sensory"
                                else echo_i18n.t(
                                    "echo.tool.explorer.probe_segment_progress",
                                    lang,
                                    filename=safe_name,
                                    completed=completed_count,
                                    launched=launched_count,
                                )
                            )
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        logger.warning(
                            "Exception analyse segment %d (%s, %s) : %s",
                            cur_idx, safe_name, seg_label or "complet", exc,
                        )
                        if first_error is None:
                            first_error = str(exc)
                        abort_event.set()
                    finally:
                        _release_resources()

                try:
                    task = asyncio.create_task(_process_segment())
                except BaseException:
                    _release_resources()
                    raise
                task.add_done_callback(lambda _fut: _release_resources())
                return task

            seg_iter = self._iter_in_memory_segments(
                fpath,
                mime,
                start_sec=start_sec,
                end_sec=end_sec,
                effective_fps=effective_fps,
                duration=duration,
            ).__aiter__()
            try:
                while True:
                    acquired = await self._acquire_or_abort(seg_sem, abort_event)
                    if not acquired:
                        break
                    try:
                        data_marker, seg_mime, start_offset_sec, seg_label, has_more = await seg_iter.__anext__()
                    except StopAsyncIteration:
                        seg_sem.release()
                        break
                    except Exception as exc:
                        seg_sem.release()
                        logger.warning(
                            "Échec extraction segment %d (%s) : %s",
                            launched_count, safe_name, exc,
                        )
                        if first_error is None:
                            first_error = str(exc)
                        abort_event.set()
                        break
                    except BaseException:
                        seg_sem.release()
                        raise

                    if abort_event.is_set():
                        if data_marker.startswith("___ECHO_STREAM_MEM___"):
                            release_memory_stream(data_marker)
                        seg_sem.release()
                        break

                    launched_count += 1
                    if has_more or launched_count > 1:
                        is_multi_segment = True

                    if is_multi_segment:
                        await _emit_progress(
                            echo_i18n.t(
                                "echo.tool.explorer.sensory_segment_progress",
                                lang,
                                filename=safe_name,
                                completed=completed_count,
                                launched=launched_count,
                            )
                            if mode == "sensory"
                            else echo_i18n.t(
                                "echo.tool.explorer.probe_segment_progress",
                                lang,
                                filename=safe_name,
                                completed=completed_count,
                                launched=launched_count,
                            )
                        )
                    else:
                        await _emit_progress(
                            echo_i18n.t(
                                "echo.tool.explorer.sensory_analyzing",
                                lang,
                                filename=safe_name,
                            )
                            if mode == "sensory"
                            else echo_i18n.t(
                                "echo.tool.explorer.probe_analyzing",
                                lang,
                                filename=safe_name,
                            )
                        )

                    if seg_label:
                        if is_av:
                            seg_prompt = (
                                f"[CONTEXTE DE SEGMENTATION : {seg_label} du fichier '{safe_name}'. "
                                f"Pour tout horodatage, partir de 00:00:00 au début de cet extrait ; le système recalera automatiquement l'offset.]\n\n"
                                f"{user_prompt}"
                            )
                        else:
                            seg_prompt = (
                                f"[CONTEXTE DE SEGMENTATION : {seg_label} du fichier '{safe_name}'. "
                                f"Se concentrer strictement sur les pages de cet extrait en conservant les repères de pagination.]\n\n"
                                f"{user_prompt}"
                            )
                    else:
                        seg_prompt = user_prompt
                    task = _launch_segment_task(
                        cur_idx=launched_count - 1,
                        data_marker=data_marker,
                        seg_mime=seg_mime,
                        start_offset_sec=start_offset_sec,
                        seg_label=seg_label,
                        seg_prompt=seg_prompt,
                    )
                    segment_tasks.append(task)
                    if not has_more:
                        break

                pending_set = {t for t in segment_tasks if not t.done()}
                if pending_set and not abort_event.is_set():
                    abort_waiter = asyncio.create_task(abort_event.wait())
                    try:
                        _, remaining_set = await asyncio.wait(
                            pending_set | {abort_waiter},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        while not abort_event.is_set() and (remaining_set - {abort_waiter}):
                            _, remaining_set = await asyncio.wait(
                                remaining_set,
                                return_when=asyncio.FIRST_COMPLETED,
                            )
                    finally:
                        if not abort_waiter.done():
                            abort_waiter.cancel()
                        await asyncio.gather(abort_waiter, return_exceptions=True)

                if abort_event.is_set():
                    for t in segment_tasks:
                        if not t.done():
                            t.cancel()
                if segment_tasks:
                    await asyncio.gather(*segment_tasks, return_exceptions=True)
            finally:
                await seg_iter.aclose()
                for t in segment_tasks:
                    if not t.done():
                        t.cancel()
                if segment_tasks:
                    await asyncio.gather(*segment_tasks, return_exceptions=True)

            if first_error:
                await events.status(status_err, True)
                return wrap_tool_output(
                    text=f"{prefix_err} : {first_error}",
                    status={"status": "error", "error_code": "multimodal_analysis_error"},
                )

            segment_outputs: List[Tuple[Optional[str], str]] = []
            last_model_used = "MODEL_APOLLO"
            last_reason = None
            for idx in sorted(segment_results.keys()):
                res = segment_results[idx]
                lbl = res["label"]
                segment_outputs.append((lbl, res["clean"]))
                if res["model_used"]:
                    last_model_used = res["model_used"]
                if res["reason"]:
                    last_reason = res["reason"]

            if not segment_outputs:
                logger.warning(
                    "Aucun segment exploitable pour %s (mime=%s, start=%s, end=%s, launched=%d, completed=%d)",
                    safe_name, mime, start_sec, end_sec, launched_count, completed_count,
                )
                await events.status(
                    echo_i18n.t("echo.tool.explorer.no_usable_segments", lang),
                    True,
                )
                return wrap_tool_output(
                    text="❌ Aucun segment exploitable n'a pu être extrait du fichier.",
                    status={"status": "error", "error_code": "no_segments_extracted"},
                )

            reduce_fallback = False
            seg_icon = "⏱️" if is_av else "📄"
            # Assemblage final (Fast-Path mono-segment / mono-extrait vs Map-Reduce multi-segments)
            if len(segment_outputs) == 1:
                lbl, final_clean = segment_outputs[0]
                if mode == "sensory":
                    final_text = (
                        f"### 👁️ Rapport de Distillation ({safe_name} — {lbl})\n{final_clean}"
                        if lbl
                        else f"### 👁️ Rapport de Distillation ({safe_name})\n{final_clean}"
                    )
                else:
                    final_text = f"#### {seg_icon} {lbl}\n{final_clean}" if lbl else final_clean
            else:
                if mode == "sensory":
                    blocks = [
                        f"#### {seg_icon} {lbl}\n{txt}" if lbl else txt
                        for lbl, txt in segment_outputs
                    ]
                    final_text = (
                        f"### 👁️ Rapport de Distillation ({safe_name} — {len(segment_outputs)} segments)\n\n"
                        + "\n\n---\n\n".join(blocks)
                    )
                else:
                    # Consolidation Map-Reduce pour consult_multimedia_file(mode="probe") : synthèse chirurgicale unifiée répondant à query
                    compiled_notes = "\n\n".join(
                        [f"=== {lbl or f'Segment {i + 1}'} ===\n{txt}" for i, (lbl, txt) in enumerate(segment_outputs)]
                    )
                    seg_scope_note = "(horodatages déjà recalés)" if is_av else "(pagination conservée)"
                    reduce_prompt = (
                        f"Requête d'extraction initiale : {user_prompt}\n\n"
                        f"Voici les relevés extraits segment par segment du fichier '{safe_name}' {seg_scope_note} :\n\n"
                        f"{compiled_notes}\n\n"
                        "Le Modèle DOIT synthétiser et consolider ces relevés en une réponse unique, directe, précise et rigoureuse "
                        "répondant exactement à la requête initiale, en conservant les citations, données et repères temporels ou paginés pertinents."
                    )
                    reduce_payload = {
                        "contents": [{"role": "user", "parts": [{"text": reduce_prompt}]}],
                        "generationConfig": get_generation_config("MODEL_APOLLO", override_thinking=ECHO_THINKING_TOOL_SPECIALIST),
                        "systemInstruction": {"parts": [{"text": SYS_EXPLORER_PROBE}]},
                    }
                    await _emit_progress(
                        echo_i18n.t(
                            "echo.tool.explorer.map_reduce_consolidating",
                            lang,
                            count=len(segment_outputs),
                            filename=safe_name,
                        )
                    )
                    reduce_meta = dict(__metadata__) if isinstance(__metadata__, dict) else __metadata__
                    red_clean, red_model, red_reason, red_err = await self._call_apollo_with_heartbeat(
                        payload=reduce_payload,
                        uid=uid,
                        metadata=reduce_meta,
                        events=events,
                    )
                    if not red_err and red_clean:
                        final_text = red_clean
                        if red_model:
                            last_model_used = red_model
                        if red_reason:
                            last_reason = red_reason
                    else:
                        reduce_fallback = True
                        param_warnings.append(
                            f"Consolidation multi-segments indisponible ({red_err or 'réponse vide'}) ; "
                            "restitution des relevés par segment."
                        )
                        final_text = compiled_notes

            if param_warnings:
                final_text = "> ℹ️ " + " | ".join(param_warnings) + "\n\n" + final_text

            done_msg = (
                echo_i18n.t("echo.tool.explorer.sensory_done", lang)
                if mode == "sensory"
                else echo_i18n.t("echo.tool.explorer.probe_done", lang)
            )
            await events.status(done_msg, True)

            status_meta: Dict[str, Any] = {"status": "success", "segments": len(segment_outputs)}
            if duration is not None:
                status_meta["duration_sec"] = round(duration, 3)
            if is_video:
                status_meta["applied_fps"] = effective_fps
                if native_fps is not None:
                    status_meta["native_fps"] = round(native_fps, 3)
                status_meta["fps_clamped"] = fps_clamped
            if start_sec is not None:
                status_meta["start_time_sec"] = round(start_sec, 3)
            if end_sec is not None:
                status_meta["end_time_sec"] = round(end_sec, 3)
            if reduce_fallback:
                status_meta["reduce_fallback"] = True
            if param_warnings:
                status_meta["warnings"] = param_warnings

            return wrap_tool_output(
                text=final_text,
                model_requested="MODEL_APOLLO",
                model_used=last_model_used,
                status=status_meta,
                reason=last_reason,
            )
        except Exception as e:
            await events.status(status_err, True)
            return wrap_tool_output(
                text=f"{prefix_err} : {str(e)}",
                status={"status": "error", "error_code": "multimodal_exception"},
            )

    @echo_tool(on_demand=False)
    async def consult_multimedia_file(
        self,
        file_id: str,
        query: Optional[str] = None,
        instruction: Optional[str] = None,
        start_time: Optional[str] = None,
        end_time: Optional[str] = None,
        fps: Optional[float] = None,
        __user__: dict = {},
        __metadata__: dict = {},
        __event_emitter__: Any = None,
        __event_call__: Any = None,
    ) -> dict:
        """Extrait de manière ciblée (`query`) ou transcrit/décrit exhaustivement (`instruction` ou défaut) un fichier multimédia (PDF, image, audio, vidéo)."""
        has_query = bool(query and query.strip())
        has_instruction = bool(instruction and instruction.strip())
        if has_query and has_instruction:
            return wrap_tool_output(
                text="❌ Paramètres `query` et `instruction` mutuellement exclusifs. Usage : `consult_multimedia_file(file_id, query=...)` ou `consult_multimedia_file(file_id, instruction=...)`.",
                status={"status": "error", "error_code": "invalid_arguments"},
            )
        if has_query:
            return await self._execute_multimodal_analysis(
                file_id=file_id,
                user_prompt=query.strip(),
                mode="probe",
                start_time=start_time,
                end_time=end_time,
                fps=fps,
                __user__=__user__,
                __metadata__=__metadata__,
                __event_emitter__=__event_emitter__,
                __event_call__=__event_call__,
            )
        user_prompt = instruction.strip() if has_instruction else USR_EXPLORE_SENSORY
        return await self._execute_multimodal_analysis(
            file_id=file_id,
            user_prompt=user_prompt,
            mode="sensory",
            start_time=start_time,
            end_time=end_time,
            fps=fps,
            __user__=__user__,
            __metadata__=__metadata__,
            __event_emitter__=__event_emitter__,
            __event_call__=__event_call__,
        )

    @echo_tool(on_demand=False)
    async def show_image_to_user(
        self,
        target: str,
        workspace: Optional[Literal["main", "plans", "generated", "sandbox", "browserviews"]] = None,
        __user__: dict = {},
        __metadata__: dict = {},
        __event_emitter__: Any = None,
        __event_call__: Any = None,
    ) -> Union[dict, Tuple[HTMLResponse, dict]]:
        """Affiche une image locale (ID Registre, fichier ou workspace) ou distante (URL http/https) dans une Iframe interactive."""
        events = EchoEvents(__event_emitter__, __event_call__)
        uid = __user__.get("id", "anonymous")
        cid = __metadata__.get("chat_id") if __metadata__ else None
        lang = echo_i18n.resolve_backend_lang(
            user_id=None if uid in ("system", "anonymous") else uid,
            meta_vars=(__metadata__ or {}).get("variables"),
        )
        is_url = target.lower().startswith(("http://", "https://"))

        # Sécurité anti-chemins absolus
        if not is_url and (target.startswith("/") or (len(target) > 1 and target[1] == ":")):
            return wrap_tool_output(
                text="❌ Sécurité : Accès restreint.",
                status={"status": "error", "error_code": "security_restricted"},
            )

        try:
            max_bytes = int(self.valves.MAX_MULTIMODAL_SIZE_KB) * 1024
            if is_url:
                await events.status(
                    echo_i18n.t("echo.tool.explorer.fetching_remote_image", lang)
                )
            loaded = await load_image_as_base64(
                target=target,
                user_id=uid,
                chat_id=cid,
                workspace=workspace,
                max_bytes=max_bytes,
            )
            if loaded.get("ok"):
                fname = loaded["filename"]
                mime = loaded["mime"]
                b64 = loaded["b64"]
                data_uri = f"data:{mime};base64,{b64}"
                if cid:
                    try:
                        raw_bytes = base64.b64decode(b64)
                        viewer_src = save_embed_binary_asset(uid, cid, raw_bytes, mime, fname)
                    except Exception:
                        viewer_src = data_uri
                else:
                    viewer_src = data_uri
                if is_url:
                    title = echo_i18n.t(
                        "echo.tool.explorer.remote_image_title",
                        lang,
                        filename=fname,
                    )
                    await events.status(
                        echo_i18n.t(
                            "echo.tool.explorer.remote_image_embedded", lang
                        ),
                        done=True,
                    )
                    return (
                        EchoUI.image_viewer(
                            viewer_src,
                            title=title,
                            filename=fname,
                            is_remote_fallback=False,
                            lang=lang,
                        ),
                        wrap_tool_output(
                            text=(
                                f"✅ Image distante `{fname}` ({mime}) vérifiée et rendue dans l'Iframe de la "
                                "réponse destinée à L'Utilisateur. L'affichage visuel étant déjà assuré par Le "
                                "Système, il est ABSOLUMENT INTERDIT pour Le Modèle d'émettre une balise Markdown "
                                "`![...](...)` ou un lien d'image redondant dans sa réponse."
                            ),
                            status={"status": "success", "filename": fname, "mime": mime},
                        ),
                    )
                title = echo_i18n.t(
                    "echo.tool.explorer.personal_space_title",
                    lang,
                    filename=fname,
                )
                await events.status(
                    echo_i18n.t("echo.tool.explorer.image_displayed", lang),
                    done=True,
                )
                return (
                    EchoUI.image_viewer(
                        viewer_src,
                        title=title,
                        filename=fname,
                        is_remote_fallback=False,
                        lang=lang,
                    ),
                    wrap_tool_output(
                        text=(
                            f"✅ Image locale `{fname}` ({mime}, titre : `{title}`) rendue dans l'Iframe de la "
                            "réponse destinée à L'Utilisateur. L'affichage visuel étant déjà assuré par Le "
                            "Système, il est ABSOLUMENT INTERDIT pour Le Modèle d'émettre une balise Markdown "
                            "`![...](...)` ou un lien d'image redondant dans sa réponse."
                        ),
                        status={"status": "success", "filename": fname, "mime": mime},
                    ),
                )

            err_code = loaded.get("error_code", "")
            if err_code == "ssrf_blocked":
                await events.status(
                    echo_i18n.t("echo.tool.explorer.url_ssrf_blocked", lang),
                    done=True,
                )
                return wrap_tool_output(
                    text=(
                        "❌ Sécurité SSRF : L'accès aux adresses locales, privées ou internes "
                        "est strictement interdit."
                    ),
                    status={"status": "error", "error_code": "ssrf_blocked"},
                )
            if err_code == "too_large":
                await events.status(
                    echo_i18n.t("echo.tool.explorer.image_too_large", lang),
                    done=True,
                )
                return wrap_tool_output(
                    text=f"❌ L'image dépasse la limite autorisée ({self.valves.MAX_MULTIMODAL_SIZE_KB} Ko).",
                    status={"status": "error", "error_code": "too_large"},
                )
            if err_code == "invalid_mime" and is_url:
                content_type = loaded.get("content_type", "")
                await events.status(
                    echo_i18n.t("echo.tool.explorer.invalid_image_url", lang),
                    done=True,
                )
                return wrap_tool_output(
                    text=(
                        f"❌ Ressource distante rejetée : type MIME détecté `{content_type or 'inconnu'}` "
                        "invalide (image requise). Il est ABSOLUMENT INTERDIT pour Le Modèle d'injecter "
                        "cette URL dans la réponse destinée à L'Utilisateur."
                    ),
                    status={"status": "error", "error_code": "invalid_mime"},
                )
            if err_code == "http_404":
                await events.status(
                    echo_i18n.t("echo.tool.explorer.image_404", lang), done=True
                )
                return wrap_tool_output(
                    text=(
                        "❌ Ressource distante introuvable (HTTP 404). Lien mort : il est ABSOLUMENT "
                        "INTERDIT pour Le Modèle d'injecter cette URL dans la réponse destinée à "
                        "L'Utilisateur."
                    ),
                    status={"status": "error", "error_code": "http_404"},
                )
            if loaded.get("remote_fallback"):
                fname = loaded.get("filename") or "image_distante.png"
                title = echo_i18n.t(
                    "echo.tool.explorer.remote_image_title", lang, filename=fname
                )
                http_status = loaded.get("http_status")
                if http_status:
                    await events.status(
                        echo_i18n.t(
                            "echo.tool.explorer.remote_restricted_iframe",
                            lang,
                            status=http_status,
                        ),
                        done=True,
                    )
                    msg_txt = (
                        f"⚠️ Requête serveur filtrée par l'hôte distant (HTTP {http_status}) : "
                        f"l'image `{fname}` est montée en lien direct dans l'Iframe du navigateur de "
                        "L'Utilisateur. L'affichage visuel étant pris en charge par Le Système, il est "
                        "ABSOLUMENT INTERDIT pour Le Modèle d'émettre une balise Markdown `![...](...)` "
                        "redondante dans sa réponse."
                    )
                else:
                    await events.status(
                        echo_i18n.t(
                            "echo.tool.explorer.remote_timeout_iframe", lang
                        ),
                        done=True,
                    )
                    msg_txt = (
                        f"⚠️ Délai de téléchargement serveur expiré : l'image `{fname}` est montée en "
                        "lien direct dans l'Iframe du navigateur de L'Utilisateur. L'affichage visuel "
                        "étant pris en charge par Le Système, il est ABSOLUMENT INTERDIT pour Le Modèle "
                        "d'émettre une balise Markdown `![...](...)` redondante dans sa réponse."
                    )
                return (
                    EchoUI.image_viewer(
                        target,
                        title=title,
                        filename=fname,
                        is_remote_fallback=True,
                        lang=lang,
                    ),
                    wrap_tool_output(
                        text=msg_txt,
                        status={"status": "warning"},
                    ),
                )
            return wrap_tool_output(
                text=f"❌ {loaded.get('error', 'Ressource image introuvable.')}",
                status={"status": "error", "error_code": err_code or "image_not_found"},
            )

        except Exception as e:
            return wrap_tool_output(
                text=f"❌ Échec affichage : {str(e)}",
                status={"status": "error", "error_code": "image_display_error"},
            )

    @echo_tool(on_demand=True)
    async def get_file_metadata(
        self,
        file_id: str,
        __user__: dict = {},
        __metadata__: dict = {},
        __event_emitter__: Any = None,
    ) -> dict:
        """Récupère les métadonnées d'un fichier de l'Espace Personnel (taille, MIME, et durée/FPS natif pour audio et vidéo)."""
        uid = __user__.get("id", "anonymous")
        cid = __metadata__.get("chat_id") if __metadata__ else None
        fpath = self._resolve_extended_file_path(uid, cid, file_id)
        if not fpath:
            return wrap_tool_output(
                text="❌ Fichier introuvable.",
                status={"status": "error", "error_code": "file_not_found"},
            )
        stat = os.stat(fpath)
        mime, _ = get_gemini_mime(fpath)
        fname = extract_clean_filename(fpath)
        text_lines = [
            f"📊 **{fname}**",
            f"Taille: {stat.st_size} octets",
            f"Type: {mime}",
        ]
        status_payload: Dict[str, Any] = {
            "status": "success",
            "filename": fname,
            "size_bytes": stat.st_size,
            "mime": mime,
        }
        if mime.startswith(("audio/", "video/")):
            duration, native_fps = await self._probe_media_info(fpath)
            if duration is not None:
                duration_hms = self._format_hms(duration, include_ms=True)
                text_lines.append(f"Durée: {duration_hms} ({duration:.3f}s)")
                status_payload["duration_sec"] = round(duration, 3)
                status_payload["duration_hms"] = duration_hms
            if native_fps is not None and mime.startswith("video/"):
                max_sampling_fps = round(min(native_fps, ECHO_VIDEO_MAX_FPS), 3)
                text_lines.append(
                    f"FPS natif: {native_fps:.3f} (échantillonnage max autorisé: {max_sampling_fps:g} fps)"
                )
                status_payload["native_fps"] = round(native_fps, 3)
                status_payload["max_sampling_fps"] = max_sampling_fps
        return wrap_tool_output(
            text="\n".join(text_lines),
            status=status_payload,
        )

    @echo_tool(on_demand=True)
    async def calculate_file_hashes(
        self,
        file_ids: List[str],
        algorithm: Literal["sha256", "md5", "sha1", "sha512", "blake2b", "crc32"] = "sha256",
        __user__: dict = {},
        __metadata__: dict = {},
        __event_emitter__: Any = None,
    ) -> dict:
        """Calcule les empreintes cryptographiques (SHA256, MD5, etc.) d'une liste de fichiers."""
        import zlib
        uid = __user__.get("id", "anonymous")
        cid = __metadata__.get("chat_id") if __metadata__ else None
        res = []
        for fid in file_ids:
            p = self._resolve_extended_file_path(uid, cid, fid)
            if p:
                clean_n = extract_clean_filename(p)
                if algorithm == "crc32":
                    crc = 0
                    with open(p, "rb") as f:
                        for chunk in iter(lambda: f.read(65536), b""):
                            crc = zlib.crc32(chunk, crc)
                    res.append(f"{clean_n} ({algorithm.upper()}): {crc & 0xFFFFFFFF:08x}")
                else:
                    h = hashlib.new(algorithm)
                    with open(p, "rb") as f:
                        for chunk in iter(lambda: f.read(65536), b""):
                            h.update(chunk)
                    res.append(f"{clean_n} ({algorithm.upper()}): {h.hexdigest()}")
        if not res:
            return wrap_tool_output(
                text="❌ Aucun fichier valide trouvé pour le calcul d'empreinte.",
                status={"status": "error", "error_code": "files_not_found"},
            )
        return wrap_tool_output(
            text="\n".join(res),
            status={"status": "success", "algorithm": algorithm, "count": len(res)},
        )
