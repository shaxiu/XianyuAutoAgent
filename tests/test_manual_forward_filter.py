import unittest

from xianyu_telegram_bridge import TelegramBridge


class ManualForwardFilterTest(unittest.TestCase):
    def setUp(self):
        self.bridge = TelegramBridge(
            enabled=False,
            bot_token="",
            chat_id="",
            db_path="",
            account_name="test",
            service_name="test",
            account_path=".",
        )

    def test_mentions_are_internal_notes(self):
        text = "@uuuuuoisinbot 给他一个授权码脚本"
        entities = [{"type": "mention", "offset": 0, "length": 14}]
        self.assertEqual(self.bridge.normalize_manual_forward_text(text, entities), "")

    def test_internal_operation_words_are_not_forwarded(self):
        self.assertEqual(self.bridge.normalize_manual_forward_text("帮我检查一下这个客户怎么回事"), "")
        self.assertEqual(self.bridge.normalize_manual_forward_text("https://t.me/c/3967717274/5357 处理一下"), "")

    def test_plain_manual_reply_is_forwarded_by_default(self):
        self.assertEqual(self.bridge.normalize_manual_forward_text("截图看看"), "截图看看")
        self.assertEqual(self.bridge.normalize_manual_forward_text("没有发啊，蠢货"), "没有发啊，蠢货")

    def test_explicit_prefix_forces_forward_and_strips_prefix(self):
        self.assertEqual(self.bridge.normalize_manual_forward_text("发客户：截图看看"), "截图看看")
        self.assertEqual(self.bridge.normalize_manual_forward_text("回客户：稍等，我看下"), "稍等，我看下")
        self.assertEqual(self.bridge.normalize_manual_forward_text("回复客户: 稍等，我看下"), "稍等，我看下")


if __name__ == "__main__":
    unittest.main()
