import os
import tempfile
import unittest

from loguru import logger

from context_manager import ChatContextManager

logger.disable("context_manager")


class ItemReplyExamplesTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "chat_history.db")
        self.manager = ChatContextManager(db_path=self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_get_last_user_message_by_chat_for_item(self):
        self.manager.add_message_by_chat("chat1", "buyer", "item1", "user", "第一句")
        self.manager.add_message_by_chat("chat1", "seller", "item1", "assistant", "卖家回复")
        self.manager.add_message_by_chat("chat1", "buyer", "item2", "user", "别的商品")
        self.manager.add_message_by_chat("chat1", "buyer", "item1", "user", "怎么观看")

        last_message = self.manager.get_last_user_message_by_chat("chat1", "item1")

        self.assertEqual(last_message, "怎么观看")

    def test_save_and_retrieve_item_reply_example_by_same_item(self):
        saved = self.manager.save_item_reply_example(
            "item1",
            "chat1",
            "怎么观看",
            "深造播放器登录观看，拍下后发方式。",
        )

        examples = self.manager.get_item_reply_examples("item1", "怎么登录观看", limit=3)

        self.assertTrue(saved)
        self.assertEqual(len(examples), 1)
        self.assertEqual(examples[0]["user_question"], "怎么观看")
        self.assertEqual(examples[0]["seller_answer"], "深造播放器登录观看，拍下后发方式。")
        self.assertEqual(examples[0]["item_id"], "item1")

    def test_retrieval_does_not_cross_items(self):
        self.manager.save_item_reply_example("item1", "chat1", "怎么观看", "item1答案")
        self.manager.save_item_reply_example("item2", "chat2", "怎么观看", "item2答案")

        examples = self.manager.get_item_reply_examples("item2", "怎么观看", limit=3)

        self.assertEqual([example["seller_answer"] for example in examples], ["item2答案"])

    def test_duplicate_question_answer_is_not_saved_twice(self):
        first = self.manager.save_item_reply_example("item1", "chat1", "怎么观看", "深造播放器看")
        second = self.manager.save_item_reply_example("item1", "chat1", "怎么观看", "深造播放器看")

        examples = self.manager.get_item_reply_examples("item1", "怎么观看", limit=10)

        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(len(examples), 1)

    def test_unsafe_manual_answer_is_not_learned(self):
        saved = self.manager.save_item_reply_example("item1", "chat1", "怎么联系", "加我微信发你")

        examples = self.manager.get_item_reply_examples("item1", "怎么联系", limit=3)

        self.assertFalse(saved)
        self.assertEqual(examples, [])

    def test_empty_or_too_short_examples_are_not_saved(self):
        self.assertFalse(self.manager.save_item_reply_example("item1", "chat1", "", "深造播放器看"))
        self.assertFalse(self.manager.save_item_reply_example("item1", "chat1", "怎么观看", "好"))
        self.assertEqual(self.manager.get_item_reply_examples("item1", "怎么观看", limit=3), [])


if __name__ == "__main__":
    unittest.main()
