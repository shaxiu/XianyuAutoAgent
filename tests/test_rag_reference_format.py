import unittest
import warnings

from loguru import logger

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
from main import XianyuLive

logger.disable("main")


class RagReferenceFormatTest(unittest.TestCase):
    def setUp(self):
        self.live = XianyuLive.__new__(XianyuLive)

    def test_empty_examples_returns_empty_string(self):
        self.assertEqual(self.live.format_item_reply_examples([]), "")

    def test_formats_item_reply_examples_for_prompt(self):
        examples = [
            {
                "user_question": "怎么观看？",
                "seller_answer": "深造播放器登录观看，拍下后发方式。",
            },
            {
                "user_question": "有资料吗",
                "seller_answer": "有电子资料，按课程说明发。",
            },
        ]

        text = self.live.format_item_reply_examples(examples)

        self.assertIn("【该商品历史人工回答参考】", text)
        self.assertIn("1. 用户问：怎么观看？", text)
        self.assertIn("卖家答：深造播放器登录观看，拍下后发方式。", text)
        self.assertIn("2. 用户问：有资料吗", text)
        self.assertIn("卖家答：有电子资料，按课程说明发。", text)
        self.assertIn("以上只是参考", text)

    def test_limits_long_question_and_answer(self):
        examples = [
            {
                "user_question": "问" * 120,
                "seller_answer": "答" * 160,
            }
        ]

        text = self.live.format_item_reply_examples(examples)

        self.assertIn("问" * 80, text)
        self.assertNotIn("问" * 100, text)
        self.assertIn("答" * 100, text)
        self.assertNotIn("答" * 130, text)


if __name__ == "__main__":
    unittest.main()
