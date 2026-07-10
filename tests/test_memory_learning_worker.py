import asyncio
import os
import tempfile
import unittest
import warnings
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
import main
from XianyuAgent import XianyuReplyBot
from customer_service.factory import create_agent_v2_components
from main import XianyuLive


class MemoryLearningWorkerTest(unittest.IsolatedAsyncioTestCase):
    async def test_process_once_uses_to_thread_with_limit_five(self):
        live = XianyuLive.__new__(XianyuLive)
        fake_bot = SimpleNamespace(
            agent_v2_enabled=True,
            process_pending_memories=Mock(return_value=2),
        )

        with patch.object(main, "bot", fake_bot, create=True), \
             patch.object(main.asyncio, "to_thread", AsyncMock(return_value=2)) as to_thread:
            processed = await live.process_memory_learning_once()

        self.assertEqual(processed, 2)
        to_thread.assert_awaited_once_with(fake_bot.process_pending_memories, 5)

    async def test_process_once_skips_when_v2_is_disabled(self):
        live = XianyuLive.__new__(XianyuLive)
        fake_bot = SimpleNamespace(agent_v2_enabled=False)

        with patch.object(main, "bot", fake_bot, create=True), \
             patch.object(main.asyncio, "to_thread", AsyncMock()) as to_thread:
            processed = await live.process_memory_learning_once()

        self.assertEqual(processed, 0)
        to_thread.assert_not_awaited()

    async def test_learning_loop_continues_after_one_exception(self):
        live = XianyuLive.__new__(XianyuLive)
        calls = []

        async def process_once():
            calls.append(len(calls) + 1)
            if len(calls) == 1:
                raise RuntimeError("temporary")
            if len(calls) == 2:
                return 1
            raise asyncio.CancelledError()

        live.process_memory_learning_once = process_once
        with patch.object(main.asyncio, "sleep", AsyncMock()) as sleep:
            with self.assertRaises(asyncio.CancelledError):
                await live.memory_learning_loop()

        self.assertEqual(calls, [1, 2, 3])
        self.assertEqual(sleep.await_args_list[0].args, (5,))
        self.assertEqual(sleep.await_args_list[1].args, (2,))

    async def test_disabled_v2_does_not_start_learning_task(self):
        live = XianyuLive.__new__(XianyuLive)
        live.memory_learning_task = None
        fake_bot = SimpleNamespace(agent_v2_enabled=False)

        with patch.object(main, "bot", fake_bot, create=True), \
             patch.object(main.asyncio, "create_task") as create_task:
            task = live.start_memory_learning_task()

        self.assertIsNone(task)
        create_task.assert_not_called()


class BotMemoryLearningTest(unittest.TestCase):
    def test_bot_process_pending_memories_delegates_to_distiller(self):
        bot = XianyuReplyBot.__new__(XianyuReplyBot)
        bot.memory_distiller = SimpleNamespace(
            process_ready_jobs=Mock(return_value=3)
        )

        processed = bot.process_pending_memories(limit=7)

        self.assertEqual(processed, 3)
        bot.memory_distiller.process_ready_jobs.assert_called_once_with(limit=7)

    def test_factory_assembles_queue_distiller_and_orchestrator_on_one_database(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = os.path.join(tmpdir, "chat.db")
            with patch.dict(os.environ, {
                "CHAT_DB_PATH": db_path,
                "MEMORY_LEARNING_QUIET_SECONDS": "9",
                "MEMORY_AUTO_ACTIVATE_CONFIDENCE": "0.9",
            }, clear=False):
                components = create_agent_v2_components(object())

        memory_repository = components.orchestrator.memory_repository
        self.assertIs(components.manual_learning_queue.repository, memory_repository)
        self.assertIs(components.memory_distiller.repository, memory_repository)
        self.assertEqual(components.manual_learning_queue.quiet_seconds, 9)
        self.assertEqual(components.memory_distiller.auto_activate_confidence, 0.9)


if __name__ == "__main__":
    unittest.main()
