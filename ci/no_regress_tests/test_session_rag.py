# -*- coding: utf-8 -*-
"""Tests unitaires : outil search_sessions_context, contrats stricts, pagination Qdrant et guide memory_and_rag."""

from __future__ import annotations

import inspect
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
from pydantic import create_model

from _test_isolation import ModuleIsolationGuard  # noqa: E402

import asyncio
import io
import json
import logging
import types
import uuid

REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = str(REPO_ROOT / "14-owui-libs")
TOOLS_DIR = str(REPO_ROOT / "12-owui-tools")
for _p in (LIBS_DIR, TOOLS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

_ISOLATION_GUARD = ModuleIsolationGuard()

import echo_core  # noqa: E402
from echo_constants import ECHO_SUBAGENT_CONTEXT  # noqa: E402
from echo_tool_guides import EchoToolGuidesManager  # noqa: E402
import echo_session_clone as esc  # noqa: E402
from echo_constants import SESSION_RAG_CONVERSATION_SOURCE_ID as SRC  # noqa: E402
import memory_and_rag_tool  # noqa: E402


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


for _p in (LIBS_DIR, TOOLS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)


USER_CTX = {"id": "user-1"}
META_CTX = {"chat_id": "chat-1"}


def _ts(year: int, month: int, day: int, hour: int = 12, minute: int = 0) -> int:
    return int(datetime(year, month, day, hour, minute, tzinfo=timezone.utc).timestamp())


class FakeQdrantClient:
    """Mock httpx.AsyncClient simulant Qdrant (/scroll, /points, /search)."""

    def __init__(self, points_db=None, scroll_404=False):
        self.points_db = list(points_db or [])
        self.scroll_404 = scroll_404
        self.requests = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def _filter_points(self, must_filters):
        out = []
        for pt in self.points_db:
            pay = pt["payload"]
            ok = True
            for cond in must_filters or []:
                if "key" in cond and "match" in cond:
                    val = pay.get(cond["key"])
                    m = cond["match"]
                    if "value" in m and val != m["value"]:
                        ok = False
                        break
                    if "any" in m and val not in m["any"]:
                        ok = False
                        break
                elif "key" in cond and "range" in cond:
                    val = pay.get(cond["key"], 0)
                    rng = cond["range"]
                    if "gte" in rng and val < rng["gte"]:
                        ok = False
                        break
                    if "lte" in rng and val > rng["lte"]:
                        ok = False
                        break
            if ok:
                out.append(pt)
        return out

    async def post(self, url: str, json: dict = None, **kwargs):
        self.requests.append((url, json or {}))
        payload = json or {}

        if url.endswith("/points/scroll"):
            if self.scroll_404:
                return httpx.Response(404, json={"status": "not_found"})
            must = (payload.get("filter") or {}).get("must") or []
            filtered = self._filter_points(must)
            limit = int(payload.get("limit") or 256)
            offset = int(payload.get("offset") or 0)
            slice_pts = filtered[offset: offset + limit]
            next_off = offset + limit if (offset + limit) < len(filtered) else None
            with_payload = payload.get("with_payload")

            def _project(pt):
                p = pt["payload"]
                if isinstance(with_payload, list):
                    p = {k: p[k] for k in with_payload if k in p}
                return {"id": pt["id"], "payload": p}

            return httpx.Response(
                200,
                json={"result": {"points": [_project(x) for x in slice_pts], "next_page_offset": next_off}},
            )

        if url.endswith("/points"):
            ids = set(payload.get("ids") or [])
            with_payload = payload.get("with_payload")
            matched = []
            for pt in self.points_db:
                if pt["id"] in ids:
                    p = pt["payload"]
                    if isinstance(with_payload, list):
                        p = {k: p[k] for k in with_payload if k in p}
                    matched.append({"id": pt["id"], "payload": p})
            return httpx.Response(200, json={"result": matched})

        if url.endswith("/points/search"):
            must = (payload.get("filter") or {}).get("must") or []
            filtered = self._filter_points(must)
            threshold = float(payload.get("score_threshold") or 0.0)
            limit = int(payload.get("limit") or 20)
            res = [
                {"id": pt["id"], "score": pt.get("score", 0.75), "payload": pt["payload"]}
                for pt in filtered
                if pt.get("score", 0.75) >= threshold
            ][:limit]
            return httpx.Response(200, json={"result": res})

        return httpx.Response(500, text="Unexpected Qdrant route")


class TestSearchSessionsContext(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tools = memory_and_rag_tool.Tools()
        self.aec_patch = patch.object(echo_core, "_drain_tool_aec_events", return_value="")
        self.aec_patch.start()

    def tearDown(self):
        self.aec_patch.stop()

    def test_t1_signature_and_openapi_schema(self):
        sig = inspect.signature(self.tools.search_sessions_context)
        fields = {}
        internal = {"self", "__user__", "__metadata__", "__event_emitter__", "__event_call__"}
        for name, param in sig.parameters.items():
            if name in internal:
                continue
            ann = param.annotation if param.annotation is not inspect.Parameter.empty else str
            default = ... if param.default is inspect.Parameter.empty else param.default
            fields[name] = (ann, default)

        model = create_model("SearchSessionsContextArgs", **fields)
        schema = model.model_json_schema()

        self.assertEqual(schema.get("required"), ["mode"])
        props = schema["properties"]
        self.assertEqual(props["mode"]["enum"], ["inventory", "chronological", "semantic"])

        certainty_enum = props["certainty_level"]["enum"]
        self.assertEqual(certainty_enum, ["BROAD", "STANDARD", "STRICT", "EXACT", "COSINE"])
        self.assertEqual(props["certainty_level"]["default"], "STANDARD")

        sort_enums = [item["enum"] for item in props["sort_order"]["anyOf"] if "enum" in item][0]
        self.assertEqual(sort_enums, ["cosine_desc", "newest_first", "oldest_first"])

        for opt_field in ("query", "cosine_threshold", "sort_order", "source_id", "tag", "start_date", "end_date"):
            self.assertIsNone(props[opt_field]["default"])
        self.assertEqual(props["max_fragments"]["default"], 10)
        self.assertEqual(props["global_search"]["default"], False)

    async def test_t2_strict_contract_rejections_no_qdrant_call(self):
        fake_qdrant = FakeQdrantClient()
        invalid_cases = [
            {"mode": "bad"},
            {"mode": "inventory", "max_fragments": 0},
            {"mode": "semantic", "certainty_level": "low", "query": "test"},
            {"mode": "semantic", "certainty_level": "COSINE", "query": "test"},
            {"mode": "semantic", "certainty_level": "COSINE", "cosine_threshold": 1.2, "query": "test"},
            {"mode": "semantic", "certainty_level": "COSINE", "cosine_threshold": -0.1, "query": "test"},
            {"mode": "semantic", "certainty_level": "STANDARD", "cosine_threshold": 0.4, "query": "test"},
            {"mode": "semantic"},
            {"mode": "semantic", "query": "   "},
            {"mode": "chronological", "query": "x"},
            {"mode": "chronological", "sort_order": "cosine_desc"},
            {"mode": "chronological", "cosine_threshold": 0.4},
            {"mode": "inventory", "query": "x"},
            {"mode": "inventory", "sort_order": "newest_first"},
            {"mode": "inventory", "certainty_level": "BROAD"},
            {"mode": "inventory", "start_date": "not-a-date"},
            {"mode": "inventory", "start_date": "2026-11-10", "end_date": "2026-11-01"},
        ]

        with patch.object(memory_and_rag_tool, "get_internal_http_client", return_value=fake_qdrant):
            for kwargs in invalid_cases:
                res = await self.tools.search_sessions_context(
                    __user__=USER_CTX, __metadata__=META_CTX, **kwargs
                )
                self.assertEqual(res["status"]["status"], "error", f"Échec rejet pour {kwargs}: {res}")
                self.assertTrue(res["text"].startswith("❌"), f"Préfixe ❌ absent pour {kwargs}: {res}")
                for forbidden in ("utilisez", "passez", "omettez", " vous ", " tu "):
                    self.assertNotIn(forbidden, res["text"].lower(), f"Violation PAS ({forbidden}) pour {kwargs}: {res['text']}")

        self.assertEqual(len(fake_qdrant.requests), 0, "Aucun appel Qdrant ne doit avoir lieu sur erreur de contrat")

    async def test_t3_inventory_multipage_and_404(self):
        pts = []
        base_ts = _ts(2026, 10, 21, 9, 0)
        end_ts = _ts(2026, 11, 6, 18, 30)
        for i in range(300):
            ts_val = base_ts + i * ((end_ts - base_ts) // 299)
            if i == 0:
                ts_val = base_ts
                txt = "Premier message historique du 21 octobre sur Radiall."
            elif i == 299:
                ts_val = end_ts
                txt = "Dernier échange du 6 novembre sur la synthèse."
            else:
                txt = f"Fragment intermédiaire numéro {i}."
            pts.append({
                "id": f"conv-{i}",
                "payload": {
                    "user_id": "user-1",
                    "chat_id": "chat-1",
                    "source_id": "conversation_history",
                    "timestamp": ts_val,
                    "chunk_index": i,
                    "tags": ["rag"],
                    "text": txt,
                },
            })
        pts.append({
            "id": "pdf-1",
            "payload": {
                "user_id": "user-1",
                "chat_id": "chat-1",
                "source_id": "fiche_radiall.pdf",
                "timestamp": _ts(2026, 10, 25, 14, 0),
                "chunk_index": 0,
                "tags": ["doc"],
                "text": "Spécification connecteur Radiall haute fréquence.",
            },
        })

        fake_qdrant = FakeQdrantClient(points_db=pts)
        with (
            patch.object(memory_and_rag_tool, "get_internal_http_client", return_value=fake_qdrant),
            patch.object(memory_and_rag_tool.EchoCompactionEngine, "load_active_branch_ids", return_value=[]),
        ):
            res = await self.tools.search_sessions_context(
                mode="inventory", __user__=USER_CTX, __metadata__=META_CTX
            )

        self.assertEqual(res["status"]["status"], "success")
        md = res["text"]
        self.assertIn("**300 fragments**", md)
        self.assertIn("2026-10-21T09:00:00Z", md)
        self.assertIn("2026-11-06T18:30:00Z", md)
        self.assertIn("Plus ancien [2026-10-21T09:00:00Z]", md)
        self.assertIn("Plus récent [2026-11-06T18:30:00Z]", md)
        self.assertIn("`fiche_radiall.pdf`** — **1 fragment**", md)

        scroll_reqs = [r for r in fake_qdrant.requests if r[0].endswith("/points/scroll")]
        self.assertEqual(len(scroll_reqs), 2)
        for _, body in scroll_reqs:
            self.assertIs(body["with_vector"], False)
            self.assertNotIn("text", body["with_payload"])

        hydrate_reqs = [r for r in fake_qdrant.requests if r[0].endswith("/points")]
        self.assertEqual(len(hydrate_reqs), 1)
        self.assertEqual(set(hydrate_reqs[0][1]["ids"]), {"conv-0", "conv-299", "pdf-1"})

        # Test 404 collection absente
        fake_404 = FakeQdrantClient(scroll_404=True)
        with (
            patch.object(memory_and_rag_tool, "get_internal_http_client", return_value=fake_404),
            patch.object(memory_and_rag_tool.EchoCompactionEngine, "load_active_branch_ids", return_value=[]),
        ):
            res_404 = await self.tools.search_sessions_context(
                mode="inventory", __user__=USER_CTX, __metadata__=META_CTX
            )
        self.assertEqual(res_404["status"]["status"], "success")
        self.assertIn("Aucune ressource indexée trouvée.", res_404["text"])

    async def test_t4_chronological_order_filters_dedup_and_limit(self):
        same_ts = _ts(2026, 11, 6, 10, 0)
        pts = [
            {
                "id": "oct-1",
                "payload": {
                    "user_id": "user-1", "chat_id": "chat-1",
                    "source_id": "conversation_history", "timestamp": _ts(2026, 10, 21, 8, 0),
                    "chunk_index": 0, "text": "Message octobre initial.",
                },
            },
            {
                "id": "nov-c0",
                "payload": {
                    "user_id": "user-1", "chat_id": "chat-1",
                    "source_id": "conversation_history", "timestamp": same_ts,
                    "chunk_index": 0, "text": "Première partie du tour novembre (chunk 0) : cadrage initial.",
                },
            },
            {
                "id": "nov-c1",
                "payload": {
                    "user_id": "user-1", "chat_id": "chat-1",
                    "source_id": "conversation_history", "timestamp": same_ts,
                    "chunk_index": 1, "text": "Seconde partie du tour novembre (chunk 1) : synthèse finale et métriques.",
                },
            },
            {
                "id": "nov-dup",
                "payload": {
                    "user_id": "user-1", "chat_id": "chat-1",
                    "source_id": "conversation_history", "timestamp": _ts(2026, 11, 5, 10, 0),
                    "chunk_index": 0, "text": "Première partie du tour novembre (chunk 0) : cadrage initial.",
                },
            },
            {
                "id": "other-src",
                "payload": {
                    "user_id": "user-1", "chat_id": "chat-1",
                    "source_id": "autre_doc.md", "timestamp": _ts(2026, 11, 6, 15, 0),
                    "chunk_index": 0, "text": "Autre source hors filtre.",
                },
            },
        ]

        fake_qdrant = FakeQdrantClient(points_db=pts)
        with (
            patch.object(memory_and_rag_tool, "get_internal_http_client", return_value=fake_qdrant),
            patch.object(memory_and_rag_tool.EchoCompactionEngine, "load_active_branch_ids", return_value=[]),
        ):
            res_old = await self.tools.search_sessions_context(
                mode="chronological", sort_order="oldest_first",
                source_id="conversation_history", start_date="2026-10-01", end_date="2026-11-06",
                max_fragments=2, __user__=USER_CTX, __metadata__=META_CTX,
            )
            res_new = await self.tools.search_sessions_context(
                mode="chronological", sort_order="newest_first",
                source_id="conversation_history", __user__=USER_CTX, __metadata__=META_CTX,
            )

        self.assertIn("Message octobre initial.", res_old["text"])
        self.assertNotIn("Autre source hors filtre.", res_old["text"])
        self.assertEqual(res_old["text"].count("**Source `conversation_history`"), 2)

        txt_new = res_new["text"]
        pos_c0 = txt_new.index("Première partie du tour novembre (chunk 0)")
        pos_c1 = txt_new.index("Seconde partie du tour novembre (chunk 1)")
        self.assertLess(pos_c0, pos_c1)
        self.assertEqual(txt_new.count("Première partie du tour novembre (chunk 0)"), 1)

    async def test_t5_semantic_thresholds_sorting_branch_and_sub_sid(self):
        pts = [
            {
                "id": "s1", "score": 0.45,
                "payload": {
                    "user_id": "user-1", "chat_id": "chat-1", "message_id": "m1",
                    "source_id": "conversation_history", "timestamp": _ts(2026, 10, 22, 11, 0),
                    "chunk_index": 0, "text": "Extrait ancien score 0.45.",
                },
            },
            {
                "id": "s2", "score": 0.78,
                "payload": {
                    "user_id": "user-1", "chat_id": "chat-1", "message_id": "m2",
                    "source_id": "conversation_history", "timestamp": _ts(2026, 11, 3, 14, 30),
                    "chunk_index": 0, "text": "Extrait récent score 0.78.",
                },
            },
        ]

        fake_qdrant = FakeQdrantClient(points_db=pts)
        token = ECHO_SUBAGENT_CONTEXT.set({"is_subagent": True, "sub_sid": "sub_42"})
        try:
            with (
                patch.object(memory_and_rag_tool, "get_internal_http_client", return_value=fake_qdrant),
                patch.object(memory_and_rag_tool.echo_rag, "generate_embedding", return_value=[0.1, 0.2]),
                patch.object(memory_and_rag_tool.EchoCompactionEngine, "load_active_branch_ids", return_value=["m1", "m2"]),
            ):
                res_std = await self.tools.search_sessions_context(
                    mode="semantic", query="radiall", certainty_level="STANDARD",
                    __user__=USER_CTX, __metadata__=META_CTX,
                )
                res_cos = await self.tools.search_sessions_context(
                    mode="semantic", query="radiall", certainty_level="COSINE", cosine_threshold=0.40,
                    sort_order="oldest_first", __user__=USER_CTX, __metadata__=META_CTX,
                )
        finally:
            ECHO_SUBAGENT_CONTEXT.reset(token)

        self.assertIn("Extrait récent score 0.78.", res_std["text"])
        self.assertNotIn("Extrait ancien score 0.45.", res_std["text"])
        self.assertIn("**Source `conversation_history` (Score: 0.78 | 2026-11-03T14:30:00Z)**", res_std["text"])

        self.assertIn("Extrait ancien score 0.45.", res_cos["text"])
        self.assertLess(res_cos["text"].index("2026-10-22"), res_cos["text"].index("2026-11-03"))

        search_reqs = [r for r in fake_qdrant.requests if r[0].endswith("/points/search")]
        self.assertEqual(search_reqs[0][1]["score_threshold"], 0.52)
        self.assertEqual(search_reqs[1][1]["score_threshold"], 0.40)

        must_filters = search_reqs[0][1]["filter"]["must"]
        self.assertTrue(any("should" in f and any(s.get("key") == "sub_sid" for s in f["should"]) for f in must_filters))
        self.assertTrue(any("should" in f and any(s.get("key") == "message_id" for s in f["should"]) for f in must_filters))

    async def test_t6_save_session_context_and_tool_guide(self):
        with patch.object(memory_and_rag_tool.echo_rag, "index_text_in_ephemeral_rag", return_value=(4, None)):
            res = await self.tools.save_session_context(
                text="Contenu de test", source_id="note_test",
                __user__=USER_CTX, __metadata__=META_CTX,
            )
        self.assertEqual(res["status"]["status"], "success")
        self.assertNotIn("search_session_context", res["text"])
        self.assertIn("4 fragments", res["text"])

        guides = EchoToolGuidesManager.load_all_guides(force_reload=True)
        idx = EchoToolGuidesManager.get_hierarchical_index()
        guide = EchoToolGuidesManager.format_guides_for_targets(["search_sessions_context"])
        self.assertIn("memory_and_rag", guides)
        self.assertIn(guides["memory_and_rag"]["version"], idx)
        self.assertIn(guides["memory_and_rag"]["updated_at"], idx)
        self.assertIn("cosine_threshold", guide)
        self.assertIn("YYYY-MM-DDTHH:MM:SSZ", guide)


if __name__ == "__main__":
    unittest.main(verbosity=2)


FILTERS_DIR = str(REPO_ROOT / "11-owui-filters")


for _p in (LIBS_DIR, FILTERS_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)


VEC = [0.1] * 8
LIVE_290 = {f"m{i}" for i in range(290)}


def _mk_pts(n: int, start: int) -> list[dict]:
    return [
        {
            "id": f"p{start + i}",
            "vector": VEC,
            "payload": {
                "user_id": "u",
                "chat_id": "old",
                "source_id": SRC,
                "text": "t",
                "timestamp": 1000 + i,
                "message_id": f"m{start + i}",
            },
        }
        for i in range(n)
    ]


def _pages_300() -> list[tuple[list[dict], str | None]]:
    p = _mk_pts(300, 0)
    return [(p[:256], "off1"), (p[256:], None)]


class _FakeQdrant:
    """Qdrant simulé : scroll paginé, upsert, count."""

    def __init__(self, pages, scroll_status=None, upsert_status=None, count_override=None, count_status=None):
        self.pages = pages
        self.scroll_status = list(scroll_status or [])
        self.upsert_status = list(upsert_status or [])
        self.count_override = count_override
        self.count_status = count_status
        self.scroll_calls = 0
        self.upserts: list[tuple[int, list[dict]]] = []
        self.count_calls = 0
        self.stored: dict[str, dict] = {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        path = req.url.path
        if path.endswith("/points/scroll"):
            self.scroll_calls += 1
            if self.scroll_status:
                st = self.scroll_status.pop(0)
                if st != 200:
                    return httpx.Response(st, text="scroll-err")
            idx = 1 if body.get("offset") else 0
            pts, nxt = self.pages[idx]
            return httpx.Response(200, json={"result": {"points": pts, "next_page_offset": nxt}})
        if path.endswith("/points/count"):
            self.count_calls += 1
            if self.count_status:
                return httpx.Response(self.count_status, text="count-err")
            n = self.count_override if self.count_override is not None else len(self.stored)
            return httpx.Response(200, json={"result": {"count": n}})
        st = self.upsert_status.pop(0) if self.upsert_status else 200
        self.upserts.append((st, body["points"]))
        if st != 200:
            return httpx.Response(st, text="upsert-err")
        for p in body["points"]:
            self.stored[p["id"]] = p
        return httpx.Response(200, json={"result": {}})


class TestSessionRagCopy(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._sleeps: list[float] = []
        self._log_buf = io.StringIO()
        self._log_handler = logging.StreamHandler(self._log_buf)
        self._log_handler.setLevel(logging.DEBUG)
        self._root_logger = logging.getLogger()
        self._orig_level = self._root_logger.level
        self._root_logger.addHandler(self._log_handler)
        self._root_logger.setLevel(logging.DEBUG)

        async def _fake_sleep(d: float) -> None:
            self._sleeps.append(d)

        self._orig_async_client = httpx.AsyncClient
        self._asyncio_patch = patch.object(
            esc, "asyncio", types.SimpleNamespace(sleep=_fake_sleep)
        )
        self._asyncio_patch.start()

    def tearDown(self) -> None:
        self._asyncio_patch.stop()
        self._root_logger.removeHandler(self._log_handler)
        self._root_logger.setLevel(self._orig_level)

    async def _run_copy(self, q: _FakeQdrant, live: set[str] | None = None):
        real_ac = self._orig_async_client

        self._log_buf.seek(0)
        self._log_buf.truncate()
        self._sleeps.clear()
        async with real_ac(transport=httpx.MockTransport(q)) as fake_client:
            with patch.object(esc, "get_internal_http_client", return_value=fake_client):
                return await esc.duplicate_session_rag(
                    "u",
                    "old",
                    "new",
                    cutoff_ts=None,
                    live_msg_ids=LIVE_290 if live is None else live,
                    anchor_msg_id="anchor",
                )

    def test_qdrant_modules_use_internal_http_pool(self) -> None:
        targets = (
            REPO_ROOT / "14-owui-libs" / "echo_rag.py",
            REPO_ROOT / "14-owui-libs" / "echo_ingestion.py",
            REPO_ROOT / "14-owui-libs" / "echo_session_clone.py",
            REPO_ROOT / "16-docker-echo-webui" / "backend" / "echo_server" / "echo" / "channels_service.py",
        )
        for path in targets:
            src = path.read_text(encoding="utf-8")
            self.assertNotIn("httpx.AsyncClient(", src, str(path))
            self.assertIn("get_internal_http_client()", src, str(path))

    async def test_t1_full_paginated_copy_uuid5_and_count(self) -> None:
        q = _FakeQdrant(_pages_300())
        r = await self._run_copy(q)
        pts = [p for _, b in q.upserts for p in b]
        ids_ok = all(
            p["id"] == str(uuid.uuid5(uuid.NAMESPACE_DNS, f"new_{p_src}"))
            for p, p_src in zip(pts, [f"p{i}" for i in range(290)])
        )
        pay_ok = all(
            p["payload"]["chat_id"] == "new" and p["payload"]["message_id"] == "anchor"
            for p in pts
        )
        ts_ok = [p["payload"]["timestamp"] for p in pts] == [1000 + i for i in range(290)]
        batches = [len(b) for _, b in q.upserts]

        self.assertEqual(r.cloned, 290)
        self.assertEqual(r.eligible, 290)
        self.assertEqual(r.scanned, 300)
        self.assertEqual(r.failed, 0)
        self.assertTrue(r.complete)
        self.assertEqual(r.error, "")
        self.assertLessEqual(max(batches), 64)
        self.assertEqual(sum(batches), 290)
        self.assertTrue(ids_ok)
        self.assertTrue(pay_ok)
        self.assertTrue(ts_ok)
        self.assertEqual(q.count_calls, 1)

    async def test_t2_transient_upsert_503_retries_and_succeeds(self) -> None:
        q = _FakeQdrant(_pages_300(), upsert_status=[503])
        r = await self._run_copy(q)
        self.assertTrue(r.complete)
        self.assertEqual(r.cloned, 290)
        self.assertEqual(r.failed, 0)
        self.assertEqual(self._sleeps, [1])
        self.assertEqual(q.upserts[0][0], 503)
        self.assertEqual(len(q.upserts[0][1]), len(q.upserts[1][1]))

    async def test_t3_persistent_upsert_503_records_partial_failure(self) -> None:
        q = _FakeQdrant(_pages_300(), upsert_status=[503, 503, 503])
        r = await self._run_copy(q)
        self.assertEqual(r.failed, 64)
        self.assertEqual(r.cloned, 226)
        self.assertFalse(r.complete)
        self.assertIn("503", r.error)
        self.assertEqual(self._sleeps[:2], [1, 2])
        self.assertIn("en échec", self._log_buf.getvalue())

    async def test_t4_scroll_400_aborts_without_retry(self) -> None:
        q = _FakeQdrant(_pages_300(), scroll_status=[400])
        r = await self._run_copy(q)
        self.assertEqual(q.scroll_calls, 1)
        self.assertFalse(r.complete)
        self.assertEqual(r.cloned, 0)
        self.assertIn("400", r.error)
        self.assertEqual(self._sleeps, [])

    async def test_t5_scroll_404_treated_as_empty_complete(self) -> None:
        q = _FakeQdrant(_pages_300(), scroll_status=[404])
        r = await self._run_copy(q)
        self.assertEqual(r.eligible, 0)
        self.assertTrue(r.complete)
        self.assertEqual(r.cloned, 0)
        self.assertEqual(q.scroll_calls, 1)
        self.assertEqual(q.count_calls, 0)
        self.assertEqual(r.error, "")

    async def test_t6_count_mismatch_marks_incomplete(self) -> None:
        q = _FakeQdrant(_pages_300(), count_override=100)
        r = await self._run_copy(q)
        self.assertFalse(r.complete)
        self.assertEqual(r.cloned, 290)
        self.assertTrue(r.error.startswith("Comptage de contrôle :"))
        self.assertIn("100/290", r.error)

    async def test_t7_conversation_rag_filter_inflight_retry_and_error(self) -> None:
        calls: list[dict] = []
        store: set[str] = set()
        marks: list[str] = []
        behavior_holder: dict = {"fn": None}

        async def _fake_index(**kw):
            calls.append(kw)
            return await behavior_holder["fn"](**kw)

        class _FakeSM:
            def __init__(self, user_id=None, chat_id=None, **k):
                pass

            def is_message_embedded(self, m):
                return m in store

            def mark_message_embedded(self, m):
                marks.append(m)
                store.add(m)

        stub_sm = types.ModuleType("echo_state_manager")
        stub_sm.EchoStateManager = _FakeSM

        msgs = []
        for i in range(3):
            msgs += [
                {"id": f"U{i}", "role": "user", "content": f"q{i}", "timestamp": 1700000000 + i},
                {"id": f"A{i}", "role": "assistant", "content": f"a{i}", "timestamp": 1700000001 + i},
            ]

        with patch.dict(sys.modules, {"echo_state_manager": stub_sm}):
            sys.modules.pop("conversation_rag_filter", None)
            import conversation_rag_filter as crf

            with patch.object(crf.echo_rag, "index_text_in_ephemeral_rag", side_effect=_fake_index):
                f = crf.Filter()
                user = {"id": "u"}

                def _reset() -> None:
                    calls.clear()
                    store.clear()
                    marks.clear()
                    crf._RAG_INFLIGHT.clear()

                async def _settle() -> None:
                    await asyncio.sleep(0.05)

                # a) échec (0, "err") : aucun marquage, in-flight libéré
                _reset()

                async def _b_fail(**kw):
                    return (0, "err")

                behavior_holder["fn"] = _b_fail
                await f.outlet({"messages": msgs[:2]}, __user__=user, __metadata__={"chat_id": "c7"})
                await _settle()
                self.assertEqual(marks, [])
                self.assertFalse(crf._RAG_INFLIGHT)
                self.assertEqual(len(calls), 1)

                # b) outlet suivant : même tour ré-indexé, succès (2, "") => marquage du seed
                async def _b_ok(**kw):
                    return (2, "")

                behavior_holder["fn"] = _b_ok
                await f.outlet({"messages": msgs[:4]}, __user__=user, __metadata__={"chat_id": "c7"})
                await _settle()
                seeds_b = [c["unique_seed"] for c in calls[1:]]
                self.assertEqual(marks, ["A0", "A1"])
                self.assertEqual(seeds_b, ["A0", "A1"])

                # c) outlet concurrent : tâche en vol => aucune 2e tâche ; marquage à la libération
                _reset()
                gate = asyncio.Event()

                async def _b_gate(**kw):
                    await gate.wait()
                    return (2, "")

                behavior_holder["fn"] = _b_gate
                await f.outlet({"messages": msgs[:2]}, __user__=user, __metadata__={"chat_id": "c8"})
                await _settle()
                await f.outlet({"messages": msgs[:2]}, __user__=user, __metadata__={"chat_id": "c8"})
                await _settle()
                self.assertEqual(len(calls), 1)
                self.assertEqual(marks, [])
                self.assertEqual(set(crf._RAG_INFLIGHT), {"c8:A0"})
                gate.set()
                await _settle()
                self.assertEqual(marks, ["A0"])
                self.assertFalse(crf._RAG_INFLIGHT)

                # d) exception levée dans la tâche : aucun marquage, in-flight libéré, erreur journalisée
                _reset()
                self._log_buf.seek(0)
                self._log_buf.truncate()

                async def _b_raise(**kw):
                    raise RuntimeError("boom-index")

                behavior_holder["fn"] = _b_raise
                await f.outlet({"messages": msgs[:2]}, __user__=user, __metadata__={"chat_id": "c9"})
                await _settle()
                self.assertEqual(marks, [])
                self.assertFalse(crf._RAG_INFLIGHT)
                self.assertIn("boom-index", self._log_buf.getvalue())

            sys.modules.pop("conversation_rag_filter", None)


if __name__ == "__main__":
    unittest.main(verbosity=2)


if __name__ == "__main__":
    unittest.main()
