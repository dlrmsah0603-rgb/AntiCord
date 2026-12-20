import asyncio
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BRIDGE_PATH = PROJECT_ROOT / "discord_mcp_bridge.py"
MCP_CONFIG_PATH = PROJECT_ROOT / "mcp_config.example.json"

os.environ.setdefault("DISCORD_BOT_TOKEN", "dummy-test-token-not-real")
os.environ.setdefault("DISCORD_CHANNEL_ID", "123456789012345678")
os.environ.setdefault("ALLOWED_USER_ID", "987654321098765432")
os.environ.setdefault("APPROVAL_TIMEOUT_SEC", "120")

sys.path.insert(0, str(PROJECT_ROOT))
import discord  # noqa: E402
import discord_mcp_bridge as bridge  # noqa: E402


def _make_interaction(user_id: int, message=None) -> MagicMock:
    interaction = MagicMock()
    interaction.user = MagicMock()
    interaction.user.id = user_id
    interaction.message = message or _make_message()
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.response.send_message = AsyncMock()
    interaction.response.send_modal = AsyncMock()
    return interaction


def _make_message(edit_side_effect=None) -> MagicMock:
    msg = MagicMock()
    msg.edit = AsyncMock(side_effect=edit_side_effect)
    return msg


def _make_not_found() -> discord.NotFound:
    resp = MagicMock()
    resp.status = 404
    resp.reason = "Not Found"
    return discord.NotFound(resp, "Unknown Message")


def _make_http_error(status: int = 500, message: str = "Internal Server Error") -> discord.HTTPException:
    resp = MagicMock()
    resp.status = status
    resp.reason = message
    return discord.HTTPException(resp, message)


def _base_env(**overrides) -> dict:
    env = os.environ.copy()
    env.pop("DISCORD_BOT_TOKEN", None)
    env.pop("DISCORD_CHANNEL_ID", None)
    env.pop("ALLOWED_USER_ID", None)
    env.pop("APPROVAL_TIMEOUT_SEC", None)
    env["DISCORD_BOT_TOKEN"] = "dummy-test-token"
    env["DISCORD_CHANNEL_ID"] = "111111111111111111"
    env["ALLOWED_USER_ID"] = "222222222222222222"
    for k, v in overrides.items():
        if v is None:
            env.pop(k, None)
        else:
            env[k] = str(v)
    return env


