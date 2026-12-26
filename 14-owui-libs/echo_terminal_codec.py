# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
title: ECHO Terminal Codec
author: Wilfried BARNAVON
version: 6.68.28.1
description: Codec SSOT de normalisation PTY, détection/wrappers de shell et nettoyage de sortie.
"""
# Règle : Conserver uniquement les 5 dernières versions dans l'historique.
# Historique des versions :
# 6.68.28.1: Ajout du helper SSOT strip_exec_sentinels() agnostique de profil pour purger les sentinelles exec internes lors des appels read.
# 6.44.5.1: Lookbehind (?<!echo ) sur la sentinelle CMD pour ignorer les titres OSC ConPTY et purge des OSC tronqués en fin de tranche.
# 6.44.4.1: Préservation des sauts de ligne ConPTY (\x1b[row;1H/E/B) dans strip_ansi_and_cr et durcissement de _clean_cmd_output contre les prompts/sentinelles collés.
# 6.44.1.1: Création du codec terminal PTY SSOT (signaux, ANSI/CR, \r universel, profils auto/posix/cmd/powershell/raw).

import re
from typing import Any, Dict, List, Optional, Tuple


TERMINAL_SIGNAL_MAP: Dict[str, str] = {
    "ctrl_a": "\x01",
    "ctrl_c": "\x03",
    "ctrl_d": "\x04",
    "ctrl_e": "\x05",
    "ctrl_l": "\x0c",
    "ctrl_r": "\x12",
    "ctrl_u": "\x15",
    "ctrl_z": "\x1a",
    "enter": "\r",
    "tab": "\t",
    "shift_tab": "\x1b[Z",
    "esc": "\x1b",
    "backspace": "\x7f",
    "up": "\x1b[A",
    "down": "\x1b[B",
    "right": "\x1b[C",
    "left": "\x1b[D",
    "home": "\x1b[H",
    "end": "\x1b[F",
    "page_up": "\x1b[5~",
    "page_down": "\x1b[6~",
    "delete": "\x1b[3~",
    "insert": "\x1b[2~",
}

SSH_SHELL_PROFILES: Tuple[str, ...] = (
    "auto",
    "posix",
    "cmd",
    "powershell",
    "raw",
)
SSH_SHELL_CONCRETE_PROFILES: Tuple[str, ...] = (
    "posix",
    "cmd",
    "powershell",
    "raw",
)
SSH_SHELL_DEFAULT: str = "auto"

ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\|$)|\[[0-?]*[ -/]*[@-~]|[@-_])"
)

_PS_BANNER_RE = re.compile(
    r"\bWindows PowerShell\b|\bPowerShell\s+\d+",
    re.IGNORECASE,
)
_PS_PROMPT_RE = re.compile(r"^PS\s+(?:[A-Za-z]:\\|/|~)[^\r\n>]*>\s*$")
_CMD_PROMPT_RE = re.compile(r"^(?:[^\r\n]*\s)?[A-Za-z]:\\[^\r\n>]*>\s*$")
_POSIX_HINT_RE = re.compile(
    r"\b(?:Linux|Ubuntu|Debian|Darwin|FreeBSD|Alpine)\b"
    r"|Last login:|Welcome to "
)
_POSIX_PROMPT_DOLLAR_RE = re.compile(
    r"(?:^|[\s~:/\]\)\w-])(?:\$|%|➜)\s*$"
)
_POSIX_PROMPT_HASH_RE = re.compile(
    r"(?:(?:^|\s|root[^\r\n]*|@[^\r\n]*|:~[^\r\n]*|/[^\r\n]*|\])\s*#"
    r"|(?:ba|z|da|a)?sh(?:-[\d.]+)?#)\s*$"
)

_WIN_TRAILING_SENTINEL_RE = re.compile(
    r"(?:\s*PS\s+[^\r\n>]*>\s*(?:>\s*)?)?(?:>\s*)?"
    r"(?:\$__echo_ec\s*=\s*0;\s*\$global:LASTEXITCODE\s*=\s*0"
    r"|if\s*\(\$LASTEXITCODE\s*-is\s*\[int\]).*$"
)
_WIN_TRAILING_OSC_RE = re.compile(
    r"(?:\s*PS\s+[^\r\n>]*>\s*(?:>\s*)?)?(?:>\s*)?"
    r"[^\r\n]*(?:777;echo_done;|echo_done;).*$"
)
_RAW_OSC_SENTINEL_LINE_RE = re.compile(
    r"(?m)^\x1b\]777;echo_done;[0-9a-f]{8};-?\d+\x07\r?\n"
)
_READ_PS_OSC_SENTINEL_RE = re.compile(
    r"(?:\s*PS\s+[^\r\n>]*>\s*(?:>\s*)?)?(?:>\s*)?"
    r"(?:\[Console\]::Out\.Write\([^\r\n]*|(?:[^\s]*777;echo_done;|[^\s]*echo_done;[0-9a-f]{8};)).*$"
)
_READ_POSIX_SENTINEL_RE = re.compile(r"^\s*(?:>\s*)?\};\s*__echo_rc=\$\?;.*$")
_READ_CMD_SENTINEL_RE = re.compile(
    r"(?:\s*(?:[^\s@<>]+@[^\s@<>]+\s+)?[A-Za-z]:\\[^\r\n>]*>\s*)?"
    r"(?:(?:call|echo)\s+)*__ECHO_DONE_[0-9a-f]{8}_.*$"
)
_CONPTY_LINE_BREAK_RE = re.compile(r"\x1b\[(?:\d+;1[Hf]|\d*E|\d*B)")
_CMD_SOLO_PROMPT_RE = re.compile(
    r"^(?:[^\s@<>]+@[^\s@<>]+\s+)?[A-Za-z]:\\[^\r\n>]*>\s*$"
)
_CMD_INLINE_TRAILING_PROMPT_RE = re.compile(
    r"\s+(?:[^\s@<>]+@[^\s@<>]+\s+)?[A-Za-z]:\\[^\r\n>]*>\s*$"
)
_RAW_ECHO_PROMPT_RE = re.compile(r"^[^\r\n]{1,64}[$#>%➜]\s*(.+)$")
_RAW_TRAILING_PROMPT_RE = re.compile(
    r"^(?!.*<)(?:[^\r\n]{0,80}[A-Za-z0-9_.\-:/\\()\[\]@~ ]+[$#>%➜]"
    r"|[$#>%➜])\s*$"
)


def normalize_shell_profile(
    value: Any,
    *,
    allow_auto: bool = True,
    default: str = "auto",
) -> str:
    """Normalise un identifiant de profil shell selon la liste autorisée."""
    allowed = SSH_SHELL_PROFILES if allow_auto else SSH_SHELL_CONCRETE_PROFILES
    if allow_auto:
        resolved_default = default if default in allowed else SSH_SHELL_DEFAULT
    elif default == "":
        resolved_default = ""
    elif default in allowed:
        resolved_default = default
    else:
        resolved_default = "posix"

    val = str(value).strip().lower() if value is not None else ""
    if val in allowed:
        return val
    return resolved_default


def strip_ansi_and_cr(raw_text: str) -> str:
    """Retire les séquences ANSI (CSI/OSC) et résout les \\r sans \\r\\n."""
    if not raw_text:
        return ""
    with_conpty_breaks = _CONPTY_LINE_BREAK_RE.sub("\n", raw_text)
    cleaned = ANSI_ESCAPE_RE.sub("", with_conpty_breaks).replace("\r\n", "\n")
    resolved_lines: List[str] = []
    for line in cleaned.split("\n"):
        if "\r" in line:
            parts = line.split("\r")
            non_empty = [p for p in parts if p != ""]
            if parts[-1] != "":
                resolved_lines.append(parts[-1])
            elif non_empty:
                resolved_lines.append(non_empty[-1])
            else:
                resolved_lines.append("")
        else:
            resolved_lines.append(line)
    return "\n".join(resolved_lines)


def normalize_pty_input(
    text: str,
    append_newline: bool = True,
    eol: str = "\r",
) -> str:
    """Normalise la fin de ligne d'une saisie envoyée dans un PTY."""
    if not append_newline:
        return text
    if text.endswith("\r\n"):
        return text[:-2] + eol
    if text.endswith("\n") or text.endswith("\r"):
        return text[:-1] + eol
    return text + eol


