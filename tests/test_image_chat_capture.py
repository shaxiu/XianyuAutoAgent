import unittest
import warnings

from loguru import logger

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
from main import XianyuLive

logger.disable("main")


class ImageChatCaptureTest(unittest.TestCase):
    def setUp(self):
        self.live = XianyuLive.__new__(XianyuLive)
        self.captured = []

        def fake_capture(message, reason="message"):
            self.captured.append((message, reason))
            return "capture.json"

        self.live.save_message_capture = fake_capture

    def test_recognizes_image_placeholder_message(self):
        self.assertTrue(self.live.is_image_placeholder_message("[图片]"))
        self.assertTrue(self.live.is_image_placeholder_message(" [图片] "))
        self.assertFalse(self.live.is_image_placeholder_message("[我已拍下，待付款]"))
        self.assertFalse(self.live.is_image_placeholder_message("有图片吗"))

    def test_capture_image_chat_message_saves_raw_message(self):
        raw_message = {"1": {"10": {"reminderContent": "[图片]"}}}

        captured = self.live.capture_image_chat_message_if_needed(raw_message, "[图片]")

        self.assertTrue(captured)
        self.assertEqual(self.captured, [(raw_message, "image_chat_message")])

    def test_capture_image_chat_message_ignores_text(self):
        raw_message = {"1": {"10": {"reminderContent": "你好"}}}

        captured = self.live.capture_image_chat_message_if_needed(raw_message, "你好")

        self.assertFalse(captured)
        self.assertEqual(self.captured, [])


if __name__ == "__main__":
    unittest.main()
