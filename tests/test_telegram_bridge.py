import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

import xianyu_telegram_bridge
from xianyu_telegram_bridge import TelegramBridge, TelegramClient


class FakeTelegramClient:
    def __init__(self):
        self.created_topics = []
        self.sent_messages = []
        self.sent_photos = []
        self.sent_videos = []
        self.edited_messages = []
        self.next_message_id = 1000
        self.edit_should_fail = False
        self.edited_topics = []
        self.downloaded_files = []

    def create_forum_topic(self, chat_id, name):
        self.created_topics.append({"chat_id": chat_id, "name": name})
        return {"ok": True, "result": {"message_thread_id": 200 + len(self.created_topics)}}

    def edit_forum_topic(self, chat_id, message_thread_id, name):
        self.edited_topics.append({"chat_id": chat_id, "message_thread_id": message_thread_id, "name": name})
        return {"ok": True, "result": True}

    def send_message(self, chat_id, text, message_thread_id=None, **kwargs):
        self.next_message_id += 1
        payload = {
            "chat_id": chat_id,
            "text": text,
            "message_thread_id": message_thread_id,
            "message_id": self.next_message_id,
            **kwargs,
        }
        self.sent_messages.append(payload)
        return {"ok": True, "result": {"message_id": self.next_message_id}}

    def send_photo(self, chat_id, photo, caption="", message_thread_id=None):
        self.next_message_id += 1
        payload = {"chat_id": chat_id, "photo": photo, "caption": caption, "message_thread_id": message_thread_id, "message_id": self.next_message_id}
        self.sent_photos.append(payload)
        return {"ok": True, "result": {"message_id": self.next_message_id}}

    def send_video(self, chat_id, video, caption="", message_thread_id=None):
        self.next_message_id += 1
        payload = {"chat_id": chat_id, "video": video, "caption": caption, "message_thread_id": message_thread_id, "message_id": self.next_message_id}
        self.sent_videos.append(payload)
        return {"ok": True, "result": {"message_id": self.next_message_id}}

    def get_file(self, file_id):
        return {"ok": True, "result": {"file_path": f"photos/{file_id}.jpg"}}

    def download_file(self, file_path, destination):
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(b"fake-media")
        self.downloaded_files.append({"file_path": file_path, "destination": destination})
        return True

    def edit_message_text(self, chat_id, message_id, text, **kwargs):
        if self.edit_should_fail:
            return {"ok": False, "description": "forced edit failure"}
        payload = {"chat_id": chat_id, "message_id": message_id, "text": text, **kwargs}
        self.edited_messages.append(payload)
        return {"ok": True, "result": {"message_id": message_id}}


