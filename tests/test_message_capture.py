import json
import os
import tempfile
import unittest
import warnings

from loguru import logger

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
from main import XianyuLive

logger.disable("main")


class MessageCaptureTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.live = XianyuLive.__new__(XianyuLive)
        self.live.capture_non_chat_messages = True
        self.live.message_capture_dir = self.tmpdir.name

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_save_message_capture_writes_json_file(self):
        path = self.live.save_message_capture({"kind": "image", "contentType": 2}, reason="non_chat_message")

        self.assertTrue(os.path.exists(path))
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)

        self.assertEqual(data["reason"], "non_chat_message")
        self.assertEqual(data["message"], {"kind": "image", "contentType": 2})
        self.assertIn("captured_at", data)

    def test_save_message_capture_returns_empty_when_disabled(self):
        self.live.capture_non_chat_messages = False

        path = self.live.save_message_capture({"kind": "image"}, reason="non_chat_message")

        self.assertEqual(path, "")
        self.assertEqual(os.listdir(self.tmpdir.name), [])

    def test_save_message_capture_sanitizes_reason_for_filename(self):
        path = self.live.save_message_capture({"kind": "image"}, reason="non/chat message")

        self.assertTrue(os.path.basename(path).startswith("non_chat_message_"))


if __name__ == "__main__":
    unittest.main()