class TestConfigAndEnv(unittest.TestCase):
    def _eval_timeout(self, raw_timeout):
        env = _base_env(APPROVAL_TIMEOUT_SEC=raw_timeout)
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                "import discord_mcp_bridge as b; print(b.APPROVAL_TIMEOUT_SEC)",
            ],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        return proc

    def test_timeout_boundaries(self):
        cases = [
            (None, 120),
            ("5", 10),
            ("10", 10),
            ("300", 300),
            ("540", 540),
            ("999", 540),
        ]
        for raw, expected in cases:
            with self.subTest(raw=raw):
                proc = self._eval_timeout(raw)
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertEqual(int(proc.stdout.strip()), expected)

    def test_invalid_timeout_exits(self):
        for raw in ("0", "-5", "abc"):
            with self.subTest(raw=raw):
                proc = self._eval_timeout(raw)
                self.assertEqual(proc.returncode, 1)
                self.assertIn("APPROVAL_TIMEOUT_SEC", proc.stderr)

    def test_missing_bot_token_exits(self):
        env = _base_env(DISCORD_BOT_TOKEN=None)
        proc = subprocess.run(
            [sys.executable, "-c", "import discord_mcp_bridge"],
            cwd=str(PROJECT_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 1)
        self.assertIn("DISCORD_BOT_TOKEN", proc.stderr)

    def test_clamp_helper_directly(self):
        self.assertEqual(bridge._clamp_approval_timeout(1), 10)
        self.assertEqual(bridge._clamp_approval_timeout(10), 10)
        self.assertEqual(bridge._clamp_approval_timeout(120), 120)
        self.assertEqual(bridge._clamp_approval_timeout(540), 540)
        self.assertEqual(bridge._clamp_approval_timeout(1000), 540)

    def test_mcp_config_example_timeout(self):
        data = json.loads(MCP_CONFIG_PATH.read_text(encoding="utf-8"))
        server = data["mcpServers"]["discord-bridge"]
        self.assertEqual(server["timeoutSeconds"], 600)
        self.assertGreater(server["timeoutSeconds"], 540)
        self.assertIn("discord_mcp_bridge.py", server["args"][0])


class TestSanitizationAndMasking(unittest.TestCase):
    def test_blocked_filenames(self):
        for name in (
            ".env",
            "path/to/.env",
            "cookies.txt",
            "credentials.json",
            "id_rsa",
            "server.pem",
            "private.key",
            "token.json",
        ):
            with self.subTest(name=name):
                res = bridge.mask_sensitive_text(f"Inspect {name} please")
                self.assertIn("차단되었습니다", res)

    def test_bearer_and_basic_masking(self):
        bearer = bridge.mask_sensitive_text("Authorization: Bearer secret.token.123")
        self.assertNotIn("secret.token.123", bearer)
        self.assertIn("Bearer ***REDACTED***", bearer)

        basic = bridge.mask_sensitive_text("Authorization: Basic dXNlcjpwYXNz==")
        self.assertNotIn("dXNlcjpwYXNz==", basic)
        self.assertIn("Basic ***REDACTED***", basic)

    def test_json_secret_preserves_valid_json(self):
        raw = '{"openai_api_key": "sk-test12345678901234567890"}'
        masked = bridge.mask_sensitive_text(raw)
        self.assertNotIn("sk-test12345678901234567890", masked)
        parsed = json.loads(masked)
        self.assertEqual(parsed["openai_api_key"], "***REDACTED***")

    def test_unquoted_kv_and_service_prefixes(self):
        self.assertNotIn("secret123", bridge.mask_sensitive_text("API_TOKEN=secret123"))
        for secret in (
            "sk-12345678901234567890abcd",
            "ghp_12345678901234567890abcd",
            "AIza" + "A" * 35,
            "xoxb-123456789012",
        ):
            with self.subTest(secret=secret[:8]):
                self.assertEqual(bridge.mask_sensitive_text(secret), "***REDACTED***")

    def test_sanitize_mentions_markdown_and_newlines(self):
        text = "hi @everyone @here <@123456789012345678> <@!123> <@&456> ```code```\n*bold*"
        sanitized_block = bridge.sanitize_for_discord(text, inline_code=False)
        self.assertNotIn("@everyone", sanitized_block)
        self.assertNotIn("@here", sanitized_block)
        self.assertNotIn("<@123456789012345678>", sanitized_block)
        self.assertNotIn("<@!123>", sanitized_block)
        self.assertNotIn("<@&456>", sanitized_block)
        self.assertNotIn("```", sanitized_block)
        self.assertIn("\\*bold\\*", sanitized_block)

        sanitized_inline = bridge.sanitize_for_discord("a\r\nb`c", inline_code=True)
        self.assertNotIn("\r", sanitized_inline)
        self.assertNotIn("\n", sanitized_inline)
        self.assertNotIn("`", sanitized_inline)

    def test_sanitize_option_label_max_80(self):
        long_opt = "x" * 120
        cleaned = bridge.sanitize_option_label(long_opt)
        self.assertLessEqual(len(cleaned), 80)
        self.assertTrue(cleaned.endswith("..."))
        self.assertEqual(bridge.sanitize_option_label(123), "")
        self.assertEqual(bridge.sanitize_option_label(""), "")


class TestViewsAndTools(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        bridge.pending_requests.clear()
        bridge.pending_meta.clear()
        bridge.progress_messages.clear()
        bridge.pending_ui_updates.clear()
        bridge.background_tasks.clear()
        bridge.bot_connected_event.set()
        bridge.bot_task = None

        self.channel = MagicMock()
        self.sent_messages = []

        async def _send(**kwargs):
            msg = _make_message()
            msg.sent_kwargs = kwargs
            self.sent_messages.append(msg)
            return msg

        self.channel.send = AsyncMock(side_effect=_send)

    async def asyncTearDown(self):
        if bridge.background_tasks:
            await asyncio.gather(*list(bridge.background_tasks), return_exceptions=True)
        bridge.pending_requests.clear()
        bridge.pending_meta.clear()
        bridge.progress_messages.clear()
        bridge.pending_ui_updates.clear()
        bridge.bot_connected_event.clear()
        bridge.bot_task = None

    async def test_ui_views_and_web_link_button(self):
        self.assertEqual(bridge.ANTIGRAVITY_WEB_URL, "https://antigravity.google.com")

        approval_view = bridge.ApprovalView(req_id="r1")
        row0 = [c for c in approval_view.children if c.row == 0]
        row1 = [c for c in approval_view.children if c.row == 1]
        self.assertEqual(len(row0), 2)
        self.assertEqual(len(row1), 1)
        self.assertEqual(row1[0].style, discord.ButtonStyle.link)
        self.assertEqual(row1[0].url, bridge.ANTIGRAVITY_WEB_URL)
        approval_view.disable_all_items()
        self.assertTrue(all(c.disabled for c in row0))
        self.assertFalse(row1[0].disabled)

        q_view = bridge.QuestionView(
            req_id="r2",
            sanitized_options=["A", "B", "C", "D", "E"],
        )
        q_row0 = [c for c in q_view.children if c.row == 0]
        q_row1 = [c for c in q_view.children if c.row == 1]
        self.assertEqual(len(q_row0), 4)
        self.assertEqual(len(q_row1), 2)
        q_view.disable_all_items()
        self.assertTrue(all(c.disabled for c in q_row0))
        for item in q_row1:
            if item.style == discord.ButtonStyle.link:
                self.assertFalse(item.disabled)
            else:
                self.assertTrue(item.disabled)

        p_view = bridge.ProgressLinkView()
        self.assertIsNone(p_view.timeout)
        self.assertEqual(len(p_view.children), 1)
        self.assertEqual(p_view.children[0].style, discord.ButtonStyle.link)
        self.assertEqual(p_view.children[0].row, 0)

    async def test_authorized_view_interaction_check(self):
        view = bridge.AuthorizedView(req_id="auth1")
        ok_inter = _make_interaction(bridge.ALLOWED_USER_ID)
        bad_inter = _make_interaction(111)
        self.assertTrue(await view.interaction_check(ok_inter))
        self.assertFalse(await view.interaction_check(bad_inter))
        bad_inter.response.send_message.assert_awaited_once()
        _, kwargs = bad_inter.response.send_message.call_args
        self.assertTrue(kwargs.get("ephemeral"))

    async def test_request_approval_approve_and_reject(self):
        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            approve_task = asyncio.create_task(
                bridge.request_approval("테스트 1: 승인", "tests/a.py", "LOW")
            )
            await asyncio.sleep(0.05)
            view_a = self.sent_messages[0].sent_kwargs["view"]
            inter_a = _make_interaction(bridge.ALLOWED_USER_ID, self.sent_messages[0])
            await view_a.approve_btn.callback(inter_a)
            res_a = await approve_task
            self.assertEqual(res_a["approved"], True)
            self.assertEqual(len(bridge.pending_requests), 0)

            reject_task = asyncio.create_task(
                bridge.request_approval("테스트 2: 거부", "tests/b.py", "HIGH")
            )
            await asyncio.sleep(0.05)
            view_b = self.sent_messages[1].sent_kwargs["view"]
            inter_b = _make_interaction(bridge.ALLOWED_USER_ID, self.sent_messages[1])
            await view_b.reject_btn.callback(inter_b)
            res_b = await reject_task
            self.assertEqual(res_b["approved"], False)
            self.assertEqual(len(bridge.pending_requests), 0)

    async def test_request_approval_parallel_out_of_order(self):
        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            task_a = asyncio.create_task(
                bridge.request_approval("동시 요청 A", "module_a", "LOW")
            )
            task_b = asyncio.create_task(
                bridge.request_approval("동시 요청 B", "module_b", "HIGH")
            )
            await asyncio.sleep(0.05)
            self.assertEqual(len(bridge.pending_requests), 2)

            msg_a, msg_b = self.sent_messages[0], self.sent_messages[1]
            # Reject B first, approve A second
            await msg_b.sent_kwargs["view"].reject_btn.callback(
                _make_interaction(bridge.ALLOWED_USER_ID, msg_b)
            )
            await msg_a.sent_kwargs["view"].approve_btn.callback(
                _make_interaction(bridge.ALLOWED_USER_ID, msg_a)
            )
            res_a, res_b = await asyncio.gather(task_a, task_b)
            self.assertTrue(res_a["approved"])
            self.assertFalse(res_b["approved"])
            self.assertEqual(len(bridge.pending_meta), 0)

    async def test_request_approval_timeout_and_cancel(self):
        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
            patch.object(bridge, "APPROVAL_TIMEOUT_SEC", 0.05),
        ):
            res = await bridge.request_approval("타임아웃", "tests/t.py", "MEDIUM")
            self.assertFalse(res["approved"])
            self.assertIn("Timeout", res["reason"])
            self.assertEqual(len(bridge.pending_requests), 0)
            self.sent_messages[0].edit.assert_awaited()

        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            task = asyncio.create_task(
                bridge.request_approval("취소", "tests/c.py", "LOW")
            )
            await asyncio.sleep(0.05)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(len(bridge.pending_requests), 0)
            self.sent_messages[1].edit.assert_awaited()

    async def test_gateway_disconnect_fail_closed_and_recovery(self):
        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            task = asyncio.create_task(
                bridge.request_approval("단절 전 요청", "tests/dc.py", "HIGH")
            )
            await asyncio.sleep(0.05)
            stale_view = self.sent_messages[0].sent_kwargs["view"]
            await bridge.on_disconnect()
            res = await task
            self.assertFalse(res["approved"])
            self.assertIn("disconnected", res["reason"])
            self.assertEqual(len(bridge.pending_requests), 0)

            await bridge.on_resumed()
            self.assertTrue(bridge.bot_connected_event.is_set())

            # Stale click must not raise or affect anything
            await stale_view.approve_btn.callback(
                _make_interaction(bridge.ALLOWED_USER_ID, self.sent_messages[0])
            )

            # New request after resume succeeds
            task2 = asyncio.create_task(
                bridge.request_approval("복구 후 요청", "tests/ok.py", "LOW")
            )
            await asyncio.sleep(0.05)
            view2 = self.sent_messages[1].sent_kwargs["view"]
            await view2.approve_btn.callback(
                _make_interaction(bridge.ALLOWED_USER_ID, self.sent_messages[1])
            )
            res2 = await task2
            self.assertTrue(res2["approved"])

    async def test_safe_edit_message_retries_on_reconnect(self):
        msg = _make_message()
        msg.edit = AsyncMock(side_effect=[OSError("Network unreachable"), None])
        view = bridge.ApprovalView("req-retry")

        await bridge.safe_edit_message(msg, "⚠️ **통신 오류로 자동 거부됨**", view)
        self.assertEqual(len(bridge.pending_ui_updates), 1)

        await bridge.on_resumed()
        if bridge.background_tasks:
            await asyncio.gather(*list(bridge.background_tasks), return_exceptions=True)

        self.assertEqual(len(bridge.pending_ui_updates), 0)
        self.assertEqual(msg.edit.await_count, 2)

        # Permanent error (NotFound) must not be queued for retry
        msg_404 = _make_message()
        msg_404.edit = AsyncMock(
            side_effect=discord.NotFound(
                response=MagicMock(status=404, reason="Not Found"),
                message="Unknown Message",
            )
        )
        await bridge.safe_edit_message(msg_404, "closed", bridge.ApprovalView("req-404"))
        self.assertEqual(len(bridge.pending_ui_updates), 0)

    async def test_ask_user_option_button_and_modal(self):
        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            # Option button selection with filtering and cap at 4
            task = asyncio.create_task(
                bridge.ask_user(
                    "질문 1",
                    ["옵션 A", "", "옵션 B", "옵션 C", "옵션 D", "옵션 E"],
                    context_summary='{"openai_api_key": "sk-test12345678901234567890"}',
                )
            )
            await asyncio.sleep(0.05)
            msg = self.sent_messages[0]
            view = msg.sent_kwargs["view"]
            opt_buttons = [c for c in view.children if isinstance(c, bridge.OptionButton)]
            self.assertEqual(len(opt_buttons), 4)
            await opt_buttons[0].callback(
                _make_interaction(bridge.ALLOWED_USER_ID, msg)
            )
            res = await task
            self.assertEqual(res, {"answered": True, "answer": "옵션 A"})

            # Modal submission masking and mention neutralization
            task2 = asyncio.create_task(
                bridge.ask_user("테스트 7: Modal", ["직접 입력"])
            )
            await asyncio.sleep(0.05)
            msg2 = self.sent_messages[1]
            view2 = msg2.sent_kwargs["view"]
            req_id = view2.req_id
            modal = bridge.CustomAnswerModal(req_id, view2, msg2)
            modal.answer_input._value = (
                "Authorization: Bearer synthetic-test-token-123 "
                "@everyone @here <@123456789012345678>"
            )

            # Unauthorized user rejected
            bad_inter = _make_interaction(111, msg2)
            await modal.on_submit(bad_inter)
            bad_inter.response.send_message.assert_awaited_once()
            self.assertIn(req_id, bridge.pending_requests)

            # Authorized user accepted
            ok_inter = _make_interaction(bridge.ALLOWED_USER_ID, msg2)
            await modal.on_submit(ok_inter)
            res2 = await task2
            self.assertTrue(res2["answered"])
            self.assertNotIn("synthetic-test-token-123", res2["answer"])
            self.assertIn("***REDACTED***", res2["answer"])

            await asyncio.gather(*list(bridge.background_tasks), return_exceptions=True)
            msg2.edit.assert_awaited()
            edit_kwargs = msg2.edit.call_args.kwargs
            self.assertNotIn("synthetic-test-token-123", edit_kwargs["content"])
            self.assertNotIn("@everyone", edit_kwargs["content"])
            self.assertNotIn("@here", edit_kwargs["content"])
            self.assertNotIn("<@123456789012345678>", edit_kwargs["content"])
            self.assertEqual(
                edit_kwargs["allowed_mentions"].to_dict(),
                discord.AllowedMentions.none().to_dict(),
            )

    async def test_ask_user_timeout_and_cancel(self):
        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
            patch.object(bridge, "APPROVAL_TIMEOUT_SEC", 0.05),
        ):
            res = await bridge.ask_user("타임아웃 질문", ["A"])
            self.assertFalse(res["answered"])
            self.assertEqual(res["reason"], "Timeout")
            self.assertEqual(len(bridge.pending_requests), 0)

        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            task = asyncio.create_task(bridge.ask_user("취소 질문", ["A"]))
            await asyncio.sleep(0.05)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(len(bridge.pending_requests), 0)

    async def test_notify_progress_cache_limit_50(self):
        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            for i in range(51):
                res = await bridge.notify_progress(
                    task_id=f"task-{i}",
                    title=f"Job {i}",
                    status="in_progress",
                    progress_percent=i,
                )
                self.assertTrue(res["notified"])
                self.assertFalse(res["updated_existing"])

            self.assertEqual(len(bridge.progress_messages), 50)
            self.assertNotIn("task-0", bridge.progress_messages)
            self.assertIn("task-1", bridge.progress_messages)
            self.assertIn("task-50", bridge.progress_messages)
            self.assertEqual(self.channel.send.await_count, 51)

    async def test_notify_progress_not_found_fallback_and_generic_error(self):
        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            # (b) NotFound triggers eviction and exactly 1 send
            deleted_msg = _make_message(edit_side_effect=_make_not_found())
            bridge.progress_messages["nf-task"] = deleted_msg
            res_nf = await bridge.notify_progress(
                task_id="nf-task",
                title="NF Test",
                status="in_progress",
                progress_percent=50,
            )
            self.assertTrue(res_nf["notified"])
            self.assertFalse(res_nf["updated_existing"])
            self.assertEqual(deleted_msg.edit.await_count, 1)
            self.assertEqual(self.channel.send.await_count, 1)
            self.assertIsNot(bridge.progress_messages["nf-task"], deleted_msg)

            # (c) Generic HTTP error does NOT send a duplicate message
            err_msg = _make_message(edit_side_effect=_make_http_error(500, "Boom"))
            bridge.progress_messages["err-task"] = err_msg
            res_err = await bridge.notify_progress(
                task_id="err-task",
                title="Err Test",
                status="in_progress",
                progress_percent=60,
            )
            self.assertFalse(res_err["notified"])
            self.assertFalse(res_err["updated_existing"])
            self.assertEqual(err_msg.edit.await_count, 1)
            self.assertEqual(self.channel.send.await_count, 1)

    async def test_notify_progress_update_and_terminal_cleanup(self):
        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            res1 = await bridge.notify_progress("build-1", "Build", "in_progress", 25)
            self.assertTrue(res1["notified"])
            self.assertFalse(res1["updated_existing"])
            self.assertIn("build-1", bridge.progress_messages)
            self.assertIsInstance(
                self.sent_messages[0].sent_kwargs["view"], bridge.ProgressLinkView
            )

            res2 = await bridge.notify_progress("build-1", "Build", "in_progress", 75)
            self.assertTrue(res2["notified"])
            self.assertTrue(res2["updated_existing"])
            # view kwarg omitted so Discord preserves ProgressLinkView
            self.assertNotIn("view", self.sent_messages[0].edit.call_args.kwargs)

            res3 = await bridge.notify_progress("build-1", "Build", "completed", 100)
            self.assertTrue(res3["notified"])
            self.assertTrue(res3["updated_existing"])
            self.assertNotIn("build-1", bridge.progress_messages)

            await bridge.notify_progress("build-2", "Build 2", "in_progress", 10)
            self.assertIn("build-2", bridge.progress_messages)
            await bridge.notify_progress("build-2", "Build 2", "failed", 10)
            self.assertNotIn("build-2", bridge.progress_messages)

    async def test_notify_progress_concurrent_serialization(self):
        gate = asyncio.Event()

        async def _slow_send(**kwargs):
            await gate.wait()
            msg = _make_message()
            msg.sent_kwargs = kwargs
            self.sent_messages.append(msg)
            return msg

        self.channel.send = AsyncMock(side_effect=_slow_send)

        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            t1 = asyncio.create_task(
                bridge.notify_progress("same-id", "Job", "in_progress", 10)
            )
            t2 = asyncio.create_task(
                bridge.notify_progress("same-id", "Job", "in_progress", 20)
            )
            await asyncio.sleep(0.05)
            gate.set()
            r1, r2 = await asyncio.gather(t1, t2)
            self.assertEqual(self.channel.send.await_count, 1)
            self.assertFalse(r1["updated_existing"])
            self.assertTrue(r2["updated_existing"])
            self.assertEqual(self.sent_messages[0].edit.await_count, 1)

    async def test_list_pending_requests(self):
        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            t_app = asyncio.create_task(
                bridge.request_approval("승인 요약", "scope/a.py", "LOW")
            )
            t_ask = asyncio.create_task(bridge.ask_user("질문 요약", ["A", "B"]))
            await asyncio.sleep(0.05)

            snap = await bridge.list_pending_requests()
            self.assertTrue(snap["bot_connected"])
            self.assertEqual(snap["timeout_sec"], bridge.APPROVAL_TIMEOUT_SEC)
            self.assertEqual(snap["pending_count"], 2)
            types = {item["type"] for item in snap["pending"]}
            self.assertEqual(types, {"approval", "question"})
            for item in snap["pending"]:
                self.assertEqual(len(item["req_id_prefix"]), 8)
                self.assertGreaterEqual(item["elapsed_sec"], 0.0)

            await self.sent_messages[0].sent_kwargs["view"].approve_btn.callback(
                _make_interaction(bridge.ALLOWED_USER_ID, self.sent_messages[0])
            )
            opt_btn = [
                c
                for c in self.sent_messages[1].sent_kwargs["view"].children
                if isinstance(c, bridge.OptionButton)
            ][0]
            await opt_btn.callback(
                _make_interaction(bridge.ALLOWED_USER_ID, self.sent_messages[1])
            )
            await asyncio.gather(t_app, t_ask)

            after = await bridge.list_pending_requests()
            self.assertEqual(after["pending_count"], 0)

    async def test_project_name_included_in_embeds_and_pending(self):
        with (
            patch.object(bridge, "ensure_bot_ready", AsyncMock()),
            patch.object(bridge.bot, "get_channel", return_value=self.channel),
        ):
            t_app = asyncio.create_task(
                bridge.request_approval(
                    "요약", "scope/a.py", "LOW", project_name="AntiCord"
                )
            )
            t_ask = asyncio.create_task(
                bridge.ask_user("질문", ["A"], project_name="AntiCord")
            )
            await bridge.notify_progress(
                "proj-task", "빌드", "in_progress", 50, project_name="AntiCord"
            )
            await asyncio.sleep(0.05)

            titles = [m.sent_kwargs["embed"].title for m in self.sent_messages]
            self.assertTrue(any("[AntiCord] 작업 승인 요청" in t for t in titles))
            self.assertTrue(any("[AntiCord] 에이전트 질문" in t for t in titles))
            self.assertTrue(any("[AntiCord] 빌드" in t for t in titles))

            snap = await bridge.list_pending_requests()
            self.assertEqual({item["project"] for item in snap["pending"]}, {"AntiCord"})

            t_app.cancel()
            t_ask.cancel()
            await asyncio.gather(t_app, t_ask, return_exceptions=True)