class TelegramBridgeTest(unittest.TestCase):
    def make_bridge(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        fake = FakeTelegramClient()
        state_path = Path(temp.name) / "xianyu_agent.db"
        license_path = Path(temp.name) / "codes.json"
        license_path.write_text("[]", encoding="utf-8")
        bridge = TelegramBridge(
            enabled=True,
            bot_token="test-token",
            chat_id="-1003967717274",
            db_path=str(Path(temp.name) / "bridge.db"),
            account_name="马车旁的杨桃",
            service_name="xianyuautoagent",
            account_path="/tmp/account",
            client=fake,
        )
        bridge.state_db_path = str(state_path)
        bridge.legacy_license_path = str(license_path)
        return bridge, fake

    def test_customer_topic_created_once_and_customer_message_format(self):
        bridge, fake = self.make_bridge()
        thread_id = bridge.push_customer_message(
            chat_id="chat-a",
            user_id="user-a",
            item_id="item-a",
            customer_name="黑马博士",
            text="你好",
        )
        second_thread_id = bridge.push_customer_message(
            chat_id="chat-a",
            user_id="user-a",
            item_id="item-a",
            customer_name="黑马博士",
            text="还在吗",
        )
        self.assertEqual(thread_id, second_thread_id)
        self.assertEqual(fake.created_topics[0]["name"], "马车旁的杨桃｜黑马博士")
        self.assertEqual(fake.sent_messages[0]["message_thread_id"], thread_id)
        self.assertEqual(fake.sent_messages[0]["text"], "客户：你好")
        self.assertEqual(fake.sent_messages[1]["text"], "客户：还在吗")

    def test_bad_system_status_is_not_used_as_topic_customer_name(self):
        bridge, fake = self.make_bridge()
        thread_id = bridge.push_customer_message(
            chat_id="chat-paid",
            user_id="2484877947",
            item_id="item-paid",
            customer_name="等待你发货",
            text="[我已付款，等待你发货]",
        )
        self.assertIsNotNone(thread_id)
        self.assertEqual(fake.created_topics[0]["name"], "马车旁的杨桃｜买家7947")

    def test_existing_bad_topic_title_is_renamed_when_real_customer_name_arrives(self):
        bridge, fake = self.make_bridge()
        thread_id = bridge.ensure_customer_topic("chat-paid", "2484877947", "item-paid", "等待你发货")
        same_thread_id = bridge.ensure_customer_topic("chat-paid", "2484877947", "item-paid", "Chen22丶")
        self.assertEqual(thread_id, same_thread_id)
        self.assertEqual(fake.edited_topics[-1]["message_thread_id"], thread_id)
        self.assertEqual(fake.edited_topics[-1]["name"], "马车旁的杨桃｜Chen22丶")

    def test_ai_and_auto_delivery_formats(self):
        bridge, fake = self.make_bridge()
        bridge.push_ai_reply("chat-a", "user-a", "item-a", "黑马博士", "可以的")
        bridge.push_auto_delivery("chat-a", "user-a", "item-a", "黑马博士", "发货内容")
        self.assertEqual(fake.sent_messages[0]["text"], "AI：可以的")
        self.assertEqual(fake.sent_messages[1]["text"], "自动发货：发货内容")

    def test_general_project_notification_has_no_customer_thread(self):
        bridge, fake = self.make_bridge()
        bridge.notify_project("⚠️ 闲鱼账号告警\n\n账号：马车旁的杨桃")
        self.assertIsNone(fake.sent_messages[0]["message_thread_id"])
        self.assertIn("闲鱼账号告警", fake.sent_messages[0]["text"])

    def test_status_change_sends_visible_update_once_and_edits_panel(self):
        bridge, fake = self.make_bridge()

        bridge.update_status_panel(status="在线", detail="连接恢复", last_error="无")
        bridge.update_status_panel(status="在线", detail="连接恢复", last_error="无")

        visible_updates = [message for message in fake.sent_messages if "闲鱼状态更新" in message["text"]]
        self.assertEqual(len(visible_updates), 1)
        self.assertIn("连接恢复", visible_updates[0]["text"])
        self.assertTrue(fake.edited_messages)

    def test_tg_reply_forwards_plain_text_by_default(self):
        bridge, fake = self.make_bridge()
        thread_id = bridge.ensure_customer_topic("chat-a", "user-a", "item-a", "黑马博士")
        update = {
            "update_id": 1,
            "message": {
                "message_id": 10,
                "message_thread_id": thread_id,
                "chat": {"id": -1003967717274},
                "from": {"id": 123, "is_bot": False},
                "text": "发给客户的话",
            },
        }
        bridge.handle_update(update)
        pending = bridge.claim_pending_outbox()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["text"], "发给客户的话")
        self.assertEqual(fake.sent_messages[-1]["text"], "已加入发给客户队列")

        update["update_id"] = 2
        update["message"]["text"] = "发客户：发给客户的话"
        bridge.handle_update(update)
        pending = bridge.claim_pending_outbox()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["text"], "发给客户的话")
        self.assertEqual(fake.sent_messages[-1]["text"], "已加入发给客户队列")

    def test_xianyu_remote_photo_is_downloaded_before_send(self):
        bridge, fake = self.make_bridge()
        bridge.download_remote_media = lambda url, media_type: "/tmp/downloaded-xianyu-photo.jpg"

        bridge.push_customer_media("chat-a", "user-a", "item-a", "黑马博士", "图片", media_url="https://img.alicdn.com/imgextra/i2/example.jpg")

        self.assertEqual(fake.sent_photos[-1]["photo"], "/tmp/downloaded-xianyu-photo.jpg")
        self.assertIn("客户：图片", fake.sent_photos[-1]["caption"])

    def test_customer_photo_and_video_are_sent_to_topic(self):
        bridge, fake = self.make_bridge()
        thread_id = bridge.push_customer_media("chat-a", "user-a", "item-a", "黑马博士", "图片", media_url="https://example.com/a.jpg", caption="看一下")
        self.assertIsNotNone(thread_id)
        self.assertEqual(fake.sent_photos[-1]["photo"], "https://example.com/a.jpg")
        self.assertIn("客户：图片", fake.sent_photos[-1]["caption"])

        bridge.push_customer_media("chat-a", "user-a", "item-a", "黑马博士", "视频", media_url="https://example.com/a.mp4")
        self.assertEqual(fake.sent_videos[-1]["video"], "https://example.com/a.mp4")
        self.assertIn("客户：视频", fake.sent_videos[-1]["caption"])

    def test_tg_photo_reply_is_downloaded_and_queued_as_media(self):
        bridge, fake = self.make_bridge()
        bridge.public_media_base_url = "https://media.example.test"
        thread_id = bridge.ensure_customer_topic("chat-a", "user-a", "item-a", "黑马博士")
        update = {
            "update_id": 3,
            "message": {
                "message_id": 30,
                "message_thread_id": thread_id,
                "chat": {"id": -1003967717274},
                "from": {"id": 123, "is_bot": False},
                "caption": "发客户：这张图",
                "photo": [
                    {"file_id": "small", "file_unique_id": "u-small", "width": 10, "height": 10},
                    {"file_id": "large", "file_unique_id": "u-large", "width": 100, "height": 100},
                ],
            },
        }

        bridge.handle_update(update)
        pending = bridge.claim_pending_outbox()

        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["media_type"], "图片")
        self.assertEqual(pending[0]["media_file_id"], "large")
        self.assertTrue(pending[0]["media_local_path"])
        self.assertTrue(pending[0]["media_public_url"].startswith("https://media.example.test/"))
        self.assertIn("这张图", pending[0]["text"])
        self.assertEqual(fake.sent_messages[-1]["text"], "已加入发给客户媒体队列")

    def test_mark_sent_edits_ack_and_falls_back_when_edit_fails(self):
        bridge, fake = self.make_bridge()
        thread_id = bridge.ensure_customer_topic("chat-a", "user-a", "item-a", "黑马博士")
        outbox_id = bridge.enqueue_outbox(
            mapping=bridge.get_mapping_by_topic(thread_id),
            text="第一条",
            tg_ack_message_id=1234,
        )
        bridge.mark_outbox_sent(outbox_id, "第一条")
        self.assertEqual(fake.edited_messages[-1]["text"], "已发出")

        fake.edit_should_fail = True
        outbox_id = bridge.enqueue_outbox(
            mapping=bridge.get_mapping_by_topic(thread_id),
            text="第二条",
            tg_ack_message_id=1235,
        )
        bridge.mark_outbox_sent(outbox_id, "第二条")
        self.assertEqual(fake.sent_messages[-1]["text"], "已发出")

    def test_topic_commands_order_status_and_redeliver(self):
        bridge, fake = self.make_bridge()
        thread_id = bridge.ensure_customer_topic("chat-a", "user-a", "item-a", "黑马博士")
        state = bridge.unified_state()
        self.assertIsNotNone(state)
        state.upsert_order(
            "chat-a",
            "user-a",
            "item-a",
            "黑马博士",
            payment_status="confirmed",
            confirmation_status="confirmed",
            delivery_status="delivered",
            license_code="TEATIME-USED",
        )
        with state.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO license_codes(code,status,chat_id,user_id,item_id,customer_name,used_at,updated_at) VALUES('TEATIME-USED','used','chat-a','user-a','item-a','黑马博士','2026-01-01T00:00:00','2026-01-01T00:00:00')"
            )
            conn.commit()

        for idx, text in enumerate(["/order", "/status", "/inventory", "/hold", "/resume", "/confirm_paid", "/redeliver"], start=20):
            bridge.handle_update({
                "update_id": idx,
                "message": {
                    "message_id": idx,
                    "message_thread_id": thread_id,
                    "chat": {"id": -1003967717274},
                    "from": {"id": 123, "is_bot": False},
                    "text": text,
                },
            })

        self.assertTrue(any("订单状态" in m["text"] for m in fake.sent_messages))
        self.assertTrue(any("业务状态" in m["text"] for m in fake.sent_messages))
        self.assertTrue(any("已加入补发队列" in m["text"] for m in fake.sent_messages))
        pending = bridge.claim_pending_outbox()
        self.assertEqual(len(pending), 1)
        self.assertIn("TEATIME-USED", pending[0]["text"])
    def test_telegram_client_urllib_honors_proxy_env(self):
        original_requests = xianyu_telegram_bridge.requests
        original_proxy = os.environ.get("TG_BRIDGE_PROXY")
        original_urlopen = xianyu_telegram_bridge.urllib.request.urlopen
        original_build_opener = xianyu_telegram_bridge.urllib.request.build_opener
        calls = []

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return b'{"ok": true, "result": {"username": "bot"}}'

        class FakeOpener:
            def open(self, request, timeout=None):
                calls.append({"request": request, "timeout": timeout})
                return FakeResponse()

        def fake_build_opener(proxy_handler):
            calls.append({"proxy_handler": proxy_handler})
            return FakeOpener()

        def fail_urlopen(*args, **kwargs):
            raise AssertionError("urllib fallback used without proxy opener")

        try:
            xianyu_telegram_bridge.requests = None
            os.environ["TG_BRIDGE_PROXY"] = "http://127.0.0.1:7892"
            xianyu_telegram_bridge.urllib.request.urlopen = fail_urlopen
            xianyu_telegram_bridge.urllib.request.build_opener = fake_build_opener
            client = TelegramClient("token", timeout=7)
            result = client._request("getMe", {})
        finally:
            xianyu_telegram_bridge.requests = original_requests
            xianyu_telegram_bridge.urllib.request.urlopen = original_urlopen
            xianyu_telegram_bridge.urllib.request.build_opener = original_build_opener
            if original_proxy is None:
                os.environ.pop("TG_BRIDGE_PROXY", None)
            else:
                os.environ["TG_BRIDGE_PROXY"] = original_proxy

        self.assertTrue(result["ok"])
        self.assertEqual(calls[0]["proxy_handler"].proxies["http"], "http://127.0.0.1:7892")
        self.assertEqual(calls[1]["timeout"], 7)


if __name__ == "__main__":
    unittest.main()