def _extract_last_non_empty_line(text: str) -> str:
    """Retourne la dernière ligne non vide d'un texte déjà nettoyé."""
    for ln in reversed(text.splitlines()):
        if ln.strip():
            return ln
    return ""


def detect_shell_profile(
    initial_buffer_text: str,
    server_banner: str = "",
) -> str:
    """Détecte le profil shell concret depuis la bannière et le prompt."""
    clean_buf = strip_ansi_and_cr(initial_buffer_text or "")
    clean_banner = strip_ansi_and_cr(server_banner or "")
    combined = "\n".join(
        part for part in (clean_banner, clean_buf) if part.strip()
    ).strip()
    if not combined:
        return "posix"

    last_line = (
        _extract_last_non_empty_line(clean_buf)
        or _extract_last_non_empty_line(clean_banner)
    ).strip()

    if _PS_BANNER_RE.search(combined) or (
        last_line and _PS_PROMPT_RE.match(last_line)
    ):
        return "powershell"

    if "Microsoft Windows [" in combined or (
        last_line
        and _CMD_PROMPT_RE.match(last_line)
        and not _PS_PROMPT_RE.match(last_line)
    ):
        return "cmd"

    if _POSIX_HINT_RE.search(combined) or (
        last_line
        and not _PS_PROMPT_RE.match(last_line)
        and not _CMD_PROMPT_RE.match(last_line)
        and (
            _POSIX_PROMPT_DOLLAR_RE.search(last_line)
            or _POSIX_PROMPT_HASH_RE.search(last_line)
        )
    ):
        return "posix"

    return "raw"


