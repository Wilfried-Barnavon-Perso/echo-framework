# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""Tests unitaires des scripts d'installation/exploitation, documentation, guides et scellement."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
import yaml
import pathlib
import sys
from html.parser import HTMLParser

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = ROOT / "14-owui-libs"

if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))

from _test_isolation import ModuleIsolationGuard  # noqa: E402
from echo_tool_guides import EchoToolGuidesManager  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


_GIT_BASH_WIN = Path(r"C:\Program Files\Git\bin\bash.exe")


if os.name == "nt" and _GIT_BASH_WIN.is_file():
    BASH_EXE: str | None = str(_GIT_BASH_WIN)
else:
    BASH_EXE = shutil.which("bash")


def _to_shell_path(p: Path) -> str:
    """Convertit un chemin en POSIX MSYS sous Windows Git Bash, sinon POSIX natif."""
    resolved = p.resolve().as_posix()
    if os.name == "nt" and len(resolved) >= 2 and resolved[1] == ":":
        return f"/{resolved[0].lower()}{resolved[2:]}"
    return resolved


def _run_bash(script: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    assert BASH_EXE is not None
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        [BASH_EXE, "-c", script],
        cwd=REPO_ROOT,
        env=env,
        text=True,
        encoding="utf-8",
        capture_output=True,
    )


def _extract_bash_function(file_path: Path, func_name: str) -> str:
    content = file_path.read_text(encoding="utf-8")
    pattern = re.compile(rf"(?ms)^{re.escape(func_name)}\(\)\s*\{{.*?\n\}}")
    match = pattern.search(content)
    assert match is not None, f"Fonction '{func_name}' introuvable dans {file_path}"
    return match.group(0)


