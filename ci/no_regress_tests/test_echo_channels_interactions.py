# -*- coding: utf-8 -*-
"""Tests des indicateurs non-lu / cité des Canaux ECHO (channels_service v6.30.2.2).

Réutilise le chargeur du Lot 3 (`TestEchoChannelsLot3EndToEnd.setUp` : SQLite réel + doubles
`Chats._chat_transaction`, `AccessGrants`, `EchoWindowManager` réel) sans hériter de ses tests.
Les dépendances lourdes de publication (historique, scellement, debounce, LLM) sont mockées.
"""

from __future__ import annotations

import asyncio
import sys
import time
import types
import unittest
from pathlib import Path
from typing import Any, Dict
from unittest import mock

from fastapi import FastAPI, HTTPException

import json
REPO_ROOT = next(p for p in Path(__file__).resolve().parents if (p / "VERSION").is_file())
LIBS_DIR = REPO_ROOT / "14-owui-libs"
TESTS_DIR = Path(__file__).resolve().parent

for _p in (str(LIBS_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from _test_isolation import ModuleIsolationGuard  # noqa: E402

_ISOLATION_GUARD = ModuleIsolationGuard()


import test_echo_channels_lifecycle as lot3  # noqa: E402


def setUpModule() -> None:
    _ISOLATION_GUARD.snapshot()


def tearDownModule() -> None:
    _ISOLATION_GUARD.restore()


OLD = 1_000  # curseur de lecture ancien (secondes epoch) pour éviter la collision « même seconde »


class TestUnreadFlagsPure(unittest.TestCase):
    """(a) `_unread_flags` : fonction pure."""

    def setUp(self) -> None:
        lot3.TestEchoChannelsLot3EndToEnd.setUp(self)
        self.flags = self.mods.service._unread_flags

    def test_a1_unread_when_newer_and_other_author(self) -> None:
        self.assertEqual(self.flags({"last_message_at": 200, "last_message_uid": "B"}, {"last_read_at": 100}, "A"), (True, False))

    def test_a2_not_unread_when_author_is_me(self) -> None:
        self.assertEqual(self.flags({"last_message_at": 200, "last_message_uid": "A"}, {"last_read_at": 100}, "A"), (False, False))

    def test_a3_not_unread_when_lm_le_lr(self) -> None:
        for lm in (100, 50):
            with self.subTest(lm=lm):
                self.assertEqual(self.flags({"last_message_at": lm, "last_message_uid": "B"}, {"last_read_at": 100}, "A"), (False, False))

    def test_a4_mention_unread(self) -> None:
        self.assertEqual(
            self.flags({"last_message_at": 200, "last_message_uid": "B"}, {"last_read_at": 100, "last_mention_at": 150}, "A"),
            (True, True),
        )
        # mention antérieure ou égale au curseur de lecture : non cité
        self.assertEqual(self.flags({}, {"last_read_at": 100, "last_mention_at": 100}, "A"), (False, False))
        self.assertEqual(self.flags({}, {"last_read_at": 100, "last_mention_at": 90}, "A"), (False, False))

    def test_a5_missing_or_none_fields(self) -> None:
        self.assertEqual(self.flags({}, {}, "A"), (False, False))
        self.assertEqual(self.flags({"last_message_at": None, "last_message_uid": None}, {"last_read_at": None, "last_mention_at": None}, "A"), (False, False))

    def test_a6_echo0_message_uid_none_is_unread_for_everyone(self) -> None:
        self.assertEqual(self.flags({"last_message_at": 200, "last_message_uid": None}, {"last_read_at": 100}, "A"), (True, False))

    def test_a7_legacy_channel_without_last_read_at(self) -> None:
        # Comportement documenté : canal antérieur au lot (pas de last_read_at) -> non-lu dès le premier message.
        self.assertEqual(self.flags({"last_message_at": 200, "last_message_uid": "B"}, {}, "A"), (True, False))


class _ChannelBase(unittest.TestCase):
    def setUp(self) -> None:
        lot3.TestEchoChannelsLot3EndToEnd.setUp(self)
        self.svc = self.mods.service
        self.Chats = self.mods.Chats

    async def _make_channel(self) -> str:
        """Wil (master, joined), Marie + Bob (joined), Alice (pending)."""
        st = await self.svc.create_channel(master_user=self.wil, title="Salon NL", invite_user_ids=None)
        cid = st["channel_id"]
        await self.svc.invite_members(self.wil, cid, [self.marie.id, self.bob.id, self.alice.id])
        await self.svc.respond_to_invite(self.marie, cid, accept=True)
        await self.svc.respond_to_invite(self.bob, cid, accept=True)
        return cid

    async def _meta(self, cid: str) -> Dict[str, Any]:
        chat = await self.Chats.get_chat_by_id(cid)
        return chat.meta["channel"]

    async def _updated_at(self, cid: str) -> int:
        return (await self.Chats.get_chat_by_id(cid)).updated_at

    def _set_updated_at(self, cid: str, value: int) -> None:
        self.store.conn.execute("UPDATE chat SET updated_at = ? WHERE id = ?", (value, cid))
        self.store.conn.commit()

    async def _age_read_cursors(self, cid: str) -> None:
        def _mut(meta: dict) -> dict:
            for e in meta["channel"]["members"].values():
                if e.get("status") == "joined":
                    e["last_read_at"] = OLD
            return meta

        await self.svc._update_chat_meta_atomic(cid, _mut, touch=False)


class TestUpdateMetaTouch(_ChannelBase):
    """(b) `_update_chat_meta_atomic(touch=...)`."""

    def test_b_touch_false_keeps_updated_at_touch_true_changes_it(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            self._set_updated_at(cid, OLD)

            def _mut(meta: dict) -> dict:
                meta["channel"]["x_probe"] = 1
                return meta

            await self.svc._update_chat_meta_atomic(cid, _mut, touch=False)
            self.assertEqual(await self._updated_at(cid), OLD)
            self.assertEqual((await self._meta(cid))["x_probe"], 1)  # la mutation est bien persistée

            await self.svc._update_chat_meta_atomic(cid, _mut)  # défaut touch=True
            self.assertGreater(await self._updated_at(cid), OLD)

            self._set_updated_at(cid, OLD)
            await self.svc._update_chat_meta_atomic(cid, _mut, touch=True)
            self.assertGreater(await self._updated_at(cid), OLD)

        asyncio.run(_run())

    def test_b2_unknown_chat_returns_none(self) -> None:
        async def _run() -> None:
            self.assertIsNone(await self.svc._update_chat_meta_atomic("nope", lambda m: m, touch=False))

        asyncio.run(_run())


class TestRecordActivity(_ChannelBase):
    """(c) `_record_channel_activity`."""

    def test_c1_meta_keys_membership_rules_and_ws_push(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            q = {u.id: self.wm.subscribe(u.id, f"t_{u.id}") for u in (self.wil, self.marie, self.bob, self.alice)}
            for qq in q.values():
                lot3._drain_queue(qq)

            before = int(time.time())
            # mentions : l'auteur (wil), Marie (joined), Alice (pending), un non-membre
            await self.svc._record_channel_activity(
                cid, self.wil.id, {self.wil.id, self.marie.id, self.alice.id, "uid_stranger"}
            )
            ch = await self._meta(cid)
            self.assertGreaterEqual(ch["last_message_at"], before)
            self.assertEqual(ch["last_message_uid"], self.wil.id)
            members = ch["members"]
            self.assertIn("last_mention_at", members[self.marie.id])
            self.assertNotIn("last_mention_at", members[self.wil.id])  # pas l'auteur
            self.assertNotIn("last_mention_at", members[self.alice.id])  # pas un pending
            self.assertNotIn("uid_stranger", members)  # pas de création de membre fantôme
            self.assertNotIn("last_mention_at", members[self.bob.id])

            ev = {uid: [e for e in lot3._drain_queue(qq) if e.get("type") == "echo_channel_activity"] for uid, qq in q.items()}
            self.assertEqual(ev[self.wil.id], [])  # auteur : aucun push
            self.assertEqual(ev[self.alice.id], [])  # pending : aucun push
            self.assertEqual(len(ev[self.marie.id]), 1)
            self.assertEqual(len(ev[self.bob.id]), 1)
            m = ev[self.marie.id][0]
            self.assertEqual(m["channel_id"], cid)
            self.assertEqual(m["last_message_at"], ch["last_message_at"])
            self.assertEqual(m["last_message_uid"], self.wil.id)
            self.assertIs(m["mentioned"], True)
            self.assertIs(ev[self.bob.id][0]["mentioned"], False)

        asyncio.run(_run())

    def test_c2_author_none_notifies_all_joined(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            q = {u.id: self.wm.subscribe(u.id, f"t_{u.id}") for u in (self.wil, self.marie, self.bob)}
            await self.svc._record_channel_activity(cid, None, set())
            ch = await self._meta(cid)
            self.assertIsNone(ch["last_message_uid"])
            for uid, qq in q.items():
                evs = [e for e in lot3._drain_queue(qq) if e.get("type") == "echo_channel_activity"]
                self.assertEqual(len(evs), 1, uid)
                self.assertIs(evs[0]["mentioned"], False)

        asyncio.run(_run())

    def test_c3_ws_failure_does_not_raise_and_meta_is_persisted(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            wm = mock.MagicMock()
            wm.send_to_user = mock.AsyncMock(side_effect=RuntimeError("ws down"))
            with mock.patch.object(self.svc, "get_window_manager", return_value=wm):
                await self.svc._record_channel_activity(cid, self.wil.id, {self.marie.id})
            self.assertEqual(wm.send_to_user.await_count, 2)  # marie + bob, malgré l'échec
            self.assertIn("last_mention_at", (await self._meta(cid))["members"][self.marie.id])

        asyncio.run(_run())

    def test_c4_never_raises_on_meta_failure_or_unknown_channel(self) -> None:
        async def _run() -> None:
            await self.svc._record_channel_activity("nope", "u", {"x"})  # canal inconnu
            with mock.patch.object(self.svc, "_update_chat_meta_atomic", mock.AsyncMock(side_effect=RuntimeError("db"))):
                await self.svc._record_channel_activity("any", "u", set())

        asyncio.run(_run())

    def test_c5_does_not_touch_partner_chats(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            pcid = (await self._meta(cid))["members"][self.marie.id]["partner_chat_id"]
            self._set_updated_at(pcid, OLD)
            await self.svc._record_channel_activity(cid, self.wil.id, {self.marie.id})
            pchat = await self.Chats.get_chat_by_id(pcid)
            self.assertEqual(pchat.updated_at, OLD)
            self.assertNotIn("last_message_at", (pchat.meta or {}).get("channel", {}) or {})

        asyncio.run(_run())


class TestMarkRead(_ChannelBase):
    """(d) `mark_channel_read` + (e) listing."""

    def test_d_mark_read_sets_cursor_without_touching_updated_at(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            await self._age_read_cursors(cid)
            self._set_updated_at(cid, OLD)
            before = int(time.time())
            res = await self.svc.mark_channel_read(self.marie, cid)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["channel_id"], cid)
            self.assertGreaterEqual(res["last_read_at"], before)
            ch = await self._meta(cid)
            self.assertEqual(ch["members"][self.marie.id]["last_read_at"], res["last_read_at"])
            self.assertEqual(ch["members"][self.bob.id]["last_read_at"], OLD)  # seul le demandeur
            self.assertEqual(await self._updated_at(cid), OLD)  # touch=False

        asyncio.run(_run())

    def test_d2_non_joined_or_non_member_rejected(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            stranger = self.store.seed_user("uid_stranger", "Stranger")
            for who in (self.alice, stranger):  # pending, non-membre
                with self.subTest(who=who.id):
                    with self.assertRaises(HTTPException) as ctx:
                        await self.svc.mark_channel_read(who, cid)
                    self.assertEqual(ctx.exception.status_code, 403)
            ch = await self._meta(cid)
            self.assertNotIn("last_read_at", ch["members"][self.alice.id])
            with self.assertRaises(HTTPException):
                await self.svc.mark_channel_read(self.marie, "nope")

        asyncio.run(_run())

    def test_e_listing_exposes_unread_mention_unread_last_message_at(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            ch0 = await self._meta(cid)
            for uid in (self.wil.id, self.marie.id, self.bob.id):  # create_channel / accept posent last_read_at
                self.assertIsInstance(ch0["members"][uid].get("last_read_at"), int, uid)

            await self._age_read_cursors(cid)
            lst = await self.svc.list_user_channels_and_invites(self.marie.id)
            row = next(c for c in lst["channels"] if c["channel_id"] == cid)
            self.assertEqual((row["unread"], row["mention_unread"], row["last_message_at"]), (False, False, None))

            await self.svc._record_channel_activity(cid, self.wil.id, {self.marie.id})
            ch = await self._meta(cid)
            rows = {}
            for u in (self.wil, self.marie, self.bob):
                lst = await self.svc.list_user_channels_and_invites(u.id)
                rows[u.id] = next(c for c in lst["channels"] if c["channel_id"] == cid)
            self.assertEqual((rows[self.marie.id]["unread"], rows[self.marie.id]["mention_unread"]), (True, True))
            self.assertEqual((rows[self.bob.id]["unread"], rows[self.bob.id]["mention_unread"]), (True, False))
            self.assertEqual((rows[self.wil.id]["unread"], rows[self.wil.id]["mention_unread"]), (False, False))
            for r in rows.values():
                self.assertEqual(r["last_message_at"], ch["last_message_at"])

            await self.svc.mark_channel_read(self.marie, cid)
            lst = await self.svc.list_user_channels_and_invites(self.marie.id)
            row = next(c for c in lst["channels"] if c["channel_id"] == cid)
            self.assertEqual((row["unread"], row["mention_unread"]), (False, False))

        asyncio.run(_run())


class TestPostHooks(_ChannelBase):
    """(f) post_human_channel_message, (g) interact_with_partner_echo, Écho #0, (h) routeur."""

    def _post_patches(self) -> Dict[str, Any]:
        svc = self.svc
        mocks = {
            "append": mock.AsyncMock(return_value={"parentId": None}),
            "seal": mock.MagicMock(),
            "emit": mock.AsyncMock(),
            "arm": mock.MagicMock(),
        }
        for name, target in (
            ("append", "_append_message_to_chat_history"),
            ("seal", "seal_silent_channel_message"),
            ("emit", "_emit_chat_messages_to_room"),
            ("arm", "_arm_channel_debounce"),
        ):
            p = mock.patch.object(svc, target, mocks[name])
            p.start()
            self.addCleanup(p.stop)
        return mocks

    async def _post(self, user: Any, cid: str, content: str) -> Dict[str, Any]:
        req = mock.MagicMock()
        req.app = FastAPI()
        return await self.svc.post_human_channel_message(req, user, cid, content=content)

    def test_f1_mentions_forwarded_with_author(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            self._post_patches()
            rec = mock.AsyncMock()
            with mock.patch.object(self.svc, "_record_channel_activity", rec):
                await self._post(self.marie, cid, "Salut <@U:uid_bob|Bob> tu peux regarder ?")
            rec.assert_awaited_once_with(cid, "uid_marie", {"uid_bob"})

        asyncio.run(_run())

    def test_f2_no_user_mention_gives_empty_set(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            self._post_patches()
            for text in ("Salut @Bob", "<@M:echo_orchestrator|Écho> résume", "rien"):
                with self.subTest(text=text):
                    rec = mock.AsyncMock()
                    with mock.patch.object(self.svc, "_record_channel_activity", rec):
                        await self._post(self.marie, cid, text)
                    rec.assert_awaited_once_with(cid, "uid_marie", set())

        asyncio.run(_run())

    def test_f3_self_mention_never_marks_author_end_to_end(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            self._post_patches()
            q_marie = self.wm.subscribe(self.marie.id, "t_marie")
            q_bob = self.wm.subscribe(self.bob.id, "t_bob")
            await self._post(self.marie, cid, "note <@U:uid_marie|Marie> et <@U:uid_bob|Bob> et <@U:uid_alice|Alice> et <@U:uid_ghost|G>")
            ch = await self._meta(cid)
            self.assertEqual(ch["last_message_uid"], "uid_marie")
            self.assertNotIn("last_mention_at", ch["members"][self.marie.id])  # auteur
            self.assertIn("last_mention_at", ch["members"][self.bob.id])
            self.assertNotIn("last_mention_at", ch["members"][self.alice.id])  # pending
            self.assertNotIn("uid_ghost", ch["members"])
            self.assertEqual([e for e in lot3._drain_queue(q_marie) if e.get("type") == "echo_channel_activity"], [])
            bob_evs = [e for e in lot3._drain_queue(q_bob) if e.get("type") == "echo_channel_activity"]
            self.assertEqual(len(bob_evs), 1)
            self.assertIs(bob_evs[0]["mentioned"], True)

        asyncio.run(_run())

    def test_f4_publication_survives_record_failure(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            m = self._post_patches()
            with mock.patch.object(self.svc, "_update_chat_meta_atomic", mock.AsyncMock(side_effect=RuntimeError("db"))):
                res = await self._post(self.marie, cid, "bonjour tout le monde")
            self.assertEqual(res["status"], "ok")
            m["emit"].assert_awaited_once()

        asyncio.run(_run())

    def _partner_patches(self) -> Dict[str, Any]:
        svc = self.svc
        mocks = {
            "append": mock.AsyncMock(return_value={"parentId": None}),
            "seal": mock.MagicMock(),
            "emit": mock.AsyncMock(),
            "digest": mock.MagicMock(return_value="[Wil] salut"),
            "get_msg": mock.AsyncMock(return_value={"role": "assistant", "content": "brouillon"}),
            "handler": mock.AsyncMock(return_value={"status": True}),
        }
        for p in (
            mock.patch.object(svc, "_append_message_to_chat_history", mocks["append"]),
            mock.patch.object(svc, "seal_silent_channel_message", mocks["seal"]),
            mock.patch.object(svc, "_emit_chat_messages_to_room", mocks["emit"]),
            mock.patch.object(svc, "load_channel_public_digest_for_partner", mocks["digest"]),
            mock.patch.object(self.svc.Chats, "get_message_by_id_and_message_id", mocks["get_msg"]),
        ):
            p.start()
            self.addCleanup(p.stop)
        return mocks

    def _partner_req(self, handler: Any) -> Any:
        req = mock.MagicMock()
        req.app = self._echo0_app(handler)
        return req

    def test_g_publish_records_activity_other_actions_do_not(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            pm = self._partner_patches()
            req = self._partner_req(pm["handler"])
            rec = mock.AsyncMock()
            with mock.patch.object(self.svc, "_record_channel_activity", rec):
                res = await self.svc.interact_with_partner_echo(req, self.marie, cid, action="publish", content="Texte final")
                self.assertEqual(res["status"], "published")
                rec.assert_awaited_once_with(cid, "uid_marie", set())

                rec.reset_mock()
                for act, content in (("reply", "question privée"), ("draft", None), ("dismiss", None)):
                    with self.subTest(action=act):
                        await self.svc.interact_with_partner_echo(req, self.marie, cid, action=act, content=content)
                        rec.assert_not_awaited()

                # publish invalide (texte vide) : 400 et aucune activité enregistrée
                with self.assertRaises(HTTPException):
                    await self.svc.interact_with_partner_echo(req, self.marie, cid, action="publish", content="  ")
                rec.assert_not_awaited()

        asyncio.run(_run())

    def test_g2_publish_end_to_end_marks_others_unread_no_mention(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            pm = self._partner_patches()
            req = self._partner_req(pm["handler"])
            await self._age_read_cursors(cid)
            await self.svc.interact_with_partner_echo(req, self.marie, cid, action="publish", content="Texte final")
            ch = await self._meta(cid)
            self.assertEqual(ch["last_message_uid"], "uid_marie")
            for u in (self.wil, self.bob):
                lst = await self.svc.list_user_channels_and_invites(u.id)
                row = next(c for c in lst["channels"] if c["channel_id"] == cid)
                self.assertEqual((row["unread"], row["mention_unread"]), (True, False), u.id)
            lst = await self.svc.list_user_channels_and_invites(self.marie.id)
            row = next(c for c in lst["channels"] if c["channel_id"] == cid)
            self.assertFalse(row["unread"])

        asyncio.run(_run())

    def _echo0_app(self, handler: Any) -> FastAPI:
        app = FastAPI()
        app.state.MODELS = {"echo_orchestrator": {"id": "echo_orchestrator"}}
        app.state.CHAT_COMPLETION_HANDLER = handler
        app.state.redis = object()
        return app

    def test_i_echo0_turn_records_activity_only_on_success(self) -> None:
        async def _run() -> None:
            cid = await self._make_channel()
            self._post_patches()
            chat = await self.Chats.get_chat_by_id(cid)
            kw = dict(
                speaker_uid="uid_marie", speaker_name="Marie", speaker_gender="F",
                speaker_role_label="Invité (Écho #2)", trigger_message_id="m1", trigger_content="@Écho ?",
            )
            rec = mock.AsyncMock()
            with mock.patch.object(self.svc, "_record_channel_activity", rec):
                ok = mock.AsyncMock(return_value=None)
                await self.svc._trigger_echo0_turn(self._echo0_app(ok), chat, **kw)
                ok.assert_awaited_once()
                rec.assert_awaited_once_with(cid, None, set())

                rec.reset_mock()
                ko = mock.AsyncMock(side_effect=RuntimeError("llm"))
                await self.svc._trigger_echo0_turn(self._echo0_app(ko), chat, **kw)  # l'exception est absorbée
                ko.assert_awaited_once()
                rec.assert_not_awaited()

        asyncio.run(_run())

    def test_h_router_exposes_post_read(self) -> None:
        router_mod = self.mods.channels_router
        routes = [r for r in router_mod.router.routes if getattr(r, "path", "").endswith("/{channel_id}/read")]
        self.assertEqual(len(routes), 1)
        self.assertIn("POST", routes[0].methods)

        async def _run() -> None:
            user = types.SimpleNamespace(id="u1")
            with mock.patch.object(router_mod, "mark_channel_read", mock.AsyncMock(return_value={"status": "ok"})) as m:
                out = await router_mod.route_mark_read("c1", user=user)
            self.assertEqual(out, {"status": "ok"})
            m.assert_awaited_once_with(user, "c1")

        asyncio.run(_run())


for _p in (str(LIBS_DIR), str(TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)


DIGEST = "[Wil] Quel mécanisme garantit l'idempotence ?"


class TestPartnerDraftAction(unittest.TestCase):
    def setUp(self) -> None:
        # Réutilise le chargeur du Lot 3 (module channels_service + stubs) sans hériter de ses tests.
        lot3.TestEchoChannelsLot3EndToEnd.setUp(self)
        svc = self.mods.service
        self.svc = svc

        self.user = types.SimpleNamespace(id="uid_marie", name="Marie", gender="F")
        self.chat = types.SimpleNamespace(id="chan_1", user_id="uid_wil", title="Salon Test")
        self.member: Dict[str, Any] = {
            "partner_chat_id": "partner_cid_1",
            "echo_number": 2,
            "is_echo_active": False,  # le draft ne doit PAS dépendre de la veille
        }

        self.state_inst = mock.MagicMock()
        self.state_inst.get_session_setting.return_value = ""
        self.state_cls = mock.MagicMock(return_value=self.state_inst)
        self.wm_inst = mock.MagicMock()
        self.wm_inst.send_to_user = mock.AsyncMock(return_value=None)
        self.llm = mock.AsyncMock(return_value="ne doit jamais être appelé")
        self.digest = mock.MagicMock(return_value=DIGEST)
        self.append_hist = mock.AsyncMock(return_value={"parentId": None})
        self.seal = mock.MagicMock()

        self.handler_calls: list[Dict[str, Any]] = []

        async def _fake_handler(req: Any, form_data: Dict[str, Any], user: Any = None):
            self.handler_calls.append(
                {
                    "internal": getattr(getattr(req, "state", None), "internal", False),
                    "form_data": dict(form_data),
                    "user": user,
                    "channel_ctx": lot3.echo_channels.ECHO_CHANNEL_CONTEXT.get(),
                }
            )
            return {"status": True}

        self.handler = mock.AsyncMock(side_effect=_fake_handler)
        self.get_msg = mock.AsyncMock(
            return_value={
                "role": "assistant",
                "content": '<details type="reasoning">Réflexion interne</details>\n  Je propose Redis Streams.  \n',
            }
        )

        patches = (
            mock.patch.object(svc, "_require_channel_chat", mock.AsyncMock(return_value=self.chat)),
            mock.patch.object(svc, "_require_joined_member", mock.MagicMock(return_value=self.member)),
            mock.patch.object(svc, "EchoStateManager", self.state_cls),
            mock.patch.object(svc, "load_channel_public_digest_for_partner", self.digest),
            mock.patch.object(svc, "get_window_manager", mock.MagicMock(return_value=self.wm_inst)),
            mock.patch.object(svc, "dispatch_distillation", self.llm),
            mock.patch.object(svc, "_append_message_to_chat_history", self.append_hist),
            mock.patch.object(svc, "seal_silent_channel_message", self.seal),
            mock.patch.object(svc.Chats, "get_message_by_id_and_message_id", self.get_msg),
        )
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _make_req(self) -> Any:
        req = mock.MagicMock()
        req.app = types.SimpleNamespace(
            state=types.SimpleNamespace(
                MODELS={"echo_orchestrator": {"id": "echo_orchestrator"}},
                CHAT_COMPLETION_HANDLER=self.handler,
            )
        )
        return req

    def _call(self, action: str, content: Any = None) -> Dict[str, Any]:
        return asyncio.run(
            self.svc.interact_with_partner_echo(
                self._make_req(), self.user, "chan_1", action=action, content=content
            )
        )

    # (a) nominal, is_echo_active=False -> passe par CHAT_COMPLETION_HANDLER (internal=True)
    def test_a_draft_nominal_without_echo_active(self) -> None:
        self.assertFalse(self.member["is_echo_active"])
        res = self._call("draft")

        self.assertEqual(res["status"], "drafted")
        self.assertEqual(res["channel_id"], "chan_1")
        self.assertEqual(res["echo_number"], 2)
        self.assertTrue(res.get("message_id"))
        whisper = res["whisper"]
        self.assertEqual(whisper["proposed_message"], "Je propose Redis Streams.")
        self.assertEqual(whisper["source"], "draft")
        self.assertEqual(whisper["status"], "pending")
        self.assertTrue(whisper["id"])
        self.assertIsInstance(whisper["created_at"], int)
        self.assertTrue(whisper["rationale"])

        saves = [c for c in self.state_inst.save_session_setting.call_args_list if c.args[0] == "active_whisper_json"]
        self.assertEqual(len(saves), 1)
        saved = json.loads(saves[0].args[1])
        self.assertEqual(saved, whisper)
        self.assertEqual(saved["source"], "draft")

        # Zéro appel call_distillation ; passage exclusif par CHAT_COMPLETION_HANDLER
        self.llm.assert_not_awaited()
        self.handler.assert_awaited_once()
        self.assertEqual(len(self.handler_calls), 1)
        hc = self.handler_calls[0]
        self.assertIs(hc["internal"], True)
        self.assertIs(hc["form_data"]["stream"], True)
        self.assertEqual(hc["form_data"]["chat_id"], "partner_cid_1")
        self.assertEqual(hc["form_data"]["session_id"], "echo-partner:partner_cid_1")
        self.assertEqual(hc["channel_ctx"]["role"], "echo_partner")
        self.assertEqual(hc["channel_ctx"]["channel_id"], "chan_1")
        self.assertIsNone(lot3.echo_channels.ECHO_CHANNEL_CONTEXT.get())
        self.assertNotIn("Consigne de l'utilisateur", hc["form_data"]["messages"][0]["content"])

        # Message user inséré dans partner_cid_1 avec hidden_prompt=True + placeholder assistant
        self.assertEqual(self.append_hist.await_count, 2)
        user_payload = self.append_hist.await_args_list[0].args[2]
        self.assertEqual(self.append_hist.await_args_list[0].args[0], "partner_cid_1")
        self.assertEqual(user_payload["role"], "user")
        self.assertIs(user_payload["meta"]["hidden_prompt"], True)
        self.assertEqual(user_payload["meta"]["partner_action"], "draft")
        asst_payload = self.append_hist.await_args_list[1].args[2]
        self.assertEqual(asst_payload["role"], "assistant")
        self.assertEqual(res["message_id"], asst_payload["id"])

        self.digest.assert_called_once_with("uid_wil", "chan_1", max_messages=30)
        self.seal.assert_not_called()

        # Push WS best-effort vers le seul propriétaire
        self.wm_inst.send_to_user.assert_awaited_once()
        uid, payload = self.wm_inst.send_to_user.await_args.args
        self.assertEqual(uid, "uid_marie")
        self.assertEqual(payload["type"], "echo_channel_whisper")
        self.assertEqual(payload["whisper"], whisper)

    # (a bis) échec du push WS ignoré
    def test_a2_ws_push_failure_is_ignored(self) -> None:
        self.wm_inst.send_to_user.side_effect = RuntimeError("ws down")
        res = self._call("draft")
        self.assertEqual(res["status"], "drafted")

    # (b) consigne dans le prompt et display_label
    def test_b_hint_in_prompt(self) -> None:
        self._call("draft", content="  Reste ferme mais courtois  ")
        prompt = self.handler_calls[0]["form_data"]["messages"][0]["content"]
        self.assertIn("Consigne de l'utilisateur : Reste ferme mais courtois", prompt)
        user_payload = self.append_hist.await_args_list[0].args[2]
        self.assertIn("Reste ferme mais courtois", user_payload["meta"]["display_label"])

    # (c) digest vide
    def test_c_empty_digest_400(self) -> None:
        self.digest.return_value = ""
        with self.assertRaises(HTTPException) as ctx:
            self._call("draft")
        self.assertEqual(ctx.exception.status_code, 400)
        self.handler.assert_not_awaited()
        self.llm.assert_not_awaited()
        self.state_inst.save_session_setting.assert_not_called()

    # (d) sortie orchestrateur vide / espaces / uniquement raisonnement
    def test_d_blank_llm_502(self) -> None:
        for out in (
            {"role": "assistant", "content": ""},
            {"role": "assistant", "content": "   \n\t "},
            {"role": "assistant", "content": '<details type="reasoning">Uniquement pensée</details>'},
            None,
        ):
            with self.subTest(out=out):
                self.handler.reset_mock()
                self.handler_calls.clear()
                self.state_inst.reset_mock()
                self.state_inst.get_session_setting.return_value = ""
                self.get_msg.return_value = out
                with self.assertRaises(HTTPException) as ctx:
                    self._call("draft")
                self.assertEqual(ctx.exception.status_code, 502)
                self.handler.assert_awaited_once()
                whisper_saves = [
                    c for c in self.state_inst.save_session_setting.call_args_list
                    if c.args[0] == "active_whisper_json"
                ]
                self.assertEqual(whisper_saves, [])
                self.wm_inst.send_to_user.assert_not_awaited()

    # (d bis) sortie d'erreur Pipe / saved_msg['error'] -> HTTP 502 sans active_whisper_json
    def test_d2_pipe_error_output_502(self) -> None:
        for out in (
            {"role": "assistant", "content": "  ❌ Cascade épuisée : quota dépassé."},
            {"role": "assistant", "content": "Authentification LLM Requise — configurez vos accès."},
            {"role": "assistant", "content": "Début partiel...", "error": {"content": "boom"}},
        ):
            with self.subTest(out=out):
                self.handler.reset_mock()
                self.handler_calls.clear()
                self.state_inst.reset_mock()
                self.state_inst.get_session_setting.return_value = ""
                self.wm_inst.send_to_user.reset_mock()
                self.get_msg.return_value = out
                with self.assertRaises(HTTPException) as ctx:
                    self._call("draft")
                self.assertEqual(ctx.exception.status_code, 502)
                self.handler.assert_awaited_once()
                whisper_saves = [
                    c for c in self.state_inst.save_session_setting.call_args_list
                    if c.args[0] == "active_whisper_json"
                ]
                self.assertEqual(whisper_saves, [])
                self.wm_inst.send_to_user.assert_not_awaited()

    # (e) action inconnue
    def test_e_unknown_action_400(self) -> None:
        with self.assertRaises(HTTPException) as ctx:
            self._call("bogus")
        self.assertEqual(ctx.exception.status_code, 400)
        self.handler.assert_not_awaited()
        self.llm.assert_not_awaited()

    # (f) régression dismiss
    def test_f_dismiss_still_clears_whisper(self) -> None:
        res = self._call("dismiss")
        self.assertEqual(res["status"], "dismissed")
        self.state_inst.save_session_setting.assert_called_once_with("active_whisper_json", "")
        self.handler.assert_not_awaited()
        self.llm.assert_not_awaited()

    # (g) régression publish : texte explicite, 0-LLM
    def test_g_publish_regression_zero_llm(self) -> None:
        self.append_hist.return_value = {"parentId": None}
        with mock.patch.object(self.svc, "_emit_chat_messages_to_room", mock.AsyncMock()):
            res = self._call("publish", content="Texte final")
        self.assertEqual(res["status"], "published")
        self.handler.assert_not_awaited()
        self.llm.assert_not_awaited()
        self.append_hist.assert_awaited_once()
        self.seal.assert_called_once()


if __name__ == "__main__":
    unittest.main()
