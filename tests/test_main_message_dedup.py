import json
import os
import tempfile
import time
import unittest
import warnings
from unittest.mock import Mock, patch

from loguru import logger

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
import main
from customer_service.repository import CustomerServiceRepository
from main import XianyuLive

logger.disable("main")


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)


class FakeBot:
    def __init__(self):
        self.calls = []
        self.last_intent = "default"
        self.agent_v2_enabled = False

    def generate_reply(self, message, item_description, **kwargs):
        self.calls.append({
            "message": message,
            "item_description": item_description,
            **kwargs,
        })
        return "书里有详细解析。"


class FakeContextManager:
    def __init__(self):
        self.messages = []

    def has_paid_order(self, buyer_id, item_id):
        return False

    def get_context_by_chat(self, chat_id):
        return []

    def add_message_by_chat(self, chat_id, user_id, item_id, role, content):
        self.messages.append((chat_id, user_id, item_id, role, content))

    def increment_bargain_count_by_chat(self, chat_id):
        return None

    def get_bargain_count_by_chat(self, chat_id):
        return 0


class MainMessageDedupTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.live = XianyuLive.__new__(XianyuLive)
        self.live.myid = "seller-1"
        self.live.message_expire_time = 300000
        self.live.capture_non_chat_messages = False
        self.live.manual_mode_conversations = set()
        self.live.manual_mode_timestamps = {}
        self.live.manual_mode_timeout = 0
        self.live.toggle_keywords = "。"
        self.live.simulate_human_typing = False
        self.live.reply_only_for_my_items = True
        self.live.context_manager = FakeContextManager()
        self.live.customer_service_repository = CustomerServiceRepository(
            os.path.join(self.tmpdir.name, "chat.db")
        )
        self.live.get_current_item_info = lambda item_id, current_question: {
            "title": "四年级课程",
            "desc": "配套解析",
            "soldPrice": "100",
            "quantity": 1,
            "skuList": [],
            "trackParams": {"sellerId": "seller-1"},
        }
        self.live.append_course_knowledge_to_description = (
            lambda desc, question, context_text="": desc
        )
        self.live.append_item_reply_examples_to_description = (
            lambda desc, item_id, question: desc
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def chat_sync_package(self):
        create_time = int(time.time() * 1000)
        decrypted = {
            "1": {
                "2": "chat123@goofish",
                "5": create_time,
                "10": {
                    "reminderTitle": "家长",
                    "senderUserId": "buyer-1",
                    "reminderContent": "有解析吗",
                    "reminderUrl": (
                        "fleamarket://message_chat?itemId=item-1&"
                        "messageId=message-unique-1&sid=chat123"
                    ),
                    "extJson": json.dumps({"messageId": "message-unique-1"}),
                },
            }
        }
        package = {
            "headers": {"mid": "mid-1", "sid": "sid-1"},
            "body": {"syncPushPackage": {"data": [{"data": "encrypted"}]}},
        }
        return package, decrypted

    async def test_same_message_id_only_generates_and_sends_one_reply(self):
        package, decrypted = self.chat_sync_package()
        websocket = FakeWebSocket()
        fake_bot = FakeBot()

        with patch.object(main, "decrypt", return_value=json.dumps(decrypted)), \
             patch.object(main, "bot", fake_bot, create=True):
            await self.live.handle_message(package, websocket)
            await self.live.handle_message(package, websocket)

        self.assertEqual(len(fake_bot.calls), 1)
        self.assertEqual(fake_bot.calls[0]["chat_id"], "chat123")
        self.assertEqual(fake_bot.calls[0]["item_id"], "item-1")
        visible_replies = [
            json.loads(payload)
            for payload in websocket.sent
            if "body" in json.loads(payload)
        ]
        self.assertEqual(len(visible_replies), 1)
        self.assertEqual(len(websocket.sent), 3)  # 两次 ACK + 一次客服回复

    async def test_v2_uses_structured_evidence_instead_of_legacy_prompt_injection(self):
        package, decrypted = self.chat_sync_package()
        websocket = FakeWebSocket()
        fake_bot = FakeBot()
        fake_bot.agent_v2_enabled = True
        legacy_course_lookup = Mock(side_effect=AssertionError("legacy course injection"))
        legacy_example_lookup = Mock(side_effect=AssertionError("legacy example injection"))
        self.live.append_course_knowledge_to_description = legacy_course_lookup
        self.live.append_item_reply_examples_to_description = legacy_example_lookup

        with patch.object(main, "decrypt", return_value=json.dumps(decrypted)), \
             patch.object(main, "bot", fake_bot, create=True):
            await self.live.handle_message(package, websocket)

        self.assertEqual(len(fake_bot.calls), 1)
        legacy_course_lookup.assert_not_called()
        legacy_example_lookup.assert_not_called()


if __name__ == "__main__":
    unittest.main()