def build_exec_payload(
    clean_cmd: str,
    token: str,
    shell_profile: str,
    *,
    eol: str = "\r",
) -> Tuple[str, Optional[re.Pattern]]:
    """Construit le payload d'exécution bornée et sa regex de sentinelle."""
    prof = normalize_shell_profile(
        shell_profile, allow_auto=False, default="posix"
    )

    if prof == "powershell":
        sentinel_line = (
            "if ($LASTEXITCODE -is [int] -and $LASTEXITCODE -ne 0) "
            "{ $__echo_ec = $LASTEXITCODE } "
            "elseif (-not $?) { $__echo_ec = 1 } else { $__echo_ec = 0 }; "
            '[Console]::Out.Write('
            f'"`n$([char]27)]777;echo_done;{token};$__echo_ec$([char]7)`n")'
        )
        ps_cmd = clean_cmd.replace("\r\n", "\n").replace("\n", eol)
        trailing = (eol + eol) if eol in ps_cmd else eol
        wrapped = (
            f"$__echo_ec = 0; $global:LASTEXITCODE = 0{eol}"
            f"{ps_cmd}{trailing}{sentinel_line}{eol}"
        )
        marker_re = re.compile(rf"\x1b\]777;echo_done;{token};(-?\d+)\x07")
        return wrapped, marker_re

    if prof == "cmd":
        cmd_body = clean_cmd.replace("\r\n", "\n").replace("\n", eol)
        wrapped = (
            f"{cmd_body}{eol}echo __ECHO_DONE_{token}_%ERRORLEVEL%__{eol}"
        )
        marker_re = re.compile(rf"(?<!echo )__ECHO_DONE_{token}_(-?\d+)__")
        return wrapped, marker_re

    if prof == "raw":
        raw_body = clean_cmd.replace("\r\n", "\n").replace("\n", eol)
        wrapped = f"{raw_body}{eol}"
        return wrapped, None

    wrapped = (
        f"{{\n{clean_cmd}\n}}; __echo_rc=$?; "
        f"printf '\\033]777;echo_done;{token};%d\\007' $__echo_rc{eol}"
    )
    marker_re = re.compile(
        rf"(?:\x1b\]777;echo_done;{token};(-?\d+)\x07"
        rf"|__ECHO_DONE_{token}_(-?\d+)__)"
    )
    return wrapped, marker_re


def _strip_cmd_echo(
    lines: List[str],
    cmd_lines: List[str],
    *,
    allow_ps2: bool = False,
) -> int:
    """Consomme en tête les lignes d'écho correspondant à la commande."""
    idx = 0
    cmd_idx = 0
    while idx < len(lines) and cmd_idx < len(cmd_lines):
        cur_ln = lines[idx].strip()
        if allow_ps2:
            cur_no_ps2 = (
                cur_ln[3:].strip() if cur_ln.startswith(">> ") else cur_ln
            )
        else:
            cur_no_ps2 = (
                cur_ln[2:].strip() if cur_ln.startswith("> ") else cur_ln
            )
        cur_after_gt = (
            cur_ln.split(">", 1)[-1].strip() if ">" in cur_ln else cur_ln
        )
        target_cmd = cmd_lines[cmd_idx]
        if (
            cur_ln == target_cmd
            or cur_no_ps2 == target_cmd
            or cur_after_gt == target_cmd
        ):
            idx += 1
            cmd_idx += 1
        else:
            break
    return idx


