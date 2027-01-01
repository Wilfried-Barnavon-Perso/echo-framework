# -*- coding: utf-8 -*-
# Copyright (c) 2025-2026 Wilfried BARNAVON
# SPDX-License-Identifier: Apache-2.0
"""
VERSION : 6.59.3.1
Tests anti-régression du durcissement sécurité KISS (Chantier 3) et proxy socket Docker L7.
"""

from __future__ import annotations

import asyncio
import contextlib
from contextlib import AsyncExitStack
import importlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tokenize
import types
import unittest
from unittest import mock

import yaml

from _test_isolation import ModuleIsolationGuard  # noqa: E402

from unittest.mock import patch
REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
OWUI_LIBS_DIR = REPO_ROOT / "14-owui-libs"
BROKER_DIR = REPO_ROOT / "23-docker-mcp-broker"
ADMIN_DIR = REPO_ROOT / "20-docker-admin-manager"

if str(OWUI_LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(OWUI_LIBS_DIR))


def _strip_python_comments(src: str) -> str:
    """Retire les commentaires Python (hors littéraux) via tokenize."""
    kept_tokens = [
        tok
        for tok in tokenize.generate_tokens(io.StringIO(src).readline)
        if tok.type != tokenize.COMMENT
    ]
    return tokenize.untokenize(kept_tokens)


