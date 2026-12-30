"""Offline response classification and bounded summary retry behavior."""
import asyncio
import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock

import httpx

from app.config import load_settings
from app.llm_client import LLMClient, LLMError
from app.memory.compaction import AdaptiveSummarizer, ModelSummarizer
from app.memory import DeterministicSummarizer, InMemoryEventStore, MemoryConfig, MemoryManager
from app.memory.tokens import estimate_messages, estimate_tools


class SummaryClientTests(unittest.IsolatedAsyncioTestCase):
    def client(self, body):
        settings = replace(load_settings({}), llm_api_key="unit-secret", llm_model="mock")
        return LLMClient(settings, httpx.MockTransport(lambda _: httpx.Response(200, json=body)))

    async def test_invalid_responses_are_classified_without_content_leak(self):
        cases = [({}, "SUMMARY_CHOICE"), ({"choices": []}, "SUMMARY_CHOICE"),
                 ({"choices": [None]}, "SUMMARY_CHOICE"),
                 ({"choices": [{"finish_reason": "length", "message": {"content": "unit-secret"}}]}, "SUMMARY_OUTPUT_LIMIT"),
                 ({"choices": [{"finish_reason": "unit-secret"}]}, "SUMMARY_FINISH_REASON"),
                 ({"choices": [{"finish_reason": "stop", "message": {"content": []}}]}, "SUMMARY_CONTENT"),
                 ({"choices": [{"finish_reason": "stop", "message": {"content": "  "}}]}, "SUMMARY_EMPTY"),
                 ({"choices": [{"message": {"reasoning_content": "unit-secret"}}]}, "SUMMARY_CONTENT")]
        for body, reason in cases:
            with self.subTest(reason=reason), self.assertLogs("minemate.llm", level="INFO") as logs:
                with self.assertRaises(LLMError) as error:
                    await self.client(body).summarize("history")
                self.assertEqual(error.exception.detail, reason)
                self.assertEqual(error.exception.diagnostics["max_tokens"], 4096)
            self.assertNotIn("unit-secret", str(logs.output))

    async def test_truncation_reports_content_length_but_does_not_accept_text(self):
        client = self.client({"choices": [{"finish_reason": "length", "message": {"content": "partial"}}]})
        with self.assertRaises(LLMError) as error:
            await client.summarize("history")
        self.assertEqual(error.exception.diagnostics["content_length"], 7)

    async def test_configured_and_explicit_output_budgets_are_independent(self):
        requests = []
        def respond(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": "summary"}}]})
        client = self.client({})
        client.transport = httpx.MockTransport(respond)
        client.settings = replace(client.settings, memory_summary_max_tokens=6000, tool_llm_max_tokens=1000)
        await ModelSummarizer(client).summarize("history", max_chars=500)
        await client.summarize("history", max_tokens=400)
        self.assertEqual([r["max_tokens"] for r in requests], [6000, 400])
        self.assertTrue(all("tools" not in r and "response_format" not in r for r in requests))

    async def test_summary_timeout_and_cancellation_propagate_correctly(self):
        client = self.client({})
        client.settings = replace(client.settings, memory_summary_timeout=0.01)
        async def request(*_args):
            await asyncio.Event().wait()
        client._request = request
        with self.assertRaises(LLMError) as error:
            await client.summarize("history")
        self.assertEqual(error.exception.code, "LLM_SUMMARY_TIMEOUT")
        client._request = AsyncMock(side_effect=asyncio.CancelledError)
        with self.assertRaises(asyncio.CancelledError):
            await client.summarize("history")

    def test_configuration_bounds(self):
        for name, values in {
            "MEMORY_SUMMARY_MAX_TOKENS": ("255", "8193", "1.5", "nan"),
            "MEMORY_SUMMARY_TIMEOUT": ("0", "121", "nan"),
            "MEMORY_SUMMARY_RETRY_SECONDS": ("0", "1801", "nan"),
        }.items():
            for value in values:
                with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                    load_settings({name: value})


class SummaryCooldownTests(unittest.IsolatedAsyncioTestCase):
    async def test_context_log_counts_retained_history_and_tools(self):
        manager = MemoryManager(InMemoryEventStore(), MemoryConfig(
            context_window=1024, threshold_ratio=0.5, retain_turns=1, max_summary_chars=300),
            DeterministicSummarizer())
        await manager.startup()
        self.addAsyncCleanup(manager.close)
        for _ in range(3):
            turn = await manager.begin_turn("Steve", "较早的消息" * 500)
            await manager.record_assistant(turn, "已记录" * 200)
            await manager.end_turn(turn, "completed")
        current = await manager.begin_turn("Steve", "新消息")
        tools = [{"type": "function", "function": {"name": "test", "description": "description" * 300}}]
        with self.assertLogs("minemate.memory", level="INFO") as logs:
            messages = await manager.build_context(current, "SYS", {}, tools)
        total = estimate_messages(messages) + estimate_tools(tools)
        summary_tokens = current.session.latest_summary().data["tokens_after"]
        self.assertGreater(total, summary_tokens)
        self.assertTrue(any(f"->{total} summary_tokens={summary_tokens}" in line for line in logs.output))
        await manager.end_turn(current, "completed")

    async def test_failure_skips_until_due_success_resets_backoff(self):
        now = [100.0]
        model = AsyncMock()
        model.summarize.side_effect = [ValueError("secret"), ValueError("secret"), "success", ValueError("secret")]
        summary = AdaptiveSummarizer(model, retry_seconds=10, clock=lambda: now[0])
        with self.assertLogs("minemate.memory.compaction", level="WARNING") as logs:
            text = await summary.summarize("history pending failure", max_chars=300)
        self.assertIn("history pending failure", text)
        self.assertEqual(len(logs.output), 1)
        self.assertNotIn("secret", str(logs.output))
        now[0] = 109
        await summary.summarize("newest failure", max_chars=300)
        self.assertEqual((summary.attempts, summary.fallbacks, summary.skipped), (1, 1, 1))
        now[0] = 110
        await summary.summarize("history", max_chars=300)
        now[0] = 129
        await summary.summarize("history", max_chars=300)
        self.assertEqual(summary.attempts, 2)
        now[0] = 130
        self.assertEqual(await summary.summarize("history", max_chars=300), "success")
        await summary.summarize("history", max_chars=300)
        self.assertEqual(summary._retry_at, 140)

    async def test_only_one_model_request_inflight(self):
        entered, release = asyncio.Event(), asyncio.Event()
        async def model_call(*_args, **_kwargs):
            entered.set()
            await release.wait()
            return "model summary"
        model = AsyncMock()
        model.summarize.side_effect = model_call
        summary = AdaptiveSummarizer(model)
        first = asyncio.create_task(summary.summarize("first", max_chars=300))
        await entered.wait()
        second = await summary.summarize("second latest failure", max_chars=300)
        self.assertIn("second latest failure", second)
        model.summarize.assert_awaited_once()
        release.set()
        self.assertEqual(await first, "model summary")
        self.assertFalse(summary._busy)

    async def test_cancel_releases_inflight_without_counting_failure(self):
        model = AsyncMock()
        model.summarize.side_effect = asyncio.CancelledError
        summary = AdaptiveSummarizer(model)
        with self.assertRaises(asyncio.CancelledError):
            await summary.summarize("history", max_chars=300)
        self.assertFalse(summary._busy)
        self.assertEqual(summary.fallbacks, 0)
        model.summarize.side_effect = None
        model.summarize.return_value = "success"
        self.assertEqual(await summary.summarize("history", max_chars=300), "success")

    async def test_backoff_is_bounded_and_untrusted_details_not_logged(self):
        now = [0.0]
        model = AsyncMock()
        model.summarize.side_effect = LLMError(502, "secret", "secret", detail="secret")
        summary = AdaptiveSummarizer(model, retry_seconds=300, clock=lambda: now[0])
        for _ in range(8):
            with self.assertLogs("minemate.memory.compaction", level="WARNING") as logs:
                await summary.summarize("history", max_chars=300)
            self.assertNotIn("secret", str(logs.output))
            self.assertLessEqual(summary._retry_at - now[0], 1800)
            now[0] = summary._retry_at
