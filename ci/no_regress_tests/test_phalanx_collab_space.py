# -*- coding: utf-8 -*-
"""Tests unitaires : espace collaboratif sandbox/<group_id>/ et RAG local partagé intra-Phalange (phx_*)."""

from __future__ import annotations

import asyncio
import importlib.util
import inspect
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TOOLS_DIR = REPO_ROOT / "12-owui-tools"
if str(LIBS_DIR) not in sys.path:
    sys.path.insert(0, str(LIBS_DIR))


def _load_tool_module(name: str, filename: str):
    """Charge un module d'outil de 12-owui-tools de manière déterministe."""
    if name in sys.modules:
        return sys.modules[name]
    mod_path = TOOLS_DIR / filename
    spec = importlib.util.spec_from_file_location(name, str(mod_path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


from _test_isolation import ModuleIsolationGuard  # noqa: E402
from echo_constants import CODEX_WORKSPACE_SANDBOX, ECHO_SUBAGENT_CONTEXT  # noqa: E402
from echo_paths import scope_subagent_sandbox_path  # noqa: E402
import echo_prompts  # noqa: E402
import echo_rag  # noqa: E402
import echo_sftp  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


class _FakeHttpResponse:
    """Réponse HTTP minimale pour mocker Qdrant sans réseau."""

    def __init__(self, status_code: int = 200, payload: dict | None = None, text: str = "ok"):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text

    def json(self) -> dict:
        return self._payload


class _FakeAsyncClient:
    """Client httpx.AsyncClient factice capturant les payloads JSON émis."""

    def __init__(self, capture: list[tuple[str, dict]], responses: dict[str, _FakeHttpResponse] | None = None):
        self._capture = capture
        self._responses = responses or {}

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def put(self, url: str, json: dict | None = None, **kwargs):
        self._capture.append((url, json or {}))
        return self._responses.get(url, _FakeHttpResponse(200, {"status": "ok"}))

    async def post(self, url: str, json: dict | None = None, **kwargs):
        self._capture.append((url, json or {}))
        for suffix, resp in self._responses.items():
            if url.endswith(suffix):
                return resp
        return _FakeHttpResponse(200, {"result": []})


class TestScopeSubagentSandboxPath(unittest.TestCase):
    """Couvre le routage collaboratif phx_* et l'étanchéité inter-Phalanges."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox_root = self._tmp.name
        # Fichiers réels pour vérifier allow_existing et l'étanchéité inter-Phalanges.
        beta_file = Path(self.sandbox_root) / "phx_beta" / "notes" / "secret.md"
        beta_file.parent.mkdir(parents=True, exist_ok=True)
        beta_file.write_text("secret beta", encoding="utf-8")

        common_file = Path(self.sandbox_root) / "common.txt"
        common_file.write_text("shared root", encoding="utf-8")

        alpha_priv = Path(self.sandbox_root) / "coh_alpha_01" / "alpha_prive.txt"
        alpha_priv.parent.mkdir(parents=True, exist_ok=True)
        alpha_priv.write_text("private alpha", encoding="utf-8")

    def tearDown(self):
        self._tmp.cleanup()

    def test_phalanx_member_read_and_write(self):
        self.assertEqual(
            scope_subagent_sandbox_path(
                "phx_alpha/notes/h1.md",
                sub_sid="h1",
                sandbox_root=self.sandbox_root,
                for_write=True,
                allow_existing=False,
                group_id="phx_alpha",
            ),
            "phx_alpha/notes/h1.md",
        )
        self.assertEqual(
            scope_subagent_sandbox_path(
                "phx_alpha/shared/spec.json",
                sub_sid="h1",
                sandbox_root=self.sandbox_root,
                for_write=True,
                allow_existing=False,
                group_id="phx_alpha",
            ),
            "phx_alpha/shared/spec.json",
        )
        self.assertEqual(
            scope_subagent_sandbox_path(
                "phx_alpha/notes/h2.md",
                sub_sid="h1",
                sandbox_root=self.sandbox_root,
                for_write=False,
                group_id="phx_alpha",
            ),
            "phx_alpha/notes/h2.md",
        )
        self.assertEqual(
            scope_subagent_sandbox_path(
                "phx_alpha",
                sub_sid="h1",
                sandbox_root=self.sandbox_root,
                for_write=False,
                group_id="phx_alpha",
            ),
            "phx_alpha",
        )
        self.assertEqual(
            scope_subagent_sandbox_path(
                "notes/h1.md",
                sub_sid="h1",
                sandbox_root=self.sandbox_root,
                for_write=True,
                allow_existing=False,
                group_id="phx_alpha",
            ),
            "h1/notes/h1.md",
        )

    def test_cross_phalanx_write_isolation_and_root_fallback(self):
        # Membre phx_alpha : écriture dans phx_beta bloquée explicitement (allow_existing=False et True).
        for allow_existing in (False, True):
            with self.assertRaises(ValueError) as ctx:
                scope_subagent_sandbox_path(
                    "phx_beta/notes/secret.md",
                    sub_sid="h1",
                    sandbox_root=self.sandbox_root,
                    for_write=True,
                    allow_existing=allow_existing,
                    group_id="phx_alpha",
                )
            self.assertIn("phx_alpha", str(ctx.exception))
        # Sous-agent hors Phalange : écriture dans phx_beta bloquée explicitement.
        with self.assertRaises(ValueError):
            scope_subagent_sandbox_path(
                "phx_beta/notes/secret.md",
                sub_sid="h1",
                sandbox_root=self.sandbox_root,
                for_write=True,
                allow_existing=True,
                group_id="",
            )
        # Écriture dans l'espace privé d'un autre sub_sid connu : rejet explicite.
        for allow_existing in (True, False):
            with self.assertRaises(ValueError):
                scope_subagent_sandbox_path(
                    "coh_alpha_01/alpha_prive.txt",
                    sub_sid="coh_externe_01",
                    sandbox_root=self.sandbox_root,
                    for_write=True,
                    allow_existing=allow_existing,
                    known_sub_sids=["coh_alpha_01", "coh_externe_01"],
                )
        # Lecture libre Niveau 1 conservée sur l'espace privé d'un autre sous-agent.
        self.assertEqual(
            scope_subagent_sandbox_path(
                "coh_alpha_01/alpha_prive.txt",
                sub_sid="coh_externe_01",
                sandbox_root=self.sandbox_root,
                for_write=False,
                known_sub_sids=["coh_alpha_01", "coh_externe_01"],
            ),
            "coh_alpha_01/alpha_prive.txt",
        )
        # Fichier existant racine hors phx_* et hors sub_sid connu : comportement historique préservé.
        self.assertEqual(
            scope_subagent_sandbox_path(
                "common.txt",
                sub_sid="h1",
                sandbox_root=self.sandbox_root,
                for_write=True,
                allow_existing=True,
                group_id="",
                known_sub_sids=["coh_alpha_01", "h1"],
            ),
            "common.txt",
        )

    def test_non_phalanx_and_malformed_group_id_rejected(self):
        # Conseil Delphi (sans préfixe phx_) : isolé sous h1/.
        self.assertEqual(
            scope_subagent_sandbox_path(
                "arch_review/notes.md",
                sub_sid="h1",
                sandbox_root=self.sandbox_root,
                for_write=True,
                group_id="arch_review",
            ),
            "h1/arch_review/notes.md",
        )
        # Traversée dans group_id : rejetée explicitement (phx_alpha traité comme espace étranger).
        with self.assertRaises(ValueError):
            scope_subagent_sandbox_path(
                "phx_alpha/notes/h1.md",
                sub_sid="h1",
                sandbox_root=self.sandbox_root,
                for_write=True,
                group_id="../phx_alpha",
            )
        with self.assertRaises(ValueError):
            scope_subagent_sandbox_path(
                "phx_alpha/notes/h1.md",
                sub_sid="h1",
                sandbox_root=self.sandbox_root,
                for_write=True,
                group_id="phx_alpha/../../x",
            )


class TestPropagationCodexSandboxSftp(unittest.TestCase):
    """Vérifie les signatures SFTP et la propagation automatique de group_id dans les outils."""

    def test_sftp_signatures_accept_group_id(self):
        for fn in (
            echo_sftp._sftp_download_directory_to_codex,
            echo_sftp.sftp_download_to_codex,
            echo_sftp.sftp_upload_from_codex,
        ):
            sig = inspect.signature(fn)
            self.assertIn("group_id", sig.parameters, f"{fn.__name__} doit accepter group_id")
            self.assertEqual(sig.parameters["group_id"].default, "")

    def test_codex_and_executor_propagation(self):
        codex_mod = _load_tool_module("echo_test_phx_codex_tool", "echo_codex_tool.py")
        exec_mod = _load_tool_module("echo_test_phx_code_executor_tool", "code_executor_tool.py")

        with tempfile.TemporaryDirectory() as tmp_dir:
            fake_repo = types.SimpleNamespace(workspace=CODEX_WORKSPACE_SANDBOX, repo_path=tmp_dir)
            token = ECHO_SUBAGENT_CONTEXT.set(
                {"is_subagent": True, "sub_sid": "h1", "group_id": "phx_alpha"}
            )
            try:
                resolved = codex_mod.Tools._scope_sandbox_path(
                    fake_repo,
                    "phx_alpha/notes/h1.md",
                    for_write=True,
                    allow_existing=False,
                )
                self.assertEqual(resolved, "phx_alpha/notes/h1.md")

                with mock.patch.object(exec_mod, "_get_sandbox_dir", return_value=tmp_dir):
                    self.assertEqual(
                        exec_mod._resolve_sandbox_file_path(
                            "u1", "c1", "h1", "phx_alpha/run.py", group_id="phx_alpha"
                        ),
                        "phx_alpha/run.py",
                    )
                    self.assertEqual(
                        exec_mod._resolve_sandbox_file_path(
                            "u1", "c1", "h1", "local.py", group_id="phx_alpha"
                        ),
                        "local.py",
                    )
                    Path(tmp_dir, "h1").mkdir(parents=True, exist_ok=True)
                    Path(tmp_dir, "h1", "local.py").write_text("print(1)", encoding="utf-8")
                    self.assertEqual(
                        exec_mod._resolve_sandbox_file_path(
                            "u1", "c1", "h1", "local.py", group_id="phx_alpha"
                        ),
                        "h1/local.py",
                    )

                alpha_priv = Path(tmp_dir) / "coh_alpha_01" / "alpha_prive.txt"
                alpha_priv.parent.mkdir(parents=True, exist_ok=True)
                alpha_priv.write_text("private alpha", encoding="utf-8")
                fake_hub = types.SimpleNamespace(
                    _list_known_sub_sids=lambda *_a, **_kw: ["coh_alpha_01", "h1"]
                )
                with mock.patch.dict(sys.modules, {"echo_subagent_hub": fake_hub}):
                    with self.assertRaises(ValueError):
                        codex_mod.Tools._scope_sandbox_path(
                            fake_repo,
                            "coh_alpha_01/alpha_prive.txt",
                            for_write=True,
                            allow_existing=True,
                            state=object(),
                            chat_id="c1",
                        )
            finally:
                ECHO_SUBAGENT_CONTEXT.reset(token)

        # Arite de _resolve_sandbox_identity inchangée (3 éléments).
        self.assertEqual(len(exec_mod._resolve_sandbox_identity({"id": "u1"}, {"chat_id": "c1"})), 3)


class TestRagPhalanxSharing(unittest.TestCase):
    """Vérifie le marquage group_id à l'indexation et le filtrage lecture/suppression Qdrant."""

    def _run_index_with_ctx(self, sub_ctx: dict) -> dict:
        captured: list[tuple[str, dict]] = []
        token = ECHO_SUBAGENT_CONTEXT.set(sub_ctx)
        try:
            with (
                mock.patch.object(
                    echo_rag,
                    "get_internal_http_client",
                    return_value=_FakeAsyncClient(captured),
                ),
                mock.patch.object(
                    echo_rag,
                    "ensure_session_rag_collection",
                    new=mock.AsyncMock(return_value=(True, "")),
                ),
                mock.patch.object(
                    echo_rag,
                    "generate_embedding",
                    new=mock.AsyncMock(return_value=[0.1, 0.2, 0.3]),
                ),
            ):
                count, err = asyncio.run(
                    echo_rag.index_text_in_ephemeral_rag(
                        distillate="Note collaborative de test.",
                        source_id="src_note_1",
                        uid="user_1",
                        chat_id="chat_1",
                        __user__={"id": "user_1"},
                        __metadata__={"chat_id": "chat_1"},
                    )
                )
        finally:
            ECHO_SUBAGENT_CONTEXT.reset(token)

        self.assertEqual(err, "")
        self.assertEqual(count, 1)
        self.assertEqual(len(captured), 1)
        _, upsert_json = captured[0]
        return upsert_json["points"][0]["payload"]

    def test_index_payload_group_id_gating(self):
        phx_payload = self._run_index_with_ctx(
            {"is_subagent": True, "sub_sid": "h1", "group_id": "phx_alpha"}
        )
        self.assertEqual(phx_payload.get("sub_sid"), "h1")
        self.assertEqual(phx_payload.get("group_id"), "phx_alpha")

        council_payload = self._run_index_with_ctx(
            {"is_subagent": True, "sub_sid": "h1", "group_id": "council_1"}
        )
        self.assertEqual(council_payload.get("sub_sid"), "h1")
        self.assertNotIn("group_id", council_payload)

        solo_payload = self._run_index_with_ctx(
            {"is_subagent": True, "sub_sid": "h1", "group_id": None}
        )
        self.assertEqual(solo_payload.get("sub_sid"), "h1")
        self.assertNotIn("group_id", solo_payload)

    def _run_search(self, sub_ctx: dict, *, global_search: bool = False, tag: str | None = None) -> list:
        mem_mod = _load_tool_module("echo_test_phx_memory_rag_tool", "memory_and_rag_tool.py")
        tools = mem_mod.Tools()
        captured: list[tuple[str, dict]] = []
        fake_client = _FakeAsyncClient(
            captured,
            responses={"/points/search": _FakeHttpResponse(200, {"result": []})},
        )
        fake_chats = types.SimpleNamespace(
            get_chat_list_by_user_id_and_tag_name=mock.AsyncMock(
                return_value=[types.SimpleNamespace(id="chat_tag_1")]
            )
        )
        token = ECHO_SUBAGENT_CONTEXT.set(sub_ctx)
        try:
            with (
                mock.patch.object(mem_mod, "get_internal_http_client", return_value=fake_client),
                mock.patch.object(mem_mod, "Chats", fake_chats),
                mock.patch.object(
                    mem_mod, "resolve_active_channel_context", return_value=None
                ),
                mock.patch.object(
                    mem_mod.echo_rag,
                    "generate_embedding",
                    new=mock.AsyncMock(return_value=[0.1, 0.2, 0.3]),
                ),
                mock.patch.object(
                    mem_mod.EchoCompactionEngine,
                    "load_active_branch_ids",
                    new=mock.AsyncMock(return_value=set()),
                ),
            ):
                asyncio.run(
                    tools.search_sessions_context(
                        mode="semantic",
                        query="architecture",
                        global_search=global_search,
                        tag=tag,
                        __user__={"id": "user_1"},
                        __metadata__={"chat_id": "chat_1"},
                    )
                )
        finally:
            ECHO_SUBAGENT_CONTEXT.reset(token)

        search_calls = [payload for url, payload in captured if url.endswith("/points/search")]
        self.assertEqual(len(search_calls), 1)
        return search_calls[0]["filter"]["must"]

    @staticmethod
    def _extract_sub_should(must_filters: list) -> list:
        for cond in must_filters:
            if isinstance(cond, dict) and "should" in cond:
                return cond["should"]
        raise AssertionError("Clause 'should' de filtrage sub_sid introuvable")

    def test_search_sessions_context_group_visibility(self):
        # Local phx_alpha : voit sub_sid vide, h1 et group_id="phx_alpha".
        must_local = self._run_search(
            {"is_subagent": True, "sub_sid": "h1", "group_id": "phx_alpha"}
        )
        should_local = self._extract_sub_should(must_local)
        self.assertIn({"is_empty": {"key": "sub_sid"}}, should_local)
        self.assertIn({"key": "sub_sid", "match": {"value": "h1"}}, should_local)
        self.assertIn({"key": "group_id", "match": {"value": "phx_alpha"}}, should_local)

        # Conseil Delphi (sans phx_) : pas de group_id.
        must_council = self._run_search(
            {"is_subagent": True, "sub_sid": "h1", "group_id": "council_1"}
        )
        should_council = self._extract_sub_should(must_council)
        self.assertFalse(any(c.get("key") == "group_id" for c in should_council))

        # global_search=True : pas de group_id.
        must_global = self._run_search(
            {"is_subagent": True, "sub_sid": "h1", "group_id": "phx_alpha"},
            global_search=True,
        )
        should_global = self._extract_sub_should(must_global)
        self.assertFalse(any(c.get("key") == "group_id" for c in should_global))

        # tag renseigné : pas de group_id.
        must_tag = self._run_search(
            {"is_subagent": True, "sub_sid": "h1", "group_id": "phx_alpha"},
            tag="projet",
        )
        should_tag = self._extract_sub_should(must_tag)
        self.assertFalse(any(c.get("key") == "group_id" for c in should_tag))

    def test_delete_session_context_source_strict_sub_sid_isolation(self):
        mem_mod = _load_tool_module("echo_test_phx_memory_rag_tool", "memory_and_rag_tool.py")
        tools = mem_mod.Tools()
        captured: list[tuple[str, dict]] = []
        fake_client = _FakeAsyncClient(
            captured,
            responses={
                "/points/count": _FakeHttpResponse(200, {"result": {"count": 2}}),
                "/points/delete": _FakeHttpResponse(200, {"status": "ok"}),
            },
        )
        token = ECHO_SUBAGENT_CONTEXT.set(
            {"is_subagent": True, "sub_sid": "h1", "group_id": "phx_alpha"}
        )
        try:
            with mock.patch.object(mem_mod, "get_internal_http_client", return_value=fake_client):
                res = asyncio.run(
                    tools.delete_session_context_source(
                        source_id="src_note_1",
                        __user__={"id": "user_1"},
                        __metadata__={"chat_id": "chat_1"},
                    )
                )
        finally:
            ECHO_SUBAGENT_CONTEXT.reset(token)

        self.assertEqual(res["status"]["status"], "success")
        count_calls = [payload for url, payload in captured if url.endswith("/points/count")]
        delete_calls = [payload for url, payload in captured if url.endswith("/points/delete")]
        self.assertEqual(len(count_calls), 1)
        self.assertEqual(len(delete_calls), 1)

        for payload in (count_calls[0], delete_calls[0]):
            must = payload["filter"]["must"]
            self.assertIn({"key": "sub_sid", "match": {"value": "h1"}}, must)
            self.assertNotIn("group_id", str(payload))


class TestPromptsCoherence(unittest.TestCase):
    """Vérifie le formatage des prompts Phalange et la mention de sandbox/<phx>/ et notes/."""

    def test_phalanx_prompts_mention_collab_space(self):
        sys_prompt = echo_prompts.SYS_ORCHESTRATOR_PHALANX.format(
            phalanx_id="phx_alpha",
            default_worker_model="MODEL_APOLLO:medium",
            max_depth=3,
            current_time="2026-12-21T09:00:00Z",
        )
        ctx_prompt = echo_prompts.TPL_ORCHESTRATOR_PHALANX_CONTEXT.format(
            group_id="phx_alpha",
            grade_label="Hoplite",
            depth=2,
            max_depth=3,
            parent_label="Strategist",
            command_rights="",
        )
        for text in (sys_prompt, ctx_prompt):
            self.assertIn("sandbox/phx_alpha/", text)
            self.assertIn("notes/", text)


if __name__ == "__main__":
    unittest.main()