class TestMcpBrokerStdioEnvHardening(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._guard = ModuleIsolationGuard()
        cls._guard.snapshot()
        for k in list(sys.modules):
            if k in ("core", "modules", "server") or k.startswith(("core.", "modules.")):
                sys.modules.pop(k, None)
        if str(BROKER_DIR) not in sys.path:
            sys.path.insert(0, str(BROKER_DIR))
        cls.m5_proxy_mcp = importlib.import_module("modules.m5_proxy_mcp")
        importlib.import_module("server")

    @classmethod
    def tearDownClass(cls) -> None:
        cls._guard.restore()

    def test_m5_build_stdio_base_env_allowlist(self) -> None:
        fake_env = {
            "PATH": "/usr/local/bin:/usr/bin",
            "LANG": "en_US.UTF-8",
            "TZ": "UTC",
            "NPM_CONFIG_REGISTRY": "https://registry.npmjs.org",
            "UV_CACHE_DIR": "/tmp/uv-cache",
            "SSL_CERT_FILE": "/etc/ssl/certs/ca-certificates.crt",
            "ECHO_AUDIT_HMAC_KEY": "super-hmac-secret",
            "ECHO_SSO_SECRET": "super-sso-secret",
            "AWS_SECRET_ACCESS_KEY": "aws-secret",
            "GEMINI_API_KEY": "gemini-secret",
        }
        with mock.patch.dict(os.environ, fake_env, clear=True):
            result = self.m5_proxy_mcp._build_stdio_base_env()

        for allowed_key in (
            "PATH",
            "LANG",
            "TZ",
            "NPM_CONFIG_REGISTRY",
            "UV_CACHE_DIR",
            "SSL_CERT_FILE",
        ):
            self.assertEqual(result.get(allowed_key), fake_env[allowed_key])

        for secret_key in (
            "ECHO_AUDIT_HMAC_KEY",
            "ECHO_SSO_SECRET",
            "AWS_SECRET_ACCESS_KEY",
            "GEMINI_API_KEY",
        ):
            self.assertNotIn(secret_key, result)

    async def test_m5_open_transport_stdio_env_blocks_dangerous_overrides(self) -> None:
        captured_params = []

        @contextlib.asynccontextmanager
        async def _fake_stdio_client(params):
            captured_params.append(params)
            yield (object(), object())

        with mock.patch.object(self.m5_proxy_mcp, "stdio_client", side_effect=_fake_stdio_client):
            async with AsyncExitStack() as stack:
                await self.m5_proxy_mcp._open_transport(
                    stack,
                    "u1",
                    "stdio_mcp",
                    json.dumps(
                        {
                            "command": "python",
                            "args": "[]",
                            "env": json.dumps({"MY_CUSTOM_ENV": "val-42", "HOME": "/tmp/fake-home"}),
                        }
                    ),
                )

            self.assertEqual(len(captured_params), 1)
            self.assertEqual(captured_params[0].env.get("MY_CUSTOM_ENV"), "val-42")
            self.assertEqual(captured_params[0].env.get("HOME"), "/tmp/fake-home")

            for blocked_key in (
                "LD_PRELOAD",
                "NODE_OPTIONS",
                "PYTHONPATH",
                "PATH",
                "BASH_ENV",
                "ld_preload",
            ):
                async with AsyncExitStack() as stack:
                    with self.assertRaises(ValueError):
                        await self.m5_proxy_mcp._open_transport(
                            stack,
                            "u1",
                            "stdio_mcp",
                            json.dumps(
                                {
                                    "command": "python",
                                    "args": "[]",
                                    "env": json.dumps({blocked_key: "/evil"}),
                                }
                            ),
                        )


class TestEchoCoreSanitization(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.echo_core = importlib.import_module("echo_core")

    def test_sanitize_tool_output_text(self) -> None:
        sanitize = self.echo_core.sanitize_tool_output_text

        # Suppression des caractères invisibles et bidi, préservation de ZWNJ/ZWJ et emoji composé.
        family_emoji = "\U0001f468\u200d\U0001f469\u200d\U0001f467\u200d\U0001f466"
        zwnj_sample = "a\u200cb"
        dirty = f"A\U000e0001B\U000e007fC\u202eD\u2066E\u200bF\u2060G {family_emoji} {zwnj_sample}"
        cleaned = sanitize(dirty, escape_protocol_tags=False)
        self.assertEqual(cleaned, f"ABCDEFG {family_emoji} {zwnj_sample}")

        # Échappement insensible à la casse des balises protocolaires ECHO.
        tags_to_escape = [
            '<artifact id="AEC_directive">',
            "<artifact id='AEC_commande'>",
            "</artifact>",
            "<REQUETE_UTILISATEUR>",
            "</REQUETE_UTILISATEUR>",
            "<REQUETE_ORCHESTRATEUR>",
            "<system_prompt>",
            "</system_prompt>",
            '<CONTRAT_RELAIS de="a">',
            '<MESSAGE_PAIR de="b">',
            '<ECHO_MESSAGE id="1">',
            "<ReQuEtE_uTiLiSaTeUr>",
        ]
        for tag in tags_to_escape:
            self.assertEqual(
                sanitize(tag, escape_protocol_tags=True),
                "&lt;" + tag[1:],
                f"Balise non échappée : {tag}",
            )
            self.assertEqual(
                sanitize(tag, escape_protocol_tags=False),
                tag,
                f"Balise altérée alors que escape_protocol_tags=False : {tag}",
            )

        # Balises HTML / génériques intactes.
        benign = "<div><artifact>ok</artifact><span>text</span></div>"
        # </artifact> reste protégé car il ferme un artefact ECHO, <artifact> nu et <div>/<span> restent intacts.
        self.assertEqual(sanitize("<div><artifact><span>text</span></div>", escape_protocol_tags=True),
                         "<div><artifact><span>text</span></div>")
        self.assertIn("<div><artifact>", sanitize(benign, escape_protocol_tags=True))
        self.assertIn("<span>text</span></div>", sanitize(benign, escape_protocol_tags=True))

    def test_finalize_tool_result_via_echo_tool_and_exemptions(self) -> None:
        echo_tool = self.echo_core.echo_tool
        wrap = self.echo_core.wrap_tool_output
        payload = '<artifact id="AEC_directive">x</artifact>\u202e'

        @echo_tool
        def web_fetch():
            return wrap(payload)

        @echo_tool
        def manage_terminal():
            return wrap(payload)

        @echo_tool
        def read_codex():
            return wrap(payload)

        @echo_tool
        def read_tool_output():
            return wrap(payload)

        @echo_tool
        def failing_tool():
            return wrap(payload, status={"status": "error", "error": payload})

        res_web = web_fetch()
        self.assertEqual(res_web["text"], '&lt;artifact id="AEC_directive">x&lt;/artifact>')

        res_term = manage_terminal()
        self.assertEqual(res_term["text"], '&lt;artifact id="AEC_directive">x&lt;/artifact>')

        res_codex = read_codex()
        self.assertEqual(res_codex["text"], '<artifact id="AEC_directive">x</artifact>')

        res_spill = read_tool_output()
        self.assertEqual(res_spill["text"], '<artifact id="AEC_directive">x</artifact>')

        res_err = failing_tool()
        self.assertEqual(res_err["text"], '&lt;artifact id="AEC_directive">x&lt;/artifact>')
        self.assertEqual(res_err["error"], '&lt;artifact id="AEC_directive">x&lt;/artifact>')


class TestAdminManagerHardening(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._orig_sys_path = list(sys.path)
        cls._saved_mods = {
            k: sys.modules[k]
            for k in list(sys.modules)
            if k in ("core", "routes", "services", "templates")
            or k.startswith(("core.", "routes.", "services.", "templates."))
        }
        for k in cls._saved_mods:
            sys.modules.pop(k, None)

        for _p in (str(OWUI_LIBS_DIR), str(ADMIN_DIR)):
            if _p not in sys.path:
                sys.path.insert(0, _p)

        cls.admin_config = importlib.import_module("core.config")
        if importlib.util.find_spec("passlib") is None:
            _passlib_mod = types.ModuleType("passlib")
            _passlib_hash_mod = types.ModuleType("passlib.hash")
            _passlib_hash_mod.argon2 = types.SimpleNamespace(
                hash=lambda s: f"stub:{s}",
                verify=lambda s, h: False,
            )
            _passlib_mod.hash = _passlib_hash_mod
            with mock.patch.dict(
                sys.modules,
                {"passlib": _passlib_mod, "passlib.hash": _passlib_hash_mod},
            ):
                cls.admin_routes = importlib.import_module("routes.routes")
        else:
            cls.admin_routes = importlib.import_module("routes.routes")

    @classmethod
    def tearDownClass(cls) -> None:
        for k in list(sys.modules):
            if k in ("core", "routes", "services", "templates") or k.startswith(
                ("core.", "routes.", "services.", "templates.")
            ):
                sys.modules.pop(k, None)
        sys.modules.update(cls._saved_mods)
        sys.path[:] = cls._orig_sys_path

    def test_restore_host_secrets_in_process_atomic_no_container_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            secrets_dir = os.path.join(tmpdir, ".secrets")
            env_file = os.path.join(secrets_dir, ".env")
            os.makedirs(secrets_dir, exist_ok=True)
            legacy_file = os.path.join(secrets_dir, ".owui-admin-secret")
            with open(legacy_file, "w", encoding="utf-8") as fh:
                fh.write("legacy-secret")

            tar_path = os.path.join(tmpdir, "backup.tar")
            archive_env_text = (
                "ECHO_VAULT_ENCRYPTION_KEY=vault-from-backup\n"
                "ECHO_SSO_SECRET=sso-from-backup\n"
                "ECHO_DOMAIN=old.example.test\n"
                "TZ=Europe/Paris\n"
            ).encode("utf-8")
            with tarfile.open(tar_path, "w") as tf:
                info = tarfile.TarInfo(name="app/secrets/.env")
                info.size = len(archive_env_text)
                tf.addfile(info, io.BytesIO(archive_env_text))

            current_host_env = {
                "ECHO_VAULT_ENCRYPTION_KEY": "vault-current",
                "ECHO_SSO_SECRET": "sso-current",
                "ECHO_DOMAIN": "host.example.test",
                "TZ": "UTC",
            }
            mock_client = mock.MagicMock()
            mock_container = mock.MagicMock()
            mock_container.attrs = {"Config": {"Env": ["ECHO_VAULT_ENCRYPTION_KEY=vault-current"]}}
            mock_client.containers.get.return_value = mock_container

            with (
                mock.patch.object(self.admin_routes, "SECRETS_DIR", secrets_dir),
                mock.patch.object(self.admin_routes, "HOST_ENV_FILE", env_file),
                mock.patch.object(self.admin_routes, "read_host_env_dict", return_value=current_host_env),
                mock.patch.object(self.admin_routes.os, "chmod") as mock_chmod,
            ):
                diverged = self.admin_routes._restore_host_secrets_and_check_env(
                    mock_client,
                    tar_path,
                    ["app/secrets/.env"],
                )

            self.assertFalse(mock_client.containers.run.called)
            self.assertTrue(diverged)
            self.assertTrue(os.path.exists(env_file))
            self.assertFalse(os.path.exists(legacy_file))
            self.assertFalse(os.path.exists(os.path.join(secrets_dir, ".env.restore.tmp")))

            mock_chmod.assert_any_call(secrets_dir, 0o700)
            mock_chmod.assert_any_call(env_file, 0o600)

            with open(env_file, "r", encoding="utf-8") as fh:
                written = fh.read()
            # data_bound_keys restaurées depuis l'archive
            self.assertIn("ECHO_VAULT_ENCRYPTION_KEY=vault-from-backup", written)
            self.assertIn("ECHO_SSO_SECRET=sso-from-backup", written)
            # host_bound_keys préservées depuis l'hôte
            self.assertIn("ECHO_DOMAIN=host.example.test", written)
            self.assertIn("TZ=UTC", written)

    def test_bunkerweb_action_ip_validation_and_exit_code(self) -> None:
        app = self.admin_routes.app
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["logged_in"] = True

        def _fake_resp(status_code: int, body: dict):
            return types.SimpleNamespace(
                status_code=status_code,
                json=lambda: body,
            )

        with mock.patch.dict(os.environ, {"BW_API_TOKEN": "test-bw-token"}, clear=False):
            with mock.patch.object(self.admin_routes.httpx, "request") as mock_req:
                for bad_ip in ("1.2.3.999", "1.2.3.4;id", ":::"):
                    resp = client.post("/api/bunkerweb/action", data={"action": "ban", "ip": bad_ip})
                    self.assertEqual(resp.status_code, 400, f"IP invalide non rejetée : {bad_ip}")
                self.assertFalse(mock_req.called)

                mock_req.return_value = _fake_resp(200, {"status": "success", "msg": "IP banned"})
                for valid_ip in ("192.0.2.1", "2001:db8::1"):
                    resp = client.post("/api/bunkerweb/action", data={"action": "ban", "ip": valid_ip})
                    self.assertEqual(resp.status_code, 200, f"IP valide rejetée : {valid_ip}")
                    self.assertTrue(resp.get_json()["success"])
                    args, kwargs = mock_req.call_args
                    self.assertEqual(args, ("POST", "http://bunkerweb:5000/ban"))
                    self.assertEqual(kwargs["headers"]["Host"], "bwapi")
                    self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-bw-token")
                    self.assertEqual(
                        kwargs["json"],
                        {"ip": valid_ip, "exp": 86400, "reason": "manual", "ban_scope": "global"},
                    )

                mock_req.return_value = _fake_resp(200, {"status": "success", "msg": "IP unbanned"})
                resp_unban = client.post("/api/bunkerweb/action", data={"action": "unban", "ip": "192.0.2.1"})
                self.assertEqual(resp_unban.status_code, 200)
                self.assertTrue(resp_unban.get_json()["success"])
                args, kwargs = mock_req.call_args
                self.assertEqual(args, ("POST", "http://bunkerweb:5000/unban"))
                self.assertEqual(kwargs["headers"]["Host"], "bwapi")
                self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-bw-token")
                self.assertEqual(kwargs["json"], {"ip": "192.0.2.1", "ban_scope": "global"})

                mock_req.return_value = _fake_resp(500, {"status": "error", "msg": "bwapi error"})
                resp_fail = client.post("/api/bunkerweb/action", data={"action": "ban", "ip": "192.0.2.1"})
                self.assertEqual(resp_fail.status_code, 500)
                self.assertFalse(resp_fail.get_json()["success"])
                self.assertEqual(resp_fail.get_json()["output"], "bwapi error")

    def test_bunkerweb_list_bans_json_api(self) -> None:
        app = self.admin_routes.app
        client = app.test_client()
        with client.session_transaction() as sess:
            sess["logged_in"] = True

        api_payload = {
            "status": "success",
            "data": [
                {
                    "ip": "198.51.100.10",
                    "country": "FR",
                    "service": "unknown",
                    "ban_scope": "global",
                    "reason": "manual <script>alert(1)</script>",
                    "date": 1700000100,
                    "exp": 86400,
                },
                {
                    "ip": "203.0.113.20",
                    "country": "DE",
                    "service": "ui.example.test",
                    "ban_scope": "service",
                    "reason": "bad behavior",
                    "date": 1700000200,
                    "ttl": 3600,
                },
                {
                    "ip": "192.0.2.30",
                    "country": "US",
                    "service": "unknown",
                    "ban_scope": "global",
                    "reason": "manual permanent",
                    "date": 1700000300,
                    "exp": 0,
                    "permanent": True,
                },
                {
                    "ip": "192.0.2.40",
                    "country": "GB",
                    "service": "unknown",
                    "ban_scope": "global",
                    "reason": "zero exp",
                    "date": 1700000050,
                    "exp": 0,
                    "permanent": False,
                },
            ],
        }
        fake_resp = types.SimpleNamespace(status_code=200, json=lambda: api_payload)
        fake_ip_api = mock.MagicMock()
        fake_ip_api.__enter__.return_value.read.return_value = json.dumps([]).encode("utf-8")

        with (
            mock.patch.dict(os.environ, {"BW_API_TOKEN": "test-bw-token"}, clear=False),
            mock.patch.object(self.admin_routes.httpx, "request", return_value=fake_resp) as mock_req,
            mock.patch.object(self.admin_routes.urllib.request, "urlopen", return_value=fake_ip_api),
        ):
            resp = client.get("/api/bunkerweb/list_bans")

        self.assertEqual(resp.status_code, 200)
        args, kwargs = mock_req.call_args
        self.assertEqual(args, ("GET", "http://bunkerweb:5000/bans"))
        self.assertEqual(kwargs["headers"]["Host"], "bwapi")
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-bw-token")

        body = resp.get_json()
        self.assertTrue(body["success"])
        bans = body["bans"]
        self.assertEqual(len(bans), 4)
        # Tri décroissant par date
        self.assertEqual(bans[0]["ip"], "192.0.2.30")
        self.assertIn("permanent", bans[0]["details"])
        self.assertNotIn("exp: 0", bans[0]["details"])
        self.assertEqual(bans[1]["ip"], "203.0.113.20")
        self.assertEqual(bans[1]["country"], "DE")
        self.assertEqual(bans[1]["type"], "ui.example.test")
        self.assertIn("ttl: 1h", bans[1]["details"])
        self.assertEqual(bans[2]["ip"], "198.51.100.10")
        self.assertEqual(bans[2]["type"], "global")
        self.assertIn("exp: 1d", bans[2]["details"])
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", bans[2]["details"])
        self.assertNotIn("<script>", bans[2]["details"])
        self.assertEqual(bans[3]["ip"], "192.0.2.40")
        self.assertIn("permanent", bans[3]["details"])
        self.assertNotIn("exp: 0", bans[3]["details"])

    def test_static_stack_and_routes_hardening(self) -> None:
        stack_path = REPO_ROOT / "01-config" / "stack-echo.yml"
        stack_data = yaml.safe_load(stack_path.read_text(encoding="utf-8"))
        services = stack_data["services"]

        admin_cfg = services["echo-admin-manager"]
        admin_volumes = admin_cfg["volumes"]
        self.assertIn("/opt/ECHO/.secrets:/app/secrets:rw", admin_volumes)
        self.assertNotIn("/opt/ECHO/.secrets:/app/secrets:ro", admin_volumes)
        self.assertFalse(any("docker.sock" in str(v) for v in admin_volumes))

        admin_env = {
            item.split("=", 1)[0]: item.split("=", 1)[1]
            for item in admin_cfg["environment"]
            if "=" in str(item)
        }
        self.assertEqual(admin_env.get("DOCKER_HOST"), "tcp://echo-socket-proxy:2375")
        self.assertIn("BW_API_TOKEN", admin_env)
        self.assertEqual(
            admin_cfg["networks"]["echo-am-docker"]["ipv4_address"],
            "${ECHO_NET_AM_DOCKER_PREFIX}.20",
        )
        self.assertEqual(
            admin_cfg["depends_on"]["echo-socket-proxy"]["condition"],
            "service_healthy",
        )

        proxy_cfg = services["echo-socket-proxy"]
        self.assertTrue(proxy_cfg["read_only"])
        self.assertEqual(proxy_cfg["cap_drop"], ["ALL"])
        self.assertIn("no-new-privileges:true", proxy_cfg["security_opt"])
        self.assertEqual(list(proxy_cfg["networks"].keys()), ["echo-am-docker"])
        self.assertNotIn("echo-network", proxy_cfg["networks"])
        self.assertEqual(
            proxy_cfg["networks"]["echo-am-docker"]["ipv4_address"],
            "${ECHO_NET_AM_DOCKER_PREFIX}.31",
        )
        self.assertIn("/var/run/docker.sock:/var/run/docker.sock", proxy_cfg["volumes"])
        self.assertTrue(stack_data["networks"]["echo-am-docker"]["external"])

        bw_path = REPO_ROOT / "01-config" / "bunkerweb-stack.yml"
        bw_data = yaml.safe_load(bw_path.read_text(encoding="utf-8"))
        bw_cfg = bw_data["x-bw-config"]
        whitelist = str(bw_cfg["API_WHITELIST_IP"])
        for broad_cidr in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"):
            self.assertNotIn(broad_cidr, whitelist)
        for required_cidr in ("127.0.0.0/8", "${ECHO_NET_BW_UNIVERSE_PREFIX}.0/24", "${ECHO_NET_MAIN_PREFIX}.20/32"):
            self.assertIn(required_cidr, whitelist)
        self.assertEqual(bw_cfg.get("API_TOKEN"), "${BW_API_TOKEN:-}")
        self.assertIn("API_TOKEN", bw_data["services"]["bunkerweb"]["environment"])

        routes_src = (ADMIN_DIR / "routes" / "routes.py").read_text(encoding="utf-8")
        routes_code = _strip_python_comments(routes_src)
        self.assertNotIn("containers.run", routes_code)
        self.assertNotIn("env_b64", routes_code)
        self.assertNotIn("exec_run", routes_code)

    def test_gvisor_runsc_mandatory_no_runc_fallback(self) -> None:
        stack_path = REPO_ROOT / "01-config" / "stack-echo.yml"
        stack_raw = stack_path.read_text(encoding="utf-8")
        stack_data = yaml.safe_load(stack_raw)
        self.assertEqual(stack_data["services"]["echo-coding-worker"]["runtime"], "runsc")

        stack_active = "\n".join(
            line for line in stack_raw.splitlines() if not line.lstrip().startswith("#")
        )
        self.assertNotIn("ECHO_CODING_RUNTIME", stack_active)
        self.assertNotIn(":-runc", stack_active)

        install_stack_path = REPO_ROOT / "00-echo-scripts" / "install-stack.sh"
        install_stack_raw = install_stack_path.read_text(encoding="utf-8")
        install_stack_active = "\n".join(
            line for line in install_stack_raw.splitlines() if not line.lstrip().startswith("#")
        )
        for required_token in (
            "ensure_gvisor_runtime()",
            "verify_gvisor_runtime()",
            "install -m 0755 -d /usr/share/keyrings",
            "--overlay2=root:self",
        ):
            self.assertIn(required_token, install_stack_active)
        for forbidden_token in (
            "sync_coding_runtime_env",
            "ECHO_CODING_RUNTIME",
            "falling back to runc",
            "fall back to runc",
        ):
            self.assertNotIn(forbidden_token, install_stack_active)

        for script_name in ("install-linux.sh", "install-wsl2.sh", "install-hyperv.ps1"):
            script_raw = (REPO_ROOT / script_name).read_text(encoding="utf-8-sig")
            script_active = "\n".join(
                line for line in script_raw.splitlines() if not line.lstrip().startswith("#")
            )
            for forbidden_token in (
                "storage.googleapis.com/gvisor/releases",
                "gvisor.dev/archive.key",
                "fall back to runc",
                "falling back to runc",
            ):
                self.assertNotIn(forbidden_token, script_active, f"{forbidden_token} found in {script_name}")
            if script_name == "install-hyperv.ps1":
                self.assertIn(
                    "bash -o pipefail -c "
                    "'bash /opt/ECHO/echo-scripts/install-stack.sh 2>&1 | tee /opt/ECHO/install.log'",
                    script_active,
                )

        # Validation comportementale fail-closed des fonctions Bash (sans effet de bord)
        bash_candidates = [Path(r"C:\Program Files\Git\bin\bash.exe")]
        which_bash = shutil.which("bash")
        if which_bash:
            bash_candidates.append(Path(which_bash))
        bash_exe = next((str(p) for p in bash_candidates if p.is_file()), None)
        if not bash_exe:
            self.skipTest("Bash executable unavailable for shell behavioral checks.")

        def _extract_fn(name: str) -> str:
            match = re.search(rf"^{re.escape(name)}\(\)\s*\{{.*?^\}}", install_stack_raw, re.MULTILINE | re.DOTALL)
            self.assertIsNotNone(match, f"Missing shell function: {name}")
            return match.group(0)

        def _run_bash(snippet: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [bash_exe, "-c", snippet],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )

        fn_ensure = _extract_fn("ensure_gvisor_runtime")
        fn_verify = _extract_fn("verify_gvisor_runtime")
        fn_autosafety = _extract_fn("ensure_docker_autosafety")

        res_missing_apt = _run_bash(
            f"command() {{ return 1; }}\n{fn_ensure}\nensure_gvisor_runtime"
        )
        self.assertNotEqual(res_missing_apt.returncode, 0, res_missing_apt.stdout + res_missing_apt.stderr)

        res_verify_absent = _run_bash(
            f"docker() {{ printf '%s\\n' '{{}}'; }}\n{fn_verify}\nverify_gvisor_runtime"
        )
        self.assertNotEqual(res_verify_absent.returncode, 0, res_verify_absent.stdout + res_verify_absent.stderr)

        res_verify_present = _run_bash(
            f"docker() {{ printf '%s\\n' '{{\"runsc\":{{}}}}'; }}\n{fn_verify}\nverify_gvisor_runtime"
        )
        self.assertEqual(res_verify_present.returncode, 0, res_verify_present.stdout + res_verify_present.stderr)

        with tempfile.TemporaryDirectory() as tmpdir:
            posix_tmp = Path(tmpdir).as_posix()
            fn_autosafety_iso = (
                fn_autosafety
                .replace("/etc/docker/daemon.json", f"{posix_tmp}/daemon.json")
                .replace("mkdir -p /etc/docker", f'mkdir -p "{posix_tmp}"')
            )
            res_missing_jq = _run_bash(
                "command() { if [ \"$1\" = \"-v\" ] && [ \"$2\" = \"jq\" ]; then return 1; fi; return 0; }\n"
                f"{fn_autosafety_iso}\nensure_docker_autosafety"
            )
            self.assertNotEqual(res_missing_jq.returncode, 0, res_missing_jq.stdout + res_missing_jq.stderr)

            res_missing_runsc = _run_bash(
                "command() {\n"
                "  if [ \"$1\" = \"-v\" ] && [ \"$2\" = \"jq\" ]; then printf '%s\\n' '/usr/bin/jq'; return 0; fi\n"
                "  if [ \"$1\" = \"-v\" ] && [ \"$2\" = \"runsc\" ]; then return 1; fi\n"
                "  return 1\n"
                "}\n"
                f"{fn_autosafety_iso}\nensure_docker_autosafety"
            )
            self.assertNotEqual(res_missing_runsc.returncode, 0, res_missing_runsc.stdout + res_missing_runsc.stderr)

    def test_sandbox_resolv_conf_ssot_sync_and_update(self) -> None:
        globals_path = REPO_ROOT / "00-echo-scripts" / "echo-globals.sh"
        install_stack_path = REPO_ROOT / "00-echo-scripts" / "install-stack.sh"
        sync_path = REPO_ROOT / "00-echo-scripts" / "echo-sync.sh"
        update_path = REPO_ROOT / "00-echo-scripts" / "echo-update.sh"

        globals_raw = globals_path.read_text(encoding="utf-8")
        install_stack_raw = install_stack_path.read_text(encoding="utf-8")
        sync_raw = sync_path.read_text(encoding="utf-8")
        update_raw = update_path.read_text(encoding="utf-8")

        def _active_lines(text: str) -> str:
            return "\n".join(
                line for line in text.splitlines() if not line.lstrip().startswith("#")
            )

        globals_active = _active_lines(globals_raw)
        install_stack_active = _active_lines(install_stack_raw)
        sync_active = _active_lines(sync_raw)
        update_active = _active_lines(update_raw)

        # SSOT statique : définition unique dans echo-globals.sh + self-healing répertoire
        self.assertIn("ensure_sandbox_resolv_conf()", globals_active)
        self.assertIn('[ -d "$target" ]', globals_active)
        self.assertNotIn("ensure_sandbox_resolv_conf()", install_stack_active)
        self.assertIn("ensure_sandbox_resolv_conf", install_stack_active)

        # Exclusion lors de la synchro 01-config (rsync + fallback find)
        self.assertIn('--exclude="/$exclude_name"', sync_active)
        self.assertIn('! -name "$exclude_name"', sync_active)
        self.assertIn('sync_resource "$dir" "$ECHO_CONFIG" "sandbox-resolv.conf"', sync_active)

        # Rechargement des globals + appel + gestion d'erreur explicite dans echo-update.sh
        self.assertIn('source "$GLOBALS_FILE"', update_active)
        self.assertIn("ensure_sandbox_resolv_conf", update_active)
        self.assertNotIn("docker restart >/dev/null 2>&1", update_active)
        self.assertIn("exit 1", update_active)
        self.assertIn("FAILED_RELOAD", update_active)

        # Validation comportementale Bash
        bash_candidates = [Path(r"C:\Program Files\Git\bin\bash.exe")]
        which_bash = shutil.which("bash")
        if which_bash:
            bash_candidates.append(Path(which_bash))
        bash_exe = next((str(p) for p in bash_candidates if p.is_file()), None)
        if not bash_exe:
            self.skipTest("Bash executable unavailable for shell behavioral checks.")

        def _extract_fn(source: str, name: str) -> str:
            match = re.search(rf"^{re.escape(name)}\(\)\s*\{{.*?^\}}", source, re.MULTILINE | re.DOTALL)
            self.assertIsNotNone(match, f"Missing shell function: {name}")
            return match.group(0)

        def _run_bash(snippet: str) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [bash_exe, "-c", snippet],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
                check=False,
            )

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            resolv_target = tmp_path / "sandbox-resolv.conf"
            resolv_target.mkdir()
            self.assertTrue(resolv_target.is_dir())

            posix_globals = globals_path.as_posix()
            posix_tmp = tmp_path.as_posix()
            res_heal = _run_bash(
                f'set -e\nsource "{posix_globals}"\n'
                f'ECHO_CONFIG="{posix_tmp}"\n'
                "ensure_sandbox_resolv_conf\n"
            )
            self.assertEqual(res_heal.returncode, 0, res_heal.stdout + res_heal.stderr)
            self.assertTrue(resolv_target.is_file(), "sandbox-resolv.conf must be healed into a regular file")
            self.assertFalse(resolv_target.is_symlink())
            content = resolv_target.read_text(encoding="utf-8")
            self.assertTrue(content.strip())
            self.assertIn("options edns0 ndots:0", content)
            self.assertNotIn("nameserver 127.", content)
            self.assertNotIn("nameserver ::1", content)

        fn_sync = _extract_fn(sync_raw, "sync_resource")
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp_path = Path(tmpdir)
            src_dir = tmp_path / "src"
            dest_dir = tmp_path / "dest"
            src_dir.mkdir()
            dest_dir.mkdir()
            (src_dir / "keep.txt").write_text("from-src\n", encoding="utf-8")
            (dest_dir / "sandbox-resolv.conf").write_text("nameserver 1.1.1.1\n", encoding="utf-8")
            (dest_dir / "stale.txt").write_text("old\n", encoding="utf-8")

            posix_src = src_dir.as_posix()
            posix_dest = dest_dir.as_posix()
            res_sync = _run_bash(
                f'set -e\n_HEALED_PATHS=""\n{fn_sync}\n'
                f'sync_resource "{posix_src}" "{posix_dest}" "sandbox-resolv.conf"\n'
            )
            self.assertEqual(res_sync.returncode, 0, res_sync.stdout + res_sync.stderr)
            self.assertTrue((dest_dir / "sandbox-resolv.conf").is_file())
            self.assertEqual(
                (dest_dir / "sandbox-resolv.conf").read_text(encoding="utf-8"),
                "nameserver 1.1.1.1\n",
            )
            self.assertTrue((dest_dir / "keep.txt").is_file())
            self.assertEqual((dest_dir / "keep.txt").read_text(encoding="utf-8"), "from-src\n")
            self.assertFalse((dest_dir / "stale.txt").exists())


class TestDockerSocketProxyL7Policy(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        proxy_path = REPO_ROOT / "31-docker-socket-proxy" / "docker_proxy.py"
        spec = importlib.util.spec_from_file_location("echo_docker_socket_proxy", proxy_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        sys.modules["echo_docker_socket_proxy"] = mod
        spec.loader.exec_module(mod)
        cls.proxy_mod = mod

    def test_unit_policy_allowlist_and_denylist(self) -> None:
        eval_policy = self.proxy_mod.evaluate_policy
        check_name = self.proxy_mod.is_container_name_allowed

        for target in (
            "/_ping",
            "/v1.45/_ping",
            "/version",
            "/containers/json",
            "/v1.45/containers/json?all=1",
            "/system/df",
            "/containers/echo-webui/json",
            "/containers/0123456789abcdef/stats?stream=false",
        ):
            dec = eval_policy("GET", target, [("Host", "proxy")])
            self.assertTrue(dec.allowed, f"GET autorisé bloqué : {target}")
            self.assertIsNone(dec.lookup_mode)

        dec_logs = eval_policy("GET", "/v1.45/containers/bunkerweb/logs?tail=100", [("Host", "proxy")])
        self.assertTrue(dec_logs.allowed)
        self.assertEqual(dec_logs.lookup_mode, "logs_bunkerweb_only")
        self.assertEqual(dec_logs.container_ref, "bunkerweb")

        for target in ("/images/prune", "/v1.45/build/prune"):
            dec = eval_policy("POST", target, [("Host", "proxy")])
            self.assertTrue(dec.allowed, f"POST autorisé bloqué : {target}")

        for action in ("start", "stop", "restart"):
            dec = eval_policy("POST", f"/v1.45/containers/echo-webui/{action}", [("Host", "proxy")])
            self.assertTrue(dec.allowed)
            self.assertEqual(dec.lookup_mode, "lifecycle_echo_stack")

        for method, target in (
            ("POST", "/containers/create"),
            ("POST", "/v1.45/containers/create"),
            ("POST", "/containers/bunkerweb/exec"),
            ("POST", "/exec/abc123/start"),
            ("DELETE", "/containers/echo-webui"),
            ("PUT", "/containers/echo-webui/archive"),
            ("GET", "/containers/../version"),
            ("GET", "/containers/%2e%2e/version"),
            ("GET", "/containers/echo-webui%2fjson"),
            ("GET", "/containers/echo-webui\\json"),
            ("GET", "/images/json"),
            ("POST", "/volumes/create"),
            ("POST", "/networks/create"),
            ("POST", "/swarm/init"),
        ):
            dec = eval_policy(method, target, [("Host", "proxy")])
            self.assertFalse(dec.allowed, f"Route interdite autorisée : {method} {target}")
            self.assertEqual(dec.status_code, 403, f"Code attendu 403 pour {method} {target}")

        # Smuggling : double Content-Length ou Transfer-Encoding sur POST -> 400
        dec_dup_cl = eval_policy(
            "POST",
            "/images/prune",
            [("Content-Length", "0"), ("Content-Length", "0")],
        )
        self.assertFalse(dec_dup_cl.allowed)
        self.assertEqual(dec_dup_cl.status_code, 400)

        dec_chunked = eval_policy(
            "POST",
            "/images/prune",
            [("Transfer-Encoding", "chunked")],
        )
        self.assertFalse(dec_chunked.allowed)
        self.assertEqual(dec_chunked.status_code, 400)

        # Résolution des noms canoniques
        self.assertTrue(check_name("/bunkerweb", "logs_bunkerweb_only"))
        self.assertFalse(check_name("/echo-webui", "logs_bunkerweb_only"))
        self.assertTrue(check_name("/echo-webui", "lifecycle_echo_stack"))
        self.assertTrue(check_name("/bunkerweb", "lifecycle_echo_stack"))
        self.assertTrue(check_name("/bw-autoconf", "lifecycle_echo_stack"))
        self.assertFalse(check_name("/echo-socket-proxy", "lifecycle_echo_stack"))
        self.assertFalse(check_name("/other-app", "lifecycle_echo_stack"))

    async def _send_raw_http(self, port: int, method: str, path: str) -> tuple[int, str]:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            req = f"{method} {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
            writer.write(req.encode("ascii"))
            await writer.drain()
            raw = await reader.read()
        finally:
            writer.close()
            await writer.wait_closed()
        head, _, body = raw.partition(b"\r\n\r\n")
        status_line = head.split(b"\r\n", 1)[0].decode("latin-1")
        status_code = int(status_line.split(" ", 2)[1])
        return status_code, body.decode("utf-8", errors="ignore")

    async def test_integration_loopback_id_to_name_and_allowlist(self) -> None:
        bw_id = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        webui_id = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        proxy_id = "cccccccccccccccccccccccccccccccc"
        id_to_name = {
            bw_id: "/bunkerweb",
            webui_id: "/echo-webui",
            proxy_id: "/echo-socket-proxy",
        }
        seen_upstream_requests: list[str] = []

        async def _fake_docker_daemon(
            reader: asyncio.StreamReader,
            writer: asyncio.StreamWriter,
        ) -> None:
            try:
                head = await reader.readuntil(b"\r\n\r\n")
                first_line = head.split(b"\r\n", 1)[0].decode("latin-1")
                method, target, _ = first_line.split(" ", 2)
                seen_upstream_requests.append(f"{method} {target}")
                clean_path = target.split("?", 1)[0]

                if clean_path == "/_ping":
                    status, body = 200, b"OK"
                elif clean_path.startswith("/containers/") and clean_path.endswith("/json"):
                    cid = clean_path.split("/")[2]
                    if cid in id_to_name:
                        status = 200
                        body = json.dumps({"Id": cid, "Name": id_to_name[cid]}).encode("utf-8")
                    else:
                        status = 404
                        body = b'{"message":"no such container"}'
                elif clean_path.endswith("/logs"):
                    status, body = 200, b"bunkerweb-log-line"
                elif clean_path.endswith("/restart"):
                    status, body = 200, b'{"restarted":true}'
                elif clean_path == "/images/prune":
                    status, body = 200, b'{"SpaceReclaimed":0}'
                else:
                    status, body = 200, b"ok"

                resp = (
                    f"HTTP/1.1 {status} OK\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode("ascii") + body
                writer.write(resp)
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        docker_server = await asyncio.start_server(_fake_docker_daemon, "127.0.0.1", 0)
        docker_port = docker_server.sockets[0].getsockname()[1]

        async def _connector():
            return await asyncio.open_connection("127.0.0.1", docker_port)

        proxy = self.proxy_mod.DockerSocketProxy(upstream_connector=_connector)
        proxy_server = await asyncio.start_server(proxy.handle_client, "127.0.0.1", 0)
        proxy_port = proxy_server.sockets[0].getsockname()[1]

        async with docker_server, proxy_server:
            st, body = await self._send_raw_http(proxy_port, "GET", "/_ping")
            self.assertEqual(st, 200)
            self.assertEqual(body, "OK")

            st, body = await self._send_raw_http(proxy_port, "GET", f"/containers/{bw_id}/logs?tail=10")
            self.assertEqual(st, 200)
            self.assertEqual(body, "bunkerweb-log-line")

            st, _ = await self._send_raw_http(proxy_port, "POST", f"/containers/{webui_id}/restart")
            self.assertEqual(st, 200)

            st, _ = await self._send_raw_http(proxy_port, "POST", "/images/prune")
            self.assertEqual(st, 200)

            # Routes strictement interdites (403)
            for method, path in (
                ("POST", "/containers/create"),
                ("POST", f"/containers/{bw_id}/exec"),
                ("GET", f"/containers/{webui_id}/logs"),
                ("POST", f"/containers/{proxy_id}/restart"),
            ):
                st, body = await self._send_raw_http(proxy_port, method, path)
                self.assertEqual(st, 403, f"Attendu 403 pour {method} {path}, reçu {st}")
                self.assertIn("Forbidden", body)

            # Conteneur inexistant lors de la résolution interne -> 404
            st, _ = await self._send_raw_http(proxy_port, "GET", "/containers/deadbeef00000000/logs")
            self.assertEqual(st, 404)

            self.assertNotIn("POST /containers/create", seen_upstream_requests)
            self.assertNotIn(f"POST /containers/{bw_id}/exec", seen_upstream_requests)
            self.assertNotIn(f"GET /containers/{webui_id}/logs", seen_upstream_requests)
            self.assertNotIn(f"POST /containers/{proxy_id}/restart", seen_upstream_requests)


BUNKERWEB_STACK_PATH = REPO_ROOT / "01-config" / "bunkerweb-stack.yml"


class TestCryptoHardening(unittest.TestCase):
    """Verifie le durcissement BunkerWeb (>= 1.6.20) / TLS 1.3 PQC et SSH RSA-3072."""

    def test_bunkerweb_stack_images_and_tls_pqc(self):
        with open(BUNKERWEB_STACK_PATH, "r", encoding="utf-8") as f:
            manifest = yaml.safe_load(f)

        services = manifest["services"]
        expected_curve = "X25519MLKEM768:SecP384r1MLKEM1024:secp384r1"
        seen_tags: set[str] = set()

        for svc_name in ("bunkerweb", "bw-autoconf", "bw-scheduler"):
            svc = services[svc_name]
            image = svc["image"]
            m_tag = re.search(r":(\d+\.\d+\.\d+)$", image)
            self.assertIsNotNone(m_tag, f"{svc_name} doit epingler un tag semver explicite (reçu: {image})")
            tag = m_tag.group(1)
            ver_tuple = tuple(int(p) for p in tag.split("."))
            self.assertGreaterEqual(ver_tuple, (1, 6, 20), f"{svc_name} doit utiliser BunkerWeb >= 1.6.20 (reçu: {tag})")
            seen_tags.add(tag)
            env = svc["environment"]
            self.assertEqual(env.get("SSL_PROTOCOLS"), "TLSv1.3")
            self.assertEqual(env.get("SSL_ECDH_CURVE"), expected_curve)

        self.assertEqual(len(seen_tags), 1, f"Tags BunkerWeb divergents entre services: {sorted(seen_tags)}")

        forbidden_prefixes = ("bunkerweb.SSL_PROTOCOLS=", "bunkerweb.SSL_ECDH_CURVE=")
        forbidden_keys = ("bunkerweb.SSL_PROTOCOLS", "bunkerweb.SSL_ECDH_CURVE")
        for svc_name, svc in services.items():
            labels = svc.get("labels") or []
            if isinstance(labels, dict):
                for key in labels:
                    self.assertNotIn(
                        key,
                        forbidden_keys,
                        f"Label interdit sur {svc_name}: {key}",
                    )
            else:
                for label in labels:
                    label_str = str(label)
                    for prefix in forbidden_prefixes:
                        self.assertFalse(
                            label_str.startswith(prefix),
                            f"Label interdit sur {svc_name}: {label_str}",
                        )

    def test_ssh_tunnel_generates_rsa_3072_key(self):
        if OWUI_LIBS_DIR not in sys.path:
            sys.path.insert(0, OWUI_LIBS_DIR)

        from echo_ssh_tunnel import EchoSSHTunnelServer

        keygen_calls = []

        class _FakeSSHServer:
            pass

        class _FakeSSHServerSession:
            pass

        class _FakeServer:
            def close(self):
                pass

            async def wait_closed(self):
                pass

        def _fake_generate_private_key(*args, **kwargs):
            keygen_calls.append((args, kwargs))
            return object()

        async def _fake_create_server(*args, **kwargs):
            return _FakeServer()

        fake_asyncssh = types.SimpleNamespace(
            SSHServer=_FakeSSHServer,
            SSHServerSession=_FakeSSHServerSession,
            DISC_BY_APPLICATION=11,
            generate_private_key=_fake_generate_private_key,
            create_server=_fake_create_server,
        )

        async def _run():
            server = EchoSSHTunnelServer(8020, 8024, 8025, 8034, timeout=5)
            await server.start()
            try:
                pass
            finally:
                await server.stop()

        with patch.dict(sys.modules, {"asyncssh": fake_asyncssh}):
            asyncio.run(_run())

        self.assertEqual(len(keygen_calls), 1)
        args, kwargs = keygen_calls[0]
        self.assertEqual(args, ("ssh-rsa",))
        self.assertEqual(kwargs.get("key_size"), 3072)

    def test_qdrant_server_and_client_alignment(self):
        """Verifie echo-qdrant >= v1.20.4 et l'absence de qdrant-client cote echo-webui (Hard-Fork Lot 1)."""
        stack_path = REPO_ROOT / "01-config" / "stack-echo.yml"
        with open(stack_path, "r", encoding="utf-8") as f:
            stack = yaml.safe_load(f)

        qdrant_image = stack["services"]["echo-qdrant"]["image"]
        m_srv = re.fullmatch(r"qdrant/qdrant:v(\d+)\.(\d+)\.(\d+)", qdrant_image)
        self.assertIsNotNone(m_srv, f"Image echo-qdrant invalide ou non epinglee: {qdrant_image}")
        srv_ver = tuple(int(p) for p in m_srv.groups())
        self.assertGreaterEqual(srv_ver, (1, 20, 4), f"echo-qdrant doit utiliser >= v1.20.4 (reçu: {qdrant_image})")

        req_path = REPO_ROOT / "16-docker-echo-webui" / "backend" / "requirements.txt"
        req_matches = re.findall(
            r"(?im)^qdrant-client\b",
            req_path.read_text(encoding="utf-8"),
        )
        self.assertEqual(req_matches, [], f"qdrant-client doit etre absent de requirements.txt (reçu: {req_matches})")

        toml_path = REPO_ROOT / "16-docker-echo-webui" / "pyproject.toml"
        self.assertFalse(toml_path.exists(), "pyproject.toml Open WebUI doit être supprimé en V7")

    def test_v7_field_hardening_scripts_and_middleware(self) -> None:
        """Valide le durcissement terrain V7 (generate_secret, shallow sync, update reconcile, embedding, middleware)."""
        globals_raw = (REPO_ROOT / "00-echo-scripts" / "echo-globals.sh").read_text(encoding="utf-8")
        sync_raw = (REPO_ROOT / "00-echo-scripts" / "echo-sync.sh").read_text(encoding="utf-8")
        update_raw = (REPO_ROOT / "00-echo-scripts" / "echo-update.sh").read_text(encoding="utf-8")
        stack_raw = (REPO_ROOT / "01-config" / "stack-echo.yml").read_text(encoding="utf-8")
        mw_raw = (
            REPO_ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "middlewares.py"
        ).read_text(encoding="utf-8")

        def _active(text: str) -> str:
            return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))

        sync_active = _active(sync_raw)
        self.assertIn(
            'git fetch --depth 1 origin "+refs/heads/${TARGET_BRANCH}:refs/remotes/origin/${TARGET_BRANCH}"',
            sync_active,
        )
        self.assertIn(
            'git clone --depth 1 --single-branch --branch "$TARGET_BRANCH"',
            sync_active,
        )
        self.assertNotRegex(sync_active, r"(?m)^\s*git fetch origin\s*$")

        update_active = _active(update_raw)
        self.assertIn("compute_compose_env_hash", update_active)
        self.assertIn("_ECHO_UPDATE_PRE_HASH", update_active)
        self.assertIn("compute_echo_detected_origins", update_active)
        self.assertIn("up -d --no-build --remove-orphans", update_active)

        stack = yaml.safe_load(stack_raw)
        embed_hc = stack["services"]["echo-embedding"]["healthcheck"]
        self.assertEqual(embed_hc["start_period"], "1500s")
        self.assertEqual(embed_hc["retries"], 20)

        mw_active = _active(mw_raw)
        self.assertNotIn("echo-dev-session", mw_active)
        self.assertIn("secrets.token_urlsafe(32)", mw_active)

        bash_candidates = [Path(r"C:\Program Files\Git\bin\bash.exe")]
        which_bash = shutil.which("bash")
        if which_bash:
            bash_candidates.append(Path(which_bash))
        bash_exe = next((str(p) for p in bash_candidates if p.is_file()), None)
        if not bash_exe:
            self.skipTest("Bash executable unavailable for generate_secret behavioral checks.")

        fn_match = re.search(
            r"^generate_secret\(\)\s*\{.*?^\}", globals_raw, re.MULTILINE | re.DOTALL
        )
        self.assertIsNotNone(fn_match, "Missing shell function: generate_secret")
        fn_body = fn_match.group(0)

        with tempfile.TemporaryDirectory() as tmpdir:
            env_file = Path(tmpdir) / ".env"
            env_posix = env_file.as_posix()
            snippet = (
                "set -euo pipefail\n"
                f'ECHO_ENV_FILE="{env_posix}"\n'
                f'ECHO_ENV_SYMLINK="{env_posix}.link"\n'
                f"{fn_body}\n"
                'generate_secret "SEC_64" 64 >/dev/null\n'
                'generate_secret "SEC_128" 128 >/dev/null\n'
                'if generate_secret "BAD_ZERO" 0 >/dev/null 2>&1; then exit 41; fi\n'
                'if generate_secret "BAD_STR" abc >/dev/null 2>&1; then exit 42; fi\n'
            )
            res = subprocess.run(
                [bash_exe, "-c", snippet],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
                check=False,
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            lines = dict(
                line.split("=", 1) for line in env_file.read_text(encoding="utf-8").splitlines() if "=" in line
            )
            self.assertRegex(lines.get("SEC_64", ""), r"^[A-Za-z0-9]{64}$")
            self.assertRegex(lines.get("SEC_128", ""), r"^[A-Za-z0-9]{128}$")
            self.assertNotIn("BAD_ZERO", lines)
            self.assertNotIn("BAD_STR", lines)


if __name__ == "__main__":
    unittest.main()
