import unittest
import warnings

from loguru import logger

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
from main import XianyuLive

logger.disable("main")


class FakeContextManager:
    def __init__(self):
        self.last_question = "怎么观看"
        self.saved_examples = []
        self.examples = [
            {
                "user_question": "怎么观看",
                "seller_answer": "深造播放器登录观看，拍下后发方式。",
            }
        ]
        self.requested_examples = []

    def get_last_user_message_by_chat(self, chat_id, item_id):
        self.last_lookup = (chat_id, item_id)
        return self.last_question

    def save_item_reply_example(self, item_id, chat_id, user_question, seller_answer):
        self.saved_examples.append((item_id, chat_id, user_question, seller_answer))
        return True

    def get_item_reply_examples(self, item_id, current_question, limit=3):
        self.requested_examples.append((item_id, current_question, limit))
        return self.examples


class MainRagLearningFlowTest(unittest.TestCase):
    def setUp(self):
        self.live = XianyuLive.__new__(XianyuLive)
        self.live.context_manager = FakeContextManager()

    def test_learns_manual_reply_from_last_user_message(self):
        saved = self.live.learn_from_manual_reply(
            chat_id="chat1",
            item_id="item1",
            seller_answer="深造播放器登录观看，拍下后发方式。",
        )

        self.assertTrue(saved)
        self.assertEqual(
            self.live.context_manager.saved_examples,
            [("item1", "chat1", "怎么观看", "深造播放器登录观看，拍下后发方式。")],
        )

    def test_does_not_learn_manual_reply_without_last_user_message(self):
        self.live.context_manager.last_question = ""

        saved = self.live.learn_from_manual_reply(
            chat_id="chat1",
            item_id="item1",
            seller_answer="深造播放器登录观看",
        )

        self.assertFalse(saved)
        self.assertEqual(self.live.context_manager.saved_examples, [])

    def test_appends_item_reply_examples_to_item_description(self):
        enriched = self.live.append_item_reply_examples_to_description(
            item_description="当前商品的信息如下：{}",
            item_id="item1",
            current_question="怎么登录",
        )

        self.assertIn("当前商品的信息如下：{}", enriched)
        self.assertIn("【该商品历史人工回答参考】", enriched)
        self.assertIn("深造播放器登录观看", enriched)
        self.assertEqual(self.live.context_manager.requested_examples, [("item1", "怎么登录", 3)])

    def test_appends_nothing_when_no_examples(self):
        self.live.context_manager.examples = []

        enriched = self.live.append_item_reply_examples_to_description(
            item_description="当前商品的信息如下：{}",
            item_id="item1",
            current_question="怎么登录",
        )

        self.assertEqual(enriched, "当前商品的信息如下：{}")


if __name__ == "__main__":
    unittest.main()