class TestLinuxWsl2Scripts(unittest.TestCase):
    @unittest.skipUnless(BASH_EXE, "bash unavailable")
    def test_echo_globals_port_domain_compose_and_origins(self) -> None:
        globals_posix = _to_shell_path(REPO_ROOT / "00-echo-scripts" / "echo-globals.sh")
        stack_posix = _to_shell_path(REPO_ROOT / "01-config" / "stack-echo.yml")
        bw_posix = _to_shell_path(REPO_ROOT / "01-config" / "bunkerweb-stack.yml")

        # 1. detect_echo_webui_port sur le vrai stack-echo.yml (avec PATH courant ET yq masqué)
        script_port = f"""
set -euo pipefail
source "{globals_posix}"
p1=$(detect_echo_webui_port "{stack_posix}")
printf 'p1=%s\\n' "$p1"
yq() {{ return 127; }}
p2=$(detect_echo_webui_port "{stack_posix}")
printf 'p2=%s\\n' "$p2"
"""
        res = _run_bash(script_port)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("p1=3000\n", res.stdout)
        self.assertIn("p2=3000\n", res.stdout)

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)

            # 2. detect_echo_webui_port sur compose synthétique multi-services
            synth_compose = tmp / "synth-stack.yml"
            synth_compose.write_text(
                "services:\n"
                "  other-service:\n"
                "    image: nginx:alpine\n"
                "    ports:\n"
                '      - "9999:80"\n'
                "  echo-webui:\n"
                "    image: echo-webui:latest\n"
                "    ports:\n"
                '      - "3005:8080"\n',
                encoding="utf-8",
                newline="\n",
            )
            synth_posix = _to_shell_path(synth_compose)
            res = _run_bash(
                f"""
set -euo pipefail
source "{globals_posix}"
p_norm=$(detect_echo_webui_port "{synth_posix}")
yq() {{ return 127; }}
p_awk=$(detect_echo_webui_port "{synth_posix}")
printf 'p_norm=%s\\np_awk=%s\\n' "$p_norm" "$p_awk"
"""
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("p_norm=3005\n", res.stdout)
            self.assertIn("p_awk=3005\n", res.stdout)

            # 3. has_active_echo_domain
            env_empty = tmp / "empty.env"
            env_empty.write_text("", encoding="utf-8", newline="\n")
            env_blank = tmp / "blank.env"
            env_blank.write_text("ECHO_DOMAIN=\n", encoding="utf-8", newline="\n")
            env_quoted_empty = tmp / "quoted_empty.env"
            env_quoted_empty.write_text('ECHO_DOMAIN=""\n', encoding="utf-8", newline="\n")
            env_spaces = tmp / "spaces.env"
            env_spaces.write_text("ECHO_DOMAIN='   '\n", encoding="utf-8", newline="\n")
            env_active_quoted = tmp / "active_quoted.env"
            env_active_quoted.write_text('ECHO_DOMAIN="mon.domaine.fr"\n', encoding="utf-8", newline="\n")
            env_active_bare = tmp / "active_bare.env"
            env_active_bare.write_text("ECHO_DOMAIN=mon.domaine.fr\n", encoding="utf-8", newline="\n")
            env_missing = tmp / "missing.env"

            res = _run_bash(
                f"""
set -euo pipefail
source "{globals_posix}"
check_rc() {{
    local label="$1"
    local f="$2"
    local rc=0
    has_active_echo_domain "$f" || rc=$?
    printf '%s=%d\\n' "$label" "$rc"
}}
check_rc missing "{_to_shell_path(env_missing)}"
check_rc empty "{_to_shell_path(env_empty)}"
check_rc blank "{_to_shell_path(env_blank)}"
check_rc quoted_empty "{_to_shell_path(env_quoted_empty)}"
check_rc spaces "{_to_shell_path(env_spaces)}"
check_rc active_quoted "{_to_shell_path(env_active_quoted)}"
check_rc active_bare "{_to_shell_path(env_active_bare)}"
"""
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(
                res.stdout.strip().splitlines(),
                [
                    "missing=1",
                    "empty=1",
                    "blank=1",
                    "quoted_empty=1",
                    "spaces=1",
                    "active_quoted=0",
                    "active_bare=0",
                ],
            )

            # 4. build_echo_compose_args
            env_blank_posix = _to_shell_path(env_blank)
            env_active_posix = _to_shell_path(env_active_quoted)
            env_missing_posix = _to_shell_path(env_missing)
            res = _run_bash(
                f"""
set -euo pipefail
source "{globals_posix}"
export BW_STACK_FILE="{bw_posix}"
export COMPOSE_FILE="{stack_posix}"

export ENV_FILE="{env_blank_posix}"
build_echo_compose_args
printf 'CASE1:%s\\n' "$(printf '%s|' "${{ECHO_COMPOSE_ARGS[@]}}")"

export ENV_FILE="{env_active_posix}"
build_echo_compose_args
printf 'CASE2:%s\\n' "$(printf '%s|' "${{ECHO_COMPOSE_ARGS[@]}}")"

export ENV_FILE="{env_missing_posix}"
build_echo_compose_args
printf 'CASE3:%s\\n' "$(printf '%s|' "${{ECHO_COMPOSE_ARGS[@]}}")"
"""
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(
                res.stdout.strip().splitlines(),
                [
                    f"CASE1:--env-file|{env_blank_posix}|-f|{stack_posix}|",
                    f"CASE2:--env-file|{env_active_posix}|-f|{bw_posix}|-f|{stack_posix}|",
                    f"CASE3:-f|{stack_posix}|",
                ],
            )

            # 5. init_echo_compose_cmd / echo_compose (V2 / V1 / absent)
            fake_bin_v2 = tmp / "fake_bin_v2"
            fake_bin_v2.mkdir()
            v2_log = tmp / "v2.log"
            docker_v2 = fake_bin_v2 / "docker"
            docker_v2.write_text(
                "#!/bin/bash\n"
                'if [ "${1:-}" = "compose" ] && [ "${2:-}" = "version" ]; then exit 0; fi\n'
                f'printf "docker:%s\\n" "$*" >> "{_to_shell_path(v2_log)}"\n',
                encoding="utf-8",
                newline="\n",
            )
            dc_v2 = fake_bin_v2 / "docker-compose"
            dc_v2.write_text(
                "#!/bin/bash\n"
                f'printf "docker-compose:%s\\n" "$*" >> "{_to_shell_path(v2_log)}"\n',
                encoding="utf-8",
                newline="\n",
            )
            os.chmod(docker_v2, 0o755)
            os.chmod(dc_v2, 0o755)

            fake_bin_v1 = tmp / "fake_bin_v1"
            fake_bin_v1.mkdir()
            v1_log = tmp / "v1.log"
            docker_v1 = fake_bin_v1 / "docker"
            docker_v1.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8", newline="\n")
            dc_v1 = fake_bin_v1 / "docker-compose"
            dc_v1.write_text(
                "#!/bin/bash\n"
                f'printf "docker-compose:%s\\n" "$*" >> "{_to_shell_path(v1_log)}"\n',
                encoding="utf-8",
                newline="\n",
            )
            os.chmod(docker_v1, 0o755)
            os.chmod(dc_v1, 0o755)

            fake_bin_none = tmp / "fake_bin_none"
            fake_bin_none.mkdir()
            docker_none = fake_bin_none / "docker"
            docker_none.write_text("#!/bin/bash\nexit 1\n", encoding="utf-8", newline="\n")
            os.chmod(docker_none, 0o755)

            res_v2 = _run_bash(
                f"""
set -euo pipefail
export PATH="{_to_shell_path(fake_bin_v2)}:/usr/bin:/bin"
source "{globals_posix}"
init_echo_compose_cmd
printf 'CMD=%s\\n' "$DOCKER_COMPOSE_CMD"
echo_compose ps
"""
            )
            self.assertEqual(res_v2.returncode, 0, res_v2.stderr)
            self.assertEqual(res_v2.stdout.strip(), "CMD=docker compose")
            self.assertEqual(v2_log.read_text(encoding="utf-8").strip(), "docker:compose ps")

            res_v1 = _run_bash(
                f"""
set -euo pipefail
export PATH="{_to_shell_path(fake_bin_v1)}:/usr/bin:/bin"
source "{globals_posix}"
init_echo_compose_cmd
printf 'CMD=%s\\n' "$DOCKER_COMPOSE_CMD"
echo_compose ps
"""
            )
            self.assertEqual(res_v1.returncode, 0, res_v1.stderr)
            self.assertEqual(res_v1.stdout.strip(), "CMD=docker-compose")
            self.assertEqual(v1_log.read_text(encoding="utf-8").strip(), "docker-compose:ps")

            res_none = _run_bash(
                f"""
set -euo pipefail
export PATH="{_to_shell_path(fake_bin_none)}:/usr/bin:/bin"
source "{globals_posix}"
rc=0
init_echo_compose_cmd 2>/dev/null || rc=$?
printf 'RC=%d\\n' "$rc"
"""
            )
            self.assertEqual(res_none.returncode, 0, res_none.stderr)
            self.assertNotEqual(int(res_none.stdout.strip().split("=")[1]), 0)

        # 6. compute_echo_detected_origins
        res_orig = _run_bash(
            f"""
set -euo pipefail
source "{globals_posix}"
compute_echo_detected_origins "{stack_posix}"
printf 'OWUI_PORT=%s\\n' "$(printenv OWUI_PORT)"
printenv ECHO_DETECTED_ORIGINS >/dev/null
printf 'ORIGINS_EXPORTED=1\\n'
"""
        )
        self.assertEqual(res_orig.returncode, 0, res_orig.stderr)
        self.assertEqual(res_orig.stdout.strip().splitlines(), ["OWUI_PORT=3000", "ORIGINS_EXPORTED=1"])

    @unittest.skipUnless(BASH_EXE, "bash unavailable")
    def test_echo_version_deploy_script_formatting(self) -> None:
        echo_version_posix = _to_shell_path(REPO_ROOT / "00-echo-scripts" / "echo-version.sh")

        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            root_posix = _to_shell_path(root)
            deploy_file = root / "echo_deploy_script_version"

            res = _run_bash(f'ECHO_ROOT="{root_posix}" bash "{echo_version_posix}"')
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertNotIn("Script ", res.stdout)

            deploy_file.write_text("6.18.12.1\n", encoding="utf-8", newline="\n")
            res = _run_bash(f'ECHO_ROOT="{root_posix}" bash "{echo_version_posix}"')
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("Hyper-V Script: 6.18.12.1", res.stdout.splitlines())

            deploy_file.write_text("linux:6.18.16.1\n", encoding="utf-8", newline="\n")
            res_txt = _run_bash(f'ECHO_ROOT="{root_posix}" bash "{echo_version_posix}"')
            self.assertEqual(res_txt.returncode, 0, res_txt.stderr)
            self.assertIn("Linux Script: 6.18.16.1", res_txt.stdout.splitlines())
            res_json = _run_bash(f'ECHO_ROOT="{root_posix}" bash "{echo_version_posix}" --json')
            self.assertEqual(res_json.returncode, 0, res_json.stderr)
            self.assertEqual(json.loads(res_json.stdout)["deploy_script_version"], "linux:6.18.16.1")

            deploy_file.write_text("wsl2:6.18.16.1\n", encoding="utf-8", newline="\n")
            res_txt = _run_bash(f'ECHO_ROOT="{root_posix}" bash "{echo_version_posix}"')
            self.assertEqual(res_txt.returncode, 0, res_txt.stderr)
            self.assertIn("WSL2 Script: 6.18.16.1", res_txt.stdout.splitlines())
            res_json = _run_bash(f'ECHO_ROOT="{root_posix}" bash "{echo_version_posix}" --json')
            self.assertEqual(res_json.returncode, 0, res_json.stderr)
            self.assertEqual(json.loads(res_json.stdout)["deploy_script_version"], "wsl2:6.18.16.1")

    @unittest.skipUnless(BASH_EXE, "bash unavailable")
    def test_installer_helpers_yq_arch_and_docker_desktop(self) -> None:
        linux_path = REPO_ROOT / "install-linux.sh"
        wsl2_path = REPO_ROOT / "install-wsl2.sh"

        expected_mappings = {
            "amd64": "amd64",
            "arm64": "arm64",
            "armhf": "arm",
            "arm": "arm",
            "i386": "386",
        }
        for script_path in (linux_path, wsl2_path):
            func_body = _extract_bash_function(script_path, "_resolve_yq_arch")
            for deb_arch, yq_arch in expected_mappings.items():
                res = _run_bash(
                    f"""
set -euo pipefail
log_error() {{ echo "MOCK_ERR:$*" >&2; exit 1; }}
dpkg() {{ echo "{deb_arch}"; }}
{func_body}
_resolve_yq_arch
"""
                )
                self.assertEqual(res.returncode, 0, f"{script_path.name}/{deb_arch}: {res.stderr}")
                self.assertEqual(res.stdout.strip(), yq_arch)

            res_err = _run_bash(
                f"""
set -euo pipefail
log_error() {{ echo "MOCK_ERR:$*" >&2; exit 1; }}
dpkg() {{ echo "riscv64"; }}
{func_body}
_resolve_yq_arch
"""
            )
            self.assertNotEqual(res_err.returncode, 0)
            self.assertIn("riscv64", res_err.stderr)

        dd_func = _extract_bash_function(wsl2_path, "_is_docker_desktop_integrated")
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            normal_dir = tmp / "normal"
            normal_dir.mkdir()
            normal_sock = normal_dir / "docker.sock"
            normal_sock.write_text("", encoding="utf-8", newline="\n")

            normal_bin = normal_dir / "docker_ubuntu"
            normal_bin.write_text("#!/bin/bash\necho 'Ubuntu 26.04.1 LTS'\n", encoding="utf-8", newline="\n")
            os.chmod(normal_bin, 0o755)

            dd_os_bin = normal_dir / "docker_dd_os"
            dd_os_bin.write_text("#!/bin/bash\necho 'Docker Desktop'\n", encoding="utf-8", newline="\n")
            os.chmod(dd_os_bin, 0o755)

            dd_dir = tmp / "docker-desktop"
            dd_dir.mkdir()
            dd_sock = dd_dir / "docker.sock"
            dd_sock.write_text("", encoding="utf-8", newline="\n")
            dd_bin = dd_dir / "docker"
            dd_bin.write_text("#!/bin/bash\necho 'Ubuntu 26.04.1 LTS'\n", encoding="utf-8", newline="\n")
            os.chmod(dd_bin, 0o755)

            for label, sock_p, bin_p, expected_rc in (
                ("normal_ubuntu", normal_sock, normal_bin, 1),
                ("dd_sock_path", dd_sock, normal_bin, 0),
                ("dd_bin_path", normal_sock, dd_bin, 0),
                ("dd_operating_system", normal_sock, dd_os_bin, 0),
            ):
                res = _run_bash(
                    f"""
set -euo pipefail
export ECHO_TEST_DOCKER_SOCK="{_to_shell_path(sock_p)}"
export ECHO_TEST_DOCKER_BIN="{_to_shell_path(bin_p)}"
{dd_func}
rc=0
_is_docker_desktop_integrated || rc=$?
printf '%d\\n' "$rc"
"""
                )
                self.assertEqual(res.returncode, 0, f"{label}: {res.stderr}")
                self.assertEqual(int(res.stdout.strip()), expected_rc, label)

    def test_compose_yaml_and_secure_edge_cookies(self) -> None:
        stack_data = yaml.safe_load((REPO_ROOT / "01-config" / "stack-echo.yml").read_text(encoding="utf-8"))
        bw_data = yaml.safe_load((REPO_ROOT / "01-config" / "bunkerweb-stack.yml").read_text(encoding="utf-8"))
        self.assertIsInstance(stack_data, dict)
        self.assertIn("services", stack_data)
        self.assertIsInstance(bw_data, dict)
        self.assertIn("services", bw_data)

        env_list = stack_data["services"]["echo-webui"]["environment"]
        self.assertIsInstance(env_list, list)
        self.assertIn("WEBUI_SESSION_COOKIE_SECURE=${ECHO_DOMAIN:+true}", env_list)
        self.assertIn("WEBUI_AUTH_COOKIE_SECURE=${ECHO_DOMAIN:+true}", env_list)

    def test_installer_version_parity_and_no_legacy_patterns(self) -> None:
        linux_path = REPO_ROOT / "install-linux.sh"
        wsl2_path = REPO_ROOT / "install-wsl2.sh"

        for path in (linux_path, wsl2_path):
            txt = path.read_text(encoding="utf-8")
            m_hdr = re.search(r"^# VERSION\s*:\s*([0-9.]+)\s*$", txt, re.MULTILINE)
            m_ro = re.search(r'^readonly SCRIPT_VERSION="([0-9.]+)"\s*$', txt, re.MULTILINE)
            self.assertIsNotNone(m_hdr, f"En-tête # VERSION absent de {path}")
            self.assertIsNotNone(m_ro, f"SCRIPT_VERSION absent de {path}")
            assert m_hdr and m_ro
            self.assertEqual(m_hdr.group(1), m_ro.group(1), f"Désalignement version dans {path}")
            self.assertNotIn("yq_linux_amd64", txt, path.name)

        wsl2_txt = wsl2_path.read_text(encoding="utf-8")
        self.assertNotIn("[ -d /mnt/wsl/docker-desktop ]", wsl2_txt)

        shell_files = [linux_path, wsl2_path] + sorted((REPO_ROOT / "00-echo-scripts").glob("*.sh"))
        for path in shell_files:
            txt = path.read_text(encoding="utf-8")
            self.assertNotIn("command -v $DOCKER_COMPOSE_CMD", txt, path.name)

        for script_name in (
            "enable-bunkerweb.sh",
            "disable-bunkerweb.sh",
            "install-stack.sh",
            "echo-logs.sh",
            "echo-ps.sh",
        ):
            txt = (REPO_ROOT / "00-echo-scripts" / script_name).read_text(encoding="utf-8")
            self.assertNotIn('grep -A 10 "echo-webui:"', txt, script_name)


UTF8_BOM = b"\xef\xbb\xbf"


LEGACY_FR_PROMPTS = (
    "Appuyez sur Entr\u00e9e",
    "Voulez-vous remplacer",
    "ERREUR CRITIQUE",
)


SUPPORTED_LANGS = (
    "fr",
    "en",
    "es",
    "de",
    "it",
    "pt",
    "nl",
    "pl",
    "ja",
    "ko",
    "zh-CN",
    "ar",
)


def _read_bytes(path: pathlib.Path) -> bytes:
    return path.read_bytes()


class TestI18nLot4(unittest.TestCase):
    """Validation suite for Lot 4 i18n scripts, docs, and READMEs."""

    def test_install_hyperv_ps1(self) -> None:
        ps1_path = REPO_ROOT / "install-hyperv.ps1"
        self.assertTrue(ps1_path.is_file(), "install-hyperv.ps1 missing")
        raw = _read_bytes(ps1_path)
        self.assertTrue(
            raw.startswith(UTF8_BOM),
            "install-hyperv.ps1 must have UTF-8 BOM",
        )
        text = raw.decode("utf-8-sig")

        for token in (
            "$KeyboardLayout",
            "$VmLocale",
            "$VmTimezone",
            "locale: $VmLocale",
            "layout: $KeyboardLayout",
            "timezone: $VmTimezone",
        ):
            self.assertIn(token, text)
        header_match = re.search(r"(?m)^# VERSION : (\d+\.\d+\.\d+\.\d+)\s*$", text)
        self.assertIsNotNone(header_match, "install-hyperv.ps1 missing # VERSION header")
        script_ver_match = re.search(r'(?m)^\$SCRIPT_VERSION = "(\d+\.\d+\.\d+\.\d+)"\s*$', text)
        self.assertIsNotNone(script_ver_match, "install-hyperv.ps1 missing $SCRIPT_VERSION")
        self.assertEqual(header_match.group(1), script_ver_match.group(1))

        for legacy in LEGACY_FR_PROMPTS:
            self.assertNotIn(legacy, text)

        pwsh = shutil.which("powershell") or shutil.which("pwsh")
        if pwsh:
            for target_ps1 in (
                ps1_path,
                REPO_ROOT / "29-desktop-agent" / "build-agent.ps1",
            ):
                if not target_ps1.is_file():
                    continue
                cmd = (
                    "$errs = $null; "
                    "[void][System.Management.Automation.Language.Parser]::"
                    f"ParseFile('{target_ps1}', [ref]$null, [ref]$errs); "
                    "if ($errs -and $errs.Count -gt 0) { "
                    "$errs | ForEach-Object { $_.Message }; exit 1 }"
                )
                res = subprocess.run(
                    [pwsh, "-NoProfile", "-Command", cmd],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    res.returncode,
                    0,
                    f"PowerShell parse error on {target_ps1.name}: {res.stdout} {res.stderr}",
                )

    def test_shell_scripts(self) -> None:
        sub_scripts = sorted((REPO_ROOT / "00-echo-scripts").glob("*.sh"))
        self.assertGreaterEqual(len(sub_scripts), 15)
        scripts = [
            REPO_ROOT / "install-linux.sh",
            REPO_ROOT / "install-wsl2.sh",
            *sub_scripts,
        ]
        self.assertEqual(len(scripts), len(sub_scripts) + 2)

        git_bash = pathlib.Path(r"C:\Program Files\Git\bin\bash.exe")
        bash_bin = (
            str(git_bash) if git_bash.is_file() else shutil.which("bash")
        )

        for script in scripts:
            self.assertTrue(script.is_file(), f"Missing {script}")
            raw = _read_bytes(script)
            self.assertFalse(
                raw.startswith(UTF8_BOM),
                f"{script.name} must not have UTF-8 BOM",
            )
            self.assertNotIn(
                b"\r\n",
                raw,
                f"{script.name} must use LF line endings",
            )
            text = raw.decode("utf-8")

            for legacy in LEGACY_FR_PROMPTS:
                self.assertNotIn(legacy, text, f"Legacy FR in {script.name}")

            header_match = re.search(r"(?m)^# VERSION : (\d+\.\d+\.\d+\.\d+)\s*$", text)
            self.assertIsNotNone(header_match, f"{script.name} missing # VERSION header")
            script_ver_match = re.search(
                r'(?m)^readonly SCRIPT_VERSION="(\d+\.\d+\.\d+\.\d+)"\s*$', text
            )
            if script_ver_match is not None:
                self.assertEqual(
                    header_match.group(1),
                    script_ver_match.group(1),
                    f"{script.name} # VERSION != SCRIPT_VERSION",
                )
            if script.name == "enable-bunkerweb.sh":
                self.assertIn(
                    'update_env "TZ" "${EXISTING_TZ:-${HOST_TZ:-UTC}}"',
                    text,
                )
                self.assertNotIn("TZ=Europe/Paris", text)

            if bash_bin:
                res = subprocess.run(
                    [bash_bin, "-n", str(script)],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(
                    res.returncode,
                    0,
                    f"bash -n failed on {script.name}: {res.stderr}",
                )

        if bash_bin:
            for extra_sh in (
                REPO_ROOT / "26-docker-n8n-worker" / "start.sh",
                REPO_ROOT / "29-desktop-agent" / "build-agent.sh",
            ):
                if extra_sh.is_file():
                    res = subprocess.run(
                        [bash_bin, "-n", str(extra_sh)],
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    self.assertEqual(
                        res.returncode,
                        0,
                        f"bash -n failed on {extra_sh}: {res.stderr}",
                    )

    def test_docs_nav_js(self) -> None:
        nav_path = REPO_ROOT / "docs" / "nav.js"
        raw = _read_bytes(nav_path)
        self.assertFalse(raw.startswith(UTF8_BOM))
        self.assertNotIn(b"\r\n", raw)
        text = raw.decode("utf-8")

        self.assertIn('<select id="lang-select"', text)
        for lang in SUPPORTED_LANGS:
            self.assertIn(f'value="{lang}"', text)
            self.assertIn(f"'{lang}'", text)

        for required in (
            "pre, code, kbd, samp",
            "notranslate",
            "setAttribute('translate', 'no')",
            "onerror",
            "is-hidden",
        ):
            self.assertIn(required, text)
        self.assertRegex(text, r"nav\.js v\d+\.\d+\.\d+\.\d+")

        for removed in ("opt-fr", "lang-toggle"):
            self.assertNotIn(removed, text)

        node_bin = shutil.which("node")
        if node_bin:
            res = subprocess.run(
                [node_bin, "--check", str(nav_path)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_docs_style_css(self) -> None:
        css_path = REPO_ROOT / "docs" / "style.css"
        raw = _read_bytes(css_path)
        self.assertFalse(raw.startswith(UTF8_BOM))
        self.assertNotIn(b"\r\n", raw)
        text = raw.decode("utf-8")

        self.assertRegex(text, r"style\.css v\d+\.\d+\.\d+\.\d+")
        for selector in (
            ".lang-selector-container",
            ".lang-select",
            ".is-hidden",
            ".gt-hidden-mount",
            ".goog-te-gadget",
            "#google_translate_element",
            "goog-te-banner-frame",
        ):
            self.assertIn(selector, text)

    def test_readmes_bilingual(self) -> None:
        en_path = REPO_ROOT / "README.md"
        fr_path = REPO_ROOT / "README.fr.md"
        self.assertTrue(en_path.is_file())
        self.assertTrue(fr_path.is_file())

        for path, expected_link in (
            (en_path, "README.fr.md"),
            (fr_path, "README.md"),
        ):
            raw = _read_bytes(path)
            self.assertFalse(
                raw.startswith(UTF8_BOM),
                f"{path.name} must not have UTF-8 BOM",
            )
            self.assertNotIn(
                b"\r\n",
                raw,
                f"{path.name} must use LF line endings",
            )
            lines = raw.decode("utf-8").splitlines()
            self.assertGreater(len(lines), 10)
            self.assertIn(expected_link, lines[0])
            text = "\n".join(lines)
            expected_ver = (REPO_ROOT / "VERSION").read_text(
                encoding="utf-8"
            ).strip()
            self.assertIn(f"# \U0001f9e0 ECHO Framework v{expected_ver}", text)
            self.assertIn(f"version-{expected_ver}-8b5cf6.svg", text)


STRUCT_TAGS = {
    "html", "head", "meta", "title", "link", "body", "aside", "main",
    "h1", "h2", "h3", "h4", "p", "div", "figure", "img", "figcaption",
    "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td",
    "details", "summary", "footer", "a",
}


class _DomSigParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.sig: list[tuple[str, str | None, str | None]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in STRUCT_TAGS:
            attr_map = dict(attrs)
            self.sig.append((tag, attr_map.get("class"), attr_map.get("id")))


class TestLot7SealingAndDocs(unittest.TestCase):
    def test_version_and_readme_and_root_agents(self) -> None:
        version_txt = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        self.assertRegex(version_txt, r"^\d+\.\d+\.\d+$")

        readme_txt = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn(f"# 🧠 ECHO Framework v{version_txt}", readme_txt)
        self.assertIn(f"version-{version_txt}-8b5cf6.svg", readme_txt)

        readme_fr = ROOT / "README.fr.md"
        if readme_fr.is_file():
            self.assertIn(version_txt, readme_fr.read_text(encoding="utf-8"))

        agents_txt = (ROOT / "AGENTS.md").read_text(encoding="utf-8").rstrip()
        self.assertTrue(agents_txt.endswith(f"Version de Stack Actuelle : {version_txt}*"))
        self.assertIn("14-owui-libs/engines/", agents_txt)

    def test_docs_html_footers_and_dom_parity(self) -> None:
        version_txt = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
        docs_dir = ROOT / "docs"
        docs_files = sorted(docs_dir.glob("*.html"))
        self.assertEqual(len(docs_files), 26)

        img_re = re.compile(
            r"""<img\b[^>]*\bsrc\s*=\s*["']images/([^"'?#]+)""",
            re.IGNORECASE,
        )
        referenced_images: set[str] = set()

        for doc_path in docs_files:
            html_txt = doc_path.read_text(encoding="utf-8")
            self.assertIn(f"ECHO Framework - Version {version_txt} -", html_txt, doc_path.name)
            self.assertNotIn('class="tech-spec"', html_txt, doc_path.name)
            self.assertNotIn(
                'id="dossier-ingenierie"', html_txt, doc_path.name
            )
            parser = _DomSigParser()
            parser.feed(html_txt)
            parser.close()
            for match in img_re.finditer(html_txt):
                referenced_images.add(match.group(1))

        nav_txt = (docs_dir / "nav.js").read_text(encoding="utf-8")
        nav_hrefs = set(
            re.findall(
                r"""href\s*[:=]\s*['"]([^'"]+\.html)['"]""",
                nav_txt,
            )
        )
        if not nav_hrefs:
            nav_hrefs = set(
                re.findall(r"""['"]([a-z0-9_]+\.html)['"]""", nav_txt)
            )
        doc_names = {p.name for p in docs_files}
        self.assertEqual(
            nav_hrefs,
            doc_names,
            "docs/nav.js hrefs must match the 26 docs/*.html files",
        )

        disk_images = {p.name for p in (docs_dir / "images").glob("*.png")}
        missing = sorted(referenced_images - disk_images)
        unused = sorted(disk_images - referenced_images)
        self.assertEqual(
            missing,
            [],
            f"Missing referenced images in docs/images/: {missing}",
        )
        self.assertEqual(
            unused,
            [],
            f"Unused PNG images in docs/images/: {unused}",
        )

    def test_engines_agents_and_loc_budget(self) -> None:
        audit_src = (ROOT / "ci" / "audit_kiss_ssot.py").read_text(encoding="utf-8")
        m_loc = re.search(r"MAX_LOC_ENGINE_FILE\s*=\s*(\d+)", audit_src)
        self.assertIsNotNone(m_loc)
        max_loc = int(m_loc.group(1))

        agents_path = LIBS_DIR / "engines" / "AGENTS.md"
        self.assertTrue(agents_path.exists())
        txt = agents_path.read_text(encoding="utf-8")
        for marker in ("EngineSpec", "BaseEngine", "EchoEngineRouter", "webui.db", "identity.db", "session.db", "engine-<moteur>.db"):
            self.assertIn(marker, txt)

        engine_files = sorted((LIBS_DIR / "engines").rglob("*.py"))
        self.assertGreaterEqual(len(engine_files), 21)
        for ef in engine_files:
            loc = len(ef.read_text(encoding="utf-8").splitlines())
            self.assertLessEqual(loc, max_loc, f"{ef} exceeds {max_loc} LOC ({loc})")

    def test_66_components_history_sealing(self) -> None:
        ver_re = re.compile(
            r"^(?:version:|VERSION\s*:)\s*(6\.(?:51\.3\.\d+|5[2-9]\.\d+\.\d+|[6-9]\d\.\d+\.\d+)|7\.0\.0\.\d+)\s*$",
            re.MULTILINE,
        )
        entry_re = re.compile(r"^#\s*\d+\.\d+(?:\.\d+)*\s*:")
        sealed = []

        for py_path in sorted(ROOT.rglob("*.py")):
            if any(part in py_path.parts for part in (".git", ".venv", ".tmp_audit", "ci", "node_modules", "__pycache__")):
                continue
            txt = py_path.read_text(encoding="utf-8", errors="ignore")
            m = ver_re.search(txt[:1500])
            if not m:
                continue
            ver = m.group(1)
            sealed.append((py_path, ver))
            lines = txt.splitlines()
            hist_idx = next((i for i, l in enumerate(lines[:80]) if l.strip() == "# Historique des versions :"), None)
            self.assertIsNotNone(hist_idx, f"Missing history header in {py_path}")
            first_entry = lines[hist_idx + 1]
            self.assertTrue(first_entry.startswith(f"# {ver}:"), f"{py_path} first entry {first_entry!r} != # {ver}:")

            entry_count = 0
            idx = hist_idx + 1
            while idx < len(lines) and lines[idx].startswith("#"):
                if entry_re.match(lines[idx]):
                    entry_count += 1
                idx += 1
            self.assertGreaterEqual(entry_count, 1, str(py_path))
            self.assertLessEqual(entry_count, 5, f"{py_path} has {entry_count} history entries (>5)")

        self.assertGreaterEqual(len(sealed), 66)

    def test_tool_guides_loaded_and_versioned(self) -> None:
        guides = EchoToolGuidesManager.load_all_guides(force_reload=True)
        expected_guides = list((ROOT / "14-owui-libs" / "tool_guides").glob("*.md"))
        self.assertGreaterEqual(len(expected_guides), 14)
        self.assertEqual(len(guides), len(expected_guides))
        for gid in ("echo_ui_guide", "agent_orchestration", "visual_and_system_metrics", "web_search_and_browsing"):
            ver_tuple = tuple(int(x) for x in guides[gid]["version"].split("."))
            self.assertGreaterEqual(ver_tuple, (6, 51, 3, 1), gid)


if __name__ == "__main__":
    unittest.main()
