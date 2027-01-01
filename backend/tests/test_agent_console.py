"""Offline, no WeChat transport, vendor connections or CLI requests."""

import base64
import io
import json
from threading import Event
from unittest.mock import patch
from uuid import uuid4
from PIL import Image
from test_roles import RoleTestCase
import test_delivery as delivery
from backend.app.conversations import ConversationError
from backend.app.ai_provider import Provider
from backend.app.agents.policy import cli_profile
from integrations import codex_cli


class AgentConsoleTests(RoleTestCase):
    delta = delivery.DeliveryTests.delta
    finish = delivery.DeliveryTests.finish

    def setUp(self):
        super().setUp()
        self.create()
        self.assertEqual(self.update(ai_enabled=True).status_code, 200)
        self.aid, self.cid = self.ids[0], self.cids[0]

    def act(self, operation, through=0):
        return self.post(
            "workbench/pause",
            account_id=self.aid,
            conversation_id=self.cid,
            operation=operation,
            through=through,
        )

    def execute(self):
        job = self.store.start_ai_run(self.aid, self.cid, uuid4().hex, "auto")
        self.app.state.ai.perform(self.aid, self.cid, job["run_id"])
        return self.store.ai_run(self.aid, self.cid, job["run_id"])

    def test_default_cli_without_implicit_api(self):
        settings = self.post("agents/query").json()
        self.assertEqual(
            settings["routes"],
            dict(text=["codex-cli"], image=["vidu"], video=["vidu"], asr=["bailian"], tts=["bailian"]),
        )
        self.assertEqual(self.update(1, api_profile_id="old").status_code, 422)
        self.delta()
        job = self.execute()
        self.assertEqual((job["profile_id"], job["delivery"]["status"]), ("codex-cli", "queued"))
        self.assertEqual(self.provider.requests[-1]["provider"], "codex_cli")
        activity = self.post("workbench/query").json()["items"][0]
        self.assertEqual(activity["run_id"], job["run_id"])
        self.assertEqual(activity["profile"], "Codex CLI")
        self.assertEqual(self.route(text=["codex-cli"] * 2).status_code, 422)
        self.assertEqual(self.route(asr=["vidu"]).status_code, 422)

    def test_pending_inbox_keeps_unknown_delivery_after_newer_activity(self):
        self.delta(content={"text": "周末去北门"})
        first = self.execute()
        self.finish(first, "unknown")
        # Simulate a later successful run without discarding the unresolved delivery.
        def later():
            with self.store.db:
                self.store.db.execute(
                    "UPDATE deliveries SET code='send_unknown_isolated' WHERE run_id=?",
                    (first["run_id"],),
                )
                self.store.db.execute(
                    "UPDATE ai_sessions SET paused=0 WHERE account_id=? AND conversation_id=?",
                    (self.aid, self.cid),
                )
        self.store.call(later)
        self.delta(2, content={"text": "新的安排"})
        second = self.execute()
        self.assertNotEqual(second["run_id"], first["run_id"])
        page = self.post("workbench/query", filter="pending", search="北门").json()
        self.assertEqual(page["counts"]["pending"], 1)
        item = page["items"][0]
        self.assertEqual((item["run_id"], item["delivery"]), (first["run_id"], "unknown"))
        self.assertEqual(item["preview"], "新的安排")
        self.store.update_delivery(self.aid, self.cid, first["run_id"], "confirmed_sent")
        self.assertFalse(self.post("workbench/query", filter="pending").json()["items"])

    def _private_sticker(self):
        from test_stickers import picture

        self.delta(type="sticker", content={"description": "表情"})
        mid = self.store.messages(self.aid, self.cid)["items"][-1]["message_id"]
        image = dict(status="available", mime_type="image/gif", quality="original",
                     data_base64=base64.b64encode(picture()).decode())
        return mid, image

    def test_live_sticker_uses_first_frame_and_does_not_reopen_when_read_during_wait(self):
        bridge = self.app.state.bridge
        bridge.discovery.scan()
        mid, image = self._private_sticker()
        claim = self.store.claim_ai_run
        claimed = Event()

        def claim_before_download(*args):
            snapshot = claim(*args)
            claimed.set()
            return snapshot

        def download(*args):
            self.assertTrue(claimed.wait(3))
            return image

        with (
            patch.object(bridge.messages.reader, "message_image", create=True, side_effect=download) as fetch,
            patch.object(self.store, "claim_ai_run", side_effect=claim_before_download),
            patch("integrations.vidu_manager.describe", return_value="红色首帧") as describe,
        ):
            run = self.execute()
        fetch.assert_called_once()
        self.assertEqual(self.store.image(self.aid, self.cid, mid)["data_base64"], image["data_base64"])
        describe.assert_called_once()
        with Image.open(io.BytesIO(base64.b64decode(describe.call_args.args[0]))) as frame:
            self.assertEqual(frame.format, "JPEG")
            self.assertGreater(frame.getpixel((0, 0))[0], 245)
        self.assertEqual(self.provider.requests[-1]["messages"][0]["content"]["visual_content"], "红色首帧")
        self.finish(run)
        self.store.image(self.aid, self.cid, mid, image)
        self.assertEqual(self.store.ai_runs(self.aid, self.cid)["pending_count"], 0)

    def test_retry_unread_private_sticker_only_updates_memory_once(self):
        mid, image = self._private_sticker()
        with patch.object(self.app.state.ai, "request_images"):
            first = self.execute()
        self.assertEqual(first["media_steps"][mid + "/图片"], "未读取")
        self.finish(first)
        self.assertEqual(self.store.ai_runs(self.aid, self.cid)["pending_count"], 0)
        self.store.image(self.aid, self.cid, mid, image)
        self.assertEqual(self.store.ai_runs(self.aid, self.cid)["pending_count"], 1)
        with patch("integrations.vidu_manager.describe", return_value="红色表情") as describe:
            second = self.execute()
        describe.assert_called_once()
        self.assertEqual(self.provider.requests[-1]["messages"][0]["content"]["visual_content"], "红色表情")
        self.assertEqual(second["delivery"]["status"], "not_required")
        self.assertFalse(second["reply_trigger_ids"])
        self.store.image(self.aid, self.cid, mid, image)
        self.assertEqual(self.store.ai_runs(self.aid, self.cid)["pending_count"], 0)
        self.assertFalse(self.store.delivery_candidates())

    def test_private_sticker_arriving_during_text_generation_is_not_lost(self):
        mid, image = self._private_sticker()
        generate = self.provider.generate

        def during_text(*args):
            self.store.image(self.aid, self.cid, mid, image)
            return generate(*args)

        with (
            patch.object(self.app.state.ai, "request_images"),
            patch.object(self.provider, "generate", side_effect=during_text),
        ):
            run = self.execute()
        self.assertEqual(run["media_steps"][mid + "/图片"], "未读取")
        self.finish(run)
        self.assertEqual(self.store.ai_runs(self.aid, self.cid)["pending_count"], 1)

    def test_sticker_retry_cannot_reopen_a_previous_ai_session(self):
        mid, image = self._private_sticker()
        with patch.object(self.app.state.ai, "request_images"):
            self.finish(self.execute())
        for enabled in (False, True):
            self.assertEqual(self.update(self.preferences()["revision"], ai_enabled=enabled).status_code, 200)
        self.store.image(self.aid, self.cid, mid, image)
        self.assertEqual(self.store.ai_runs(self.aid, self.cid)["pending_count"], 0)

    def test_pause_frozen_merge_and_following_message(self):
        self.assertTrue(self.act("pause").json()["paused"])
        for n in range(1, 6):
            self.delta(n)
        view = self.act("inspect").json()
        self.assertEqual(view["count"], 5)
        self.assertEqual(self.store.ai_candidates(), [])
        with self.assertRaises(ConversationError):
            self.execute()
        self.assertEqual(self.act("merge", view["through"] - 1).status_code, 409)
        self.assertEqual(self.act("merge", view["through"]).status_code, 200)
        self.delta(6)
        run = self.execute()
        self.assertEqual((run["message_count"], run["delivery"]["status"]), (5, "queued"))
        self.finish(run)
        self.assertEqual(self.execute()["message_count"], 1)

    def test_oversized_merge_replies_once_only_after_final_batch(self):
        self.act("pause")
        for n in range(1, 53):
            self.delta(n)
        self.assertEqual(self.act("merge", self.act("inspect").json()["through"]).status_code, 200)
        first = self.execute()
        self.assertEqual((first["message_count"], first["delivery"]["status"]), (50, "not_required"))
        last = self.execute()
        self.assertEqual((last["message_count"], last["delivery"]["status"]), (2, "queued"))
        self.finish(last)
        self.assertEqual(self.store.start_ai_run(self.aid, self.cid, uuid4().hex, "auto")["status"], "empty")

    def test_memory_and_ignore_never_send(self):
        for n, op in enumerate(["memory", "ignore"], 1):
            self.act("pause")
            self.delta(n)
            self.assertEqual(self.act(op, self.act("inspect").json()["through"]).status_code, 200)
            if op == "memory":
                run = self.execute()
                self.assertEqual(
                    (run["processing_type"], run["delivery"]["status"]), ("memory_backfill", "not_required")
                )
            self.assertFalse(self.store.delivery_candidates())
            self.assertEqual(self.store.ai_runs(self.aid, self.cid)["pending_count"], 0)
        self.delta(3)
        self.assertEqual(self.execute()["message_count"], 1)

    def test_old_bindings_cannot_override_policy_or_block_delete(self):
        old = self.create_api(name="old")
        pid = old["profile_id"]
        self.route(text=["codex-cli"], image=["vidu"])

        def migrate():
            with self.store.db:
                self.store.db.execute("UPDATE conversation_preferences SET api_profile_id=?", (pid,))
                self.store.db.execute("UPDATE ai_defaults SET api_profile_id=?", (pid,))
            self.store._init_agents()
            self.store._init_agents()

        self.store.call(migrate)
        settings = self.preferences()
        self.assertIsNone(settings["api_profile_id"])
        self.assertTrue(settings["ai_enabled"])
        self.assertEqual(settings["effective"]["api_profile_id"], "codex-cli")
        self.store.delete_api_profile(pid, old["revision"])
        self.delta()
        self.assertEqual(self.execute()["profile_id"], "codex-cli")

    def test_only_listed_fallback(self):
        first = self.create_api(name="unselected")
        second = self.create_api(name="backup")
        self.route(text=["codex-cli", second["profile_id"]])
        self.delta()
        with patch.object(
            self.provider, "generate", side_effect=ConversationError("cli_failed", "mock", 503)
        ):
            run = self.execute()
        self.assertEqual(run["profile_id"], second["profile_id"])
        self.assertNotIn(first["profile_id"], str(run["route_candidates"]))
        self.app.state.ai.perform(self.aid, self.cid, run["run_id"])
        completed = self.store.ai_run(self.aid, self.cid, run["run_id"])
        self.assertEqual(completed["status"], "completed")
        self.finish(completed)
        self.delta(2)
        self.assertEqual(self.execute()["profile_id"], "codex-cli")

    def test_video_segments_and_cache_across_failed_text(self):
        self.delta(1, type="video", content={})
        self.delta(2, type="video", content={})
        settings = self.store.agent_settings()
        self.post(
            "agents/update",
            expected_revision=settings["revision"],
            agents=settings["agents"],
            routes=settings["routes"],
            asr_key="synthetic",
            asr_workspace="demo",
        )
        self.assertNotIn("synthetic", self.post("agents/query").text)

        def segments(data, video):
            return [(0, 2, data, data), (2, 4, None, None)]

        with (
            patch.object(self.app.state.bridge.messages, "media_bytes", side_effect=[b"one", b"two"] * 2),
            patch("integrations.av.segments", side_effect=segments),
            patch("integrations.av.transcribe", side_effect=["第一段", "第二段"]) as speech,
            patch("backend.app.agents.recognition.normalize_image", return_value=dict(data_base64="fake")),
            patch("integrations.vidu_manager.describe", side_effect=["红盒子", "蓝盒子"]) as visual,
        ):
            with patch.object(
                self.provider, "generate", side_effect=ConversationError("cli_failed", "mock", 503)
            ):
                self.assertEqual(self.execute()["status"], "failed")
            self.assertEqual(self.execute()["status"], "completed")
            self.assertEqual((speech.call_count, visual.call_count), (2, 2))
        values = [m["content"]["segments"][0] for m in self.provider.requests[-1]["messages"]]
        self.assertEqual(
            [(v["visual"], v["dialogue"]) for v in values], [("红盒子", "第一段"), ("蓝盒子", "第二段")]
        )

    def test_cli_keeps_prompt_off_command_line_and_blocks_tools(self):
        from types import SimpleNamespace

        with (
            patch.object(codex_cli, "executable", return_value="codex.exe"),
            patch.object(codex_cli.subprocess, "run", return_value=SimpleNamespace(stdout=b"{}")) as invoke,
        ):
            self.assertEqual(codex_cli.complete("synthetic-private-chat", {}), "{}")
        args = invoke.call_args.args[0]
        settings = invoke.call_args.kwargs
        self.assertNotIn("synthetic-private-chat", str(args))
        self.assertEqual(settings["input"], b"synthetic-private-chat")
        for flag in (
            "read-only",
            "never",
            "--ephemeral",
            "--ignore-user-config",
            "mcp_servers={}",
            "shell_tool",
            "hooks",
            'web_search="disabled"',
        ):
            self.assertIn(flag, args)
        self.assertNotIn("OPENAI_API_KEY", settings["env"])

    def test_cli_follows_windows_loopback_proxy_only(self):
        proxy = "http://127.0.0.1:10809"
        with patch.dict(codex_cli.os.environ, {"HTTPS_PROXY": "http://outside.invalid:8000"}):
            with patch.object(codex_cli.urllib.request, "getproxies_registry", create=True) as settings:
                settings.return_value = {"https": proxy, "http": "http://[::1]:8888", "no": "*"}
                env = codex_cli.environment()
                self.assertEqual(env["HTTPS_PROXY"], proxy)
                self.assertEqual(env["HTTP_PROXY"], "http://[::1]:8888")
                self.assertEqual(env["NO_PROXY"], "127.0.0.1,localhost,::1")
                for value in ("", "http://outside.invalid:90", "http://user:secret@localhost:80",
                              "http://localhost:99999", "http://127.0.0.1:8888/?key=secret"):
                    settings.return_value = {"https": value}
                    self.assertNotIn("HTTPS_PROXY", codex_cli.environment())
                settings.side_effect = OSError()
                self.assertNotIn("HTTPS_PROXY", codex_cli.environment())

    def test_cli_contract_without_remote_call(self):
        envelope = dict(instructions="brief", memory="", messages=[], character_card={}, reply_required=True)
        with patch.object(
            codex_cli, "complete", return_value=json.dumps(dict(memory="m", reply="r", role_card_update=""))
        ) as complete:
            result = Provider().generate(cli_profile(), "", envelope, "schema")
            self.assertEqual(result["reply"], "r")
            self.assertIn("brief", complete.call_args.args[0])