def _trim_empty_edges(lines: List[str]) -> List[str]:
    """Supprime les lignes vides en début et fin de liste."""
    while lines and lines[0] == "":
        lines.pop(0)
    while lines and lines[-1] == "":
        lines.pop()
    return lines


def _clean_powershell_output(
    lines: List[str],
    cmd_lines: List[str],
    token: str,
) -> str:
    """Nettoie une sortie capturée sur profil PowerShell."""
    osc_needle = f"echo_done;{token};"
    idx = 0
    if idx < len(lines):
        first_stripped = lines[idx].strip()
        if (
            "$__echo_ec = 0" in first_stripped
            or "$global:LASTEXITCODE = 0" in first_stripped
        ):
            idx += 1
    idx += _strip_cmd_echo(lines[idx:], cmd_lines, allow_ps2=True)

    filtered: List[str] = []
    for ln in lines[idx:]:
        stripped_ln = ln.strip()
        if stripped_ln == ">>":
            continue
        if (
            "$__echo_ec = 0; $global:LASTEXITCODE = 0" in ln
            or "if ($LASTEXITCODE -is [int]" in ln
        ):
            prefix = _WIN_TRAILING_SENTINEL_RE.sub("", ln).rstrip()
            if prefix:
                filtered.append(prefix)
            continue
        if osc_needle in ln or "777;echo_done;" in ln:
            prefix = _WIN_TRAILING_OSC_RE.sub("", ln).rstrip()
            if prefix:
                filtered.append(prefix)
            continue
        filtered.append(ln)

    while filtered and (
        filtered[-1] == ""
        or re.fullmatch(
            r"(?:PS\s+[^\r\n>]*>\s*(?:>\s*)?|>>\s*)",
            filtered[-1],
        )
    ):
        filtered.pop()
    if filtered:
        filtered[-1] = re.sub(
            r"\s*PS\s+[A-Za-z]:\\[^\r\n>]*>\s*(?:>\s*)?$",
            "",
            filtered[-1],
        ).rstrip()
    return "\n".join(_trim_empty_edges(filtered))


def _clean_cmd_output(
    lines: List[str],
    cmd_lines: List[str],
    token: str,
) -> str:
    """Nettoie une sortie capturée sur profil cmd.exe."""
    win_needle = f"__ECHO_DONE_{token}_"
    echo_needle = f"echo {win_needle}"
    sentinel_suffix_re = re.compile(
        rf"(?:\s*(?:[^\s@<>]+@[^\s@<>]+\s+)?[A-Za-z]:\\[^\r\n>]*>\s*)?"
        rf"(?:echo\s+)?{re.escape(win_needle)}.*$"
    )
    idx = _strip_cmd_echo(lines, cmd_lines, allow_ps2=False)

    filtered: List[str] = []
    for ln in lines[idx:]:
        if echo_needle in ln or win_needle in ln:
            prefix = sentinel_suffix_re.sub("", ln).rstrip()
            if prefix:
                filtered.append(prefix)
            continue
        filtered.append(ln)

    while filtered and (
        filtered[-1].strip() == ""
        or _CMD_SOLO_PROMPT_RE.fullmatch(filtered[-1].strip())
    ):
        filtered.pop()
    if filtered:
        stripped_tail = _CMD_INLINE_TRAILING_PROMPT_RE.sub(
            "", filtered[-1]
        ).rstrip()
        if stripped_tail:
            filtered[-1] = stripped_tail
        else:
            filtered.pop()
    return "\n".join(_trim_empty_edges(filtered))


def _clean_raw_output(lines: List[str], cmd_lines: List[str]) -> str:
    """Nettoie une sortie capturée sur profil raw."""
    idx = 0
    cmd_idx = 0
    while idx < len(lines) and cmd_idx < len(cmd_lines):
        cur_ln = lines[idx].strip()
        m_prompt = _RAW_ECHO_PROMPT_RE.match(cur_ln)
        cur_after_prompt = m_prompt.group(1).strip() if m_prompt else cur_ln
        target_cmd = cmd_lines[cmd_idx]
        if cur_ln == target_cmd or cur_after_prompt == target_cmd:
            idx += 1
            cmd_idx += 1
        else:
            break

    filtered = _trim_empty_edges(list(lines[idx:]))
    if filtered and _RAW_TRAILING_PROMPT_RE.fullmatch(filtered[-1].strip()):
        filtered.pop()
        _trim_empty_edges(filtered)
    return "\n".join(filtered)


