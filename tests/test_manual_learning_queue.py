import json
import os
import tempfile
import time
import unittest
import warnings
from datetime import datetime, timedelta
from unittest.mock import patch

from loguru import logger

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
import main
from XianyuAgent import XianyuReplyBot
from customer_service.manual_learning import (
    ManualLearningQueue,
    extract_open_customer_turn,
)
from customer_service.memory_repository import MemoryRepository
from main import XianyuLive

logger.disable("main")


class ManualLearningQueueTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.repository = MemoryRepository(os.path.join(self.tmpdir.name, "chat.db"))
        self.queue = ManualLearningQueue(self.repository, quiet_seconds=5)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_extracts_customer_messages_after_last_assistant(self):
        context = [
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "旧回答"},
            {"role": "user", "content": "有群吗"},
            {"role": "system", "content": "内部状态"},
            {"role": "user", "content": "有老师带吗"},
        ]

        result = extract_open_customer_turn(context)

        self.assertEqual(result, ["有群吗", "有老师带吗"])

    def test_extract_open_turn_limits_to_latest_three_customer_messages(self):
        context = [
            {"role": "user", "content": str(index)}
            for index in range(5)
        ]
        self.assertEqual(extract_open_customer_turn(context), ["2", "3", "4"])

    def test_consecutive_seller_fragments_share_one_job(self):
        now = datetime(2026, 7, 10, 12, 0, 0)
        first_id = self.queue.capture(
            "chat1", "item1", None, ["有群吗"], "主要自己学", now
        )
        second_id = self.queue.capture(
            "chat1",
            "item1",
            None,
            ["有群吗"],
            "书里有解析",
            now + timedelta(seconds=3),
        )

        job = self.repository.get_learning_job(first_id)
        self.assertEqual(first_id, second_id)
        self.assertEqual(job.seller_fragments, ["主要自己学", "书里有解析"])

    def test_fragment_after_quiet_window_creates_new_job(self):
        now = datetime(2026, 7, 10, 12, 0, 0)
        first_id = self.queue.capture(
            "chat1", "item1", None, ["有群吗"], "主要自己学", now
        )
        second_id = self.queue.capture(
            "chat1",
            "item1",
            None,
            ["有群吗"],
            "书里有解析",
            now + timedelta(seconds=6),
        )

        self.assertNotEqual(first_id, second_id)
        self.assertEqual(
            self.repository.get_learning_job(first_id).seller_fragments,
            ["主要自己学"],
        )

    def test_continuation_without_new_customer_turn_joins_recent_job(self):
        now = datetime(2026, 7, 10, 12, 0, 0)
        job_id = self.queue.capture(
            "chat1", "item1", None, ["有群吗"], "主要自己学", now
        )

        continued_id = self.queue.capture_continuation(
            "chat1",
            "item1",
            None,
            "书里有解析",
            now + timedelta(seconds=3),
        )

        self.assertEqual(continued_id, job_id)
        self.assertEqual(
            self.repository.get_learning_job(job_id).seller_fragments,
            ["主要自己学", "书里有解析"],
        )

    def test_continuation_never_creates_an_empty_customer_job(self):
        result = self.queue.capture_continuation(
            "chat1",
            "item1",
            None,
            "补充说明",
            datetime(2026, 7, 10, 12, 0, 0),
        )
        self.assertIsNone(result)

    def test_bot_does_not_create_job_without_open_customer_turn(self):
        class FailQueue:
            def capture(self, *args, **kwargs):
                raise AssertionError("queue should not be called")

        bot = XianyuReplyBot.__new__(XianyuReplyBot)
        bot.manual_learning_queue = FailQueue()

        result = bot.capture_manual_reply(
            "chat1",
            "item1",
            [{"role": "assistant", "content": "之前已回复"}],
            "补充说明",
        )

        self.assertIsNone(result)

    def test_bot_appends_second_seller_fragment_to_existing_job(self):
        now = datetime(2026, 7, 10, 12, 0, 0)
        job_id = self.queue.capture(
            "chat1", "item1", None, ["有群吗"], "主要自己学", now
        )
        bot = XianyuReplyBot.__new__(XianyuReplyBot)
        bot.manual_learning_queue = self.queue

        with patch("customer_service.manual_learning.datetime") as clock:
            clock.utcnow.return_value = now + timedelta(seconds=3)
            result = bot.capture_manual_reply(
                "chat1",
                "item1",
                [{"role": "assistant", "content": "主要自己学"}],
                "书里有解析",
            )

        self.assertEqual(result, job_id)
        self.assertEqual(
            self.repository.get_learning_job(job_id).seller_fragments,
            ["主要自己学", "书里有解析"],
        )


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)


class FakeContextManager:
    def __init__(self):
        self.context = [{"role": "user", "content": "有群吗"}]
        self.messages = []

    def get_context_by_chat(self, chat_id):
        return list(self.context)

    def add_message_by_chat(self, chat_id, user_id, item_id, role, content):
        self.messages.append((chat_id, user_id, item_id, role, content))
        self.context.append({"role": role, "content": content})


class FakeLearningBot:
    agent_v2_enabled = True

    def __init__(self):
        self.calls = []

    def capture_manual_reply(self, **kwargs):
        self.calls.append(kwargs)
        return 1


class ManualLearningMainIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def test_seller_reply_is_captured_with_context_before_assistant_write(self):
        live = XianyuLive.__new__(XianyuLive)
        live.myid = "seller-1"
        live.message_expire_time = 300000
        live.capture_non_chat_messages = False
        live.toggle_keywords = "。"
        live.reply_only_for_my_items = True
        live.context_manager = FakeContextManager()
        live.learn_from_manual_reply = lambda chat_id, item_id, answer: True
        live.get_current_item_info = lambda item_id, current_question: {
            "trackParams": {"sellerId": "seller-1"},
        }
        package = {
            "headers": {"mid": "mid-1", "sid": "sid-1"},
            "body": {"syncPushPackage": {"data": [{"data": "encrypted"}]}},
        }
        decrypted = {
            "1": {
                "2": "chat1@goofish",
                "5": int(time.time() * 1000),
                "10": {
                    "reminderTitle": "卖家",
                    "senderUserId": "seller-1",
                    "reminderContent": "主要是自己学",
                    "reminderUrl": "fleamarket://message_chat?itemId=item1&sid=chat1",
                },
            }
        }
        bot = FakeLearningBot()

        with patch.object(main, "decrypt", return_value=json.dumps(decrypted)), \
             patch.object(main, "bot", bot, create=True):
            await live.handle_message(package, FakeWebSocket())

        self.assertEqual(len(bot.calls), 1)
        self.assertEqual(
            bot.calls[0]["context"],
            [{"role": "user", "content": "有群吗"}],
        )
        self.assertEqual(live.context_manager.context[-1]["role"], "assistant")


if __name__ == "__main__":
    unittest.main()
