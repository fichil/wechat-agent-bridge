import json
import asyncio
import time
import ssl
import unittest
from unittest.mock import patch

import httpx

from backend.app.ai_provider import Provider
from backend.app.conversations import ConversationError
from backend.app.diagnostics import log_context


class AiNetworkTests(unittest.TestCase):
    def test_official_conversations_share_a_client_until_profile_or_proxy_changes(self):
        profile = dict(provider="openai", profile_id="primary", revision=3)
        url = "https://api.openai.com/v1/responses"
        seen_cookies = []
        def respond(request):
            seen_cookies.append(request.headers.get("cookie"))
            return httpx.Response(200, headers={"set-cookie": "session=synthetic; Path=/"})
        provider = Provider(httpx.MockTransport(respond), reuse_openai_connections=True)
        try:
            with log_context(None, operation="conversation"), patch("backend.app.ai_provider.getproxies", return_value={}) as proxies:
                with provider._client(profile, url) as first:
                    first.post(url)
                with provider._client(profile, url) as second:
                    self.assertIs(first, second)
                    second.post(url)
                self.assertEqual(seen_cookies, [None, None])
                proxies.return_value = {"https": "http://localhost:12345"}
                with provider._client(profile, url) as third:
                    self.assertIsNot(first, third)
                    self.assertTrue(first.is_closed)
                with provider._client(dict(profile, revision=4), url) as fourth:
                    self.assertIsNot(third, fourth)
                with provider._client(profile, "https://other.invalid/v1") as other:
                    self.assertIsNot(fourth, other)
                self.assertTrue(other.is_closed)
        finally:
            provider.close()
        self.assertTrue(fourth.is_closed)

    def test_switch_invalidates_worker_connection_without_changing_proxy(self):
        provider = Provider(httpx.MockTransport(lambda _: httpx.Response(200)), reuse_openai_connections=True)
        profile = dict(provider="openai", profile_id="primary", revision=3)
        url = "https://api.openai.com/v1/responses"
        with log_context(None, operation="conversation"), patch("backend.app.ai_provider.egress_state") as state:
            state.return_value = dict(generation="original", checking=False)
            with provider._client(profile, url) as old:
                pass
            state.return_value = dict(generation="next", checking=True)
            with provider._client(profile, url) as temporary:
                self.assertIsNot(old, temporary)
            self.assertTrue(temporary.is_closed)
            state.return_value = dict(generation="next", checking=False)
            with provider._client(profile, url) as active:
                self.assertTrue(old.is_closed)
                self.assertIsNot(old, active)
            with provider._client(profile, url) as subsequent:
                self.assertIs(subsequent, active)
        provider.close()

    def test_guard_check_shares_the_existing_retry_deadline(self):
        sent = []
        provider = Provider(httpx.MockTransport(lambda req: sent.append(req)))
        profile = dict(provider="openai", protocol="openai_responses", base_url="https://api.openai.com/v1",
                       model="test", openai_retry_until=time.time() + .25)
        checking = dict(generation="next", checking=True, observed_at=time.time(), checked_tasks=[])
        with log_context(None, operation="conversation", task_id="test"), patch(
                "backend.app.ai_provider.egress_state", return_value=checking), self.assertRaises(ConversationError) as error:
            provider.generate(profile, "", dict(instructions="", messages=[]), "schema")
        self.assertEqual(error.exception.code, "ai_network_error")
        self.assertEqual(sent, [])

    def test_connect_error_is_eligible_before_http_but_invalid_certificate_is_not(self):
        profile = dict(provider="openai", protocol="openai_responses", base_url="https://synthetic.invalid/v1", model="test")
        for cause, eligible in [(ConnectionResetError(), True), (ssl.SSLCertVerificationError(), False)]:
            with self.subTest(cause=cause):
                def fail(request):
                    raise httpx.ConnectError("synthetic") from cause
                with self.assertRaises(ConversationError) as result:
                    Provider(httpx.MockTransport(fail)).generate(profile, "", dict(instructions="", messages=[]), "schema")
                self.assertEqual(getattr(result.exception, "connect_retry", False), eligible)

    def test_preferred_retry_cancels_stalled_http_exchange(self):
        cancelled = []
        async def stall(request):
            try:
                await asyncio.sleep(10)
            finally:
                cancelled.append(True)
        profile = dict(provider="openai", protocol="openai_responses", base_url="https://synthetic.invalid/v1",
                       model="test", openai_retry_until=time.time() + .3)
        started = time.monotonic()
        with self.assertRaises(ConversationError) as result:
            Provider(httpx.MockTransport(stall)).generate(profile, "", dict(instructions="", messages=[]), "schema")
        self.assertEqual(result.exception.code, "ai_network_error")
        self.assertEqual(cancelled, [True])
        self.assertLess(time.monotonic()-started, 3)

    def generate_after(self, provider, elapsed):
        calls = []

        def respond(request):
            calls.append(request)
            return httpx.Response(200, json={
                "status": "completed", "output": [{"type": "message", "content": [{
                    "type": "output_text", "text": json.dumps({"memory": "updated", "reply": ""})}]}]})

        profile = dict(provider=provider, protocol="openai_responses", base_url="https://synthetic.invalid/v1", model="synthetic")
        envelope = dict(instructions="json", messages=[], memory="")
        with patch("backend.app.ai_provider.time") as clock:
            clock.monotonic.side_effect = [0, elapsed]
            result = Provider(httpx.MockTransport(respond)).generate(profile, "synthetic-secret", envelope, "schema")
        return result, calls

    def test_grok_accepts_response_after_old_ninety_second_limit(self):
        result, calls = self.generate_after("grok", 120)
        self.assertEqual(result["memory"], "updated")
        self.assertEqual(len(calls), 1)
        timeout = calls[0].extensions["timeout"]
        self.assertEqual(timeout["read"], 900)
        self.assertEqual(timeout["connect"], 10)
        self.assertEqual(timeout["write"], 90)

    def test_other_providers_keep_existing_response_budget(self):
        with self.assertRaises(ConversationError) as error:
            self.generate_after("openai", 120)
        self.assertEqual(error.exception.code, "ai_network_error")
        self.assertIn("90 秒", error.exception.message)

    def test_grok_still_rejects_response_beyond_its_budget(self):
        with self.assertRaises(ConversationError) as error:
            self.generate_after("grok", 901)
        self.assertEqual(error.exception.code, "ai_network_error")
        self.assertIn("900 秒", error.exception.message)

    def test_network_errors_are_specific_redacted_and_never_replayed(self):
        cases = [(httpx.ConnectTimeout, "连接建立超时"), (httpx.ReadTimeout, "读取上限 900 秒"),
                 (httpx.WriteTimeout, "发送 AI 请求超时"), (httpx.PoolTimeout, "连接资源超时"),
                 (httpx.ProxyError, "代理连接失败"), (httpx.ConnectError, "TLS 连接失败"),
                 (httpx.RemoteProtocolError, "响应协议异常"), (OSError, "系统调用失败")]
        profile = dict(provider="grok", protocol="openai_responses", base_url="https://synthetic.invalid/v1", model="synthetic")
        for exception, expected in cases:
            with self.subTest(exception=exception.__name__):
                calls = []

                def fail(request):
                    calls.append(request)
                    raise exception("private-error-secret")

                with self.assertRaises(ConversationError) as error:
                    Provider(httpx.MockTransport(fail)).generate(profile, "private-error-secret",
                        dict(instructions="json", messages=[], memory=""), "schema")
                self.assertEqual(error.exception.code, "ai_network_error")
                self.assertIn(expected, error.exception.message)
                self.assertNotIn("private-error-secret", str(error.exception))
                self.assertEqual(len(calls), 1)
