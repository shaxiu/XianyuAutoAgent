import os
import tempfile
import unittest

from loguru import logger

from context_manager import ChatContextManager

logger.disable("context_manager")


class LatestChatByUserIdTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.manager = ChatContextManager(db_path=os.path.join(self.tmpdir.name, "chat.db"))

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_get_latest_chat_by_user_id(self):
        self.manager.add_message_by_chat("chat-old", "buyer1", "item-old", "user", "旧消息")
        self.manager.add_message_by_chat("chat-new", "buyer1", "item-new", "user", "新消息")

        result = self.manager.get_latest_chat_by_user_id("buyer1")

        self.assertEqual(result, {"chat_id": "chat-new", "item_id": "item-new"})

    def test_get_latest_chat_by_user_id_returns_none_when_missing(self):
        self.assertIsNone(self.manager.get_latest_chat_by_user_id("missing"))

    def test_get_latest_buyer_by_chat_id(self):
        self.manager.add_message_by_chat("chat1", "buyer-old", "item-old", "user", "旧买家消息")
        self.manager.add_message_by_chat("chat1", "seller", "item-old", "assistant", "卖家回复")
        self.manager.add_message_by_chat("chat1", "buyer-new", "item-new", "user", "新买家消息")

        result = self.manager.get_latest_buyer_by_chat_id("chat1")

        self.assertEqual(result, {"buyer_id": "buyer-new", "chat_id": "chat1", "item_id": "item-new"})

    def test_get_latest_buyer_by_chat_id_returns_none_when_missing(self):
        self.assertIsNone(self.manager.get_latest_buyer_by_chat_id("missing-chat"))


if __name__ == "__main__":
    unittest.main()