def _clean_posix_output(
    lines: List[str],
    cmd_lines: List[str],
    token: str,
) -> str:
    """Nettoie une sortie capturée sur profil POSIX."""
    osc_needle = f"echo_done;{token};"
    win_needle = f"__ECHO_DONE_{token}_"
    idx = 0
    if idx < len(lines):
        first_stripped = lines[idx].strip()
        if first_stripped == "{" or re.match(
            r"^.*(?:\$|#|>) \{\s*$", lines[idx]
        ):
            idx += 1
    idx += _strip_cmd_echo(lines[idx:], cmd_lines, allow_ps2=False)

    filtered: List[str] = []
    for ln in lines[idx:]:
        if osc_needle in ln or win_needle in ln:
            continue
        stripped_ln = ln.strip()
        if (
            stripped_ln.startswith("}; __echo_rc=$?;")
            or stripped_ln.startswith("> }; __echo_rc=$?;")
        ):
            continue
        filtered.append(ln)
    return "\n".join(_trim_empty_edges(filtered))


def clean_exec_output(
    raw_slice_text: str,
    marker_start: Optional[int],
    clean_cmd: str,
    token: str,
    shell_profile: str = "posix",
) -> str:
    """Nettoie la sortie capturée avant la sentinelle selon le profil shell."""
    prof = normalize_shell_profile(
        shell_profile, allow_auto=False, default="posix"
    )
    raw_before = (
        raw_slice_text[:marker_start]
        if marker_start is not None
        else raw_slice_text
    )
    cleaned = strip_ansi_and_cr(raw_before)
    if not cleaned:
        return ""

    lines = cleaned.splitlines()
    cmd_lines = [ln.strip() for ln in clean_cmd.splitlines() if ln.strip()]

    if prof == "powershell":
        return _clean_powershell_output(lines, cmd_lines, token)
    if prof == "cmd":
        return _clean_cmd_output(lines, cmd_lines, token)
    if prof == "raw":
        return _clean_raw_output(lines, cmd_lines)
    return _clean_posix_output(lines, cmd_lines, token)


def strip_exec_sentinels(raw_text: str) -> str:
    """Purge les sentinelles exec internes (PowerShell/POSIX/CMD) sans altérer les vraies sorties ni les lignes vides."""
    if not raw_text:
        return ""
    # Supprime les lignes OSC 777 brutes avant strip_ansi_and_cr pour éviter la ligne vide fantôme résiduelle.
    normalized = strip_ansi_and_cr(_RAW_OSC_SENTINEL_LINE_RE.sub("", raw_text))
    if not normalized:
        return ""
    kept: List[str] = []
    for raw_ln in normalized.splitlines():
        ln = raw_ln
        orig_stripped = ln.strip()
        mutated = False
        if "$__echo_ec = 0; $global:LASTEXITCODE = 0" in ln or "if ($LASTEXITCODE -is [int]" in ln:
            ln2 = _WIN_TRAILING_SENTINEL_RE.sub("", ln).rstrip()
            if ln2 != ln.rstrip():
                ln = ln2
                mutated = True
        if "777;echo_done;" in ln or "echo_done;" in ln:
            ln2 = _READ_PS_OSC_SENTINEL_RE.sub("", ln).rstrip()
            if ln2 != ln.rstrip():
                ln = ln2
                mutated = True
        if "}; __echo_rc=$?;" in ln and _READ_POSIX_SENTINEL_RE.match(ln):
            continue
        if "__ECHO_DONE_" in ln:
            ln2 = _READ_CMD_SENTINEL_RE.sub("", ln).rstrip()
            if ln2 != ln.rstrip():
                ln = ln2
                mutated = True
        if mutated and orig_stripped and not ln.strip():
            continue
        kept.append(ln)
    return "\n".join(kept)


def looks_like_prompt_tail(cleaned_text: str) -> bool:
    """Indique si la dernière ligne non vide ressemble à un prompt."""
    last_line = _extract_last_non_empty_line(cleaned_text).strip()
    if not last_line:
        return False
    if _PS_PROMPT_RE.match(last_line) or _CMD_PROMPT_RE.match(last_line):
        return True
    if "<" in last_line and last_line.endswith(">"):
        return False
    return bool(re.search(r"(?:\$|#|%|➜|>)\s*$", last_line))
