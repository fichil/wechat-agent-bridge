"""Exercise real HTTP contracts with test-only providers and isolated archives."""
import time
from unittest.mock import patch

from test_roles import RoleTestCase
from backend.app.agents.policy import PolicyUpdate
from backend.app.conversations import ConversationError


class WorkbenchV3Tests(RoleTestCase):
    def policy(self):
        catalog = self.store.agent_settings()
        return dict(agents=catalog["agents"], routes=catalog["routes"], expected_revision=catalog["revision"])

    def submit(self, endpoint="create", **fields):
        response = self.post("api-profiles/" + endpoint, **{
            "name": "测试连接", "provider": "openai", "protocol": "openai_responses",
            "model": "synthetic", "base_url": "https://example.test/v1",
            "api_key": "only-a-fixture", **fields,
        })
        self.assertEqual(response.status_code, 202, response.text)
        task = response.json()
        for _ in range(300):
            task = self.post("api-profiles/tasks/query", task_id=task["task_id"]).json()
            if task["status"] in ("completed", "failed"):
                self.assertNotIn("only-a-fixture", str(task))
                return task
            time.sleep(.01)
        self.fail("任务未结束")

    def test_new_route_preview_and_atomic_create(self):
        policy = self.policy()
        policy["agents"]["$new"] = dict(enabled=True, capabilities=["text"])
        policy["routes"]["text"].insert(0, "$new")
        task = self.submit(policy=policy, preview_only=True)
        self.assertEqual(task["status"], "completed")
        self.assertEqual(self.store.api_profiles()["items"], [])
        self.assertEqual(self.policy()["expected_revision"], 0)
        task = self.submit(policy=policy)
        self.assertEqual(task["status"], "completed", task)
        pid = task["profile_id"]
        self.assertEqual(self.policy()["routes"]["text"], [pid, "codex-cli"])
        self.assertTrue(self.store.api_profile(pid)["is_default"])
        self.assertEqual(self.policy()["expected_revision"], 1)

    def test_test_failure_and_invalid_ability_do_not_install_profile(self):
        for model, caps in [("invalid-model", ["text"]), ("synthetic", ["tts"])]:
            policy = self.policy()
            policy["agents"]["$new"] = dict(enabled=True, capabilities=caps)
            task = self.submit(model=model, policy=policy)
            self.assertEqual(task["status"], "failed")
            self.assertEqual(self.store.api_profiles()["items"], [])
            self.assertEqual(self.policy()["expected_revision"], 0)

    def test_policy_conflict_and_write_failure_restore_key_profile_and_routes(self):
        pid = self.create_api()["profile_id"]
        policy = self.policy()
        self.assertEqual(self.route(text=["codex-cli", pid]).status_code, 200)
        current = self.policy()
        old = self.store.api_profile(pid)
        args = dict(profile_id=pid, expected_revision=old["revision"], model="another")
        self.assertEqual(self.submit("update", policy=policy, **args)["status"], "failed")
        with patch.object(self.store, "_write_policy", side_effect=RuntimeError("fixture")):
            self.assertEqual(self.submit("update", policy=current, **args)["status"], "failed")
        self.assertEqual(self.store.api_profile(pid), old)
        self.assertEqual(self.store.ai_secret(pid, old["revision"])[1], "synthetic-test-only")
        self.assertEqual(self.policy(), current)

    def test_voice_credentials_and_routes_rollback_on_conflict(self):
        previous = self.store.voice_service()
        policy = self.policy()
        policy["routes"]["text"] = ["missing"]
        with self.assertRaises(ConversationError) as failure:
            self.store.agent_settings(PolicyUpdate(**policy), (0, "space", b"fixture", {}))
        self.assertEqual(failure.exception.code, "invalid_agent_route")
        self.assertEqual(self.store.voice_service(), previous)

    def test_inbox_counts_before_paging_and_account_scope(self):
        page = self.post("workbench/query", limit=1).json()
        self.assertTrue(page["more"])
        self.assertEqual(page["counts"]["all"], len(self.ids))
        self.assertEqual(len(page["items"]), 1)
        self.assertFalse(page["items"][0]["enabled"])
        name = page["items"][0]["name"]
        for aid, cid in zip(self.ids, self.cids):
            scoped = self.post("workbench/query", account_id=aid, search=name).json()
            self.assertEqual([i["conversation_id"] for i in scoped["items"]], [cid])
        self.assertFalse(self.post("workbench/query", filter="pending").json()["items"])