class TestMcpStdioHandshake(unittest.TestCase):
    def test_stdio_initialize_and_list_tools(self):
        env = _base_env(APPROVAL_TIMEOUT_SEC="120")
        proc = subprocess.Popen(
            [sys.executable, str(BRIDGE_PATH)],
            cwd=str(PROJECT_ROOT),
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        try:
            init_req = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "anticord-test", "version": "1.0.0"},
                },
            }
            notif = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            list_req = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}
            payload = "\n".join(json.dumps(m) for m in (init_req, notif, list_req)) + "\n"
            stdout, stderr = proc.communicate(input=payload, timeout=15)
            self.assertEqual(proc.returncode, 0, msg=f"stderr={stderr}")

            lines = [line for line in stdout.splitlines() if line.strip()]
            self.assertEqual(len(lines), 2, msg=f"Unexpected stdout lines: {stdout!r}")

            init_resp = json.loads(lines[0])
            self.assertEqual(init_resp["id"], 1)
            self.assertIn("result", init_resp)

            list_resp = json.loads(lines[1])
            self.assertEqual(list_resp["id"], 2)
            tool_names = {t["name"] for t in list_resp["result"]["tools"]}
            self.assertEqual(
                tool_names,
                {
                    "request_approval",
                    "ask_user",
                    "notify_progress",
                    "list_pending_requests",
                },
            )
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
