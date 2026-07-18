import asyncio
import base64
import json
import sys
import time
import types
import unittest
from pathlib import Path


class _Logger:
    def debug(self, *args, **kwargs):
        pass

    def info(self, *args, **kwargs):
        pass

    def warning(self, *args, **kwargs):
        pass

    def error(self, *args, **kwargs):
        pass

    def remove(self, *args, **kwargs):
        pass

    def add(self, *args, **kwargs):
        pass


_STUBBED_MODULE_NAMES = [
    "loguru",
    "dotenv",
    "websockets",
    "XianyuApis",
    "XianyuAgent",
    "context_manager",
    "xianyu_telegram_bridge",
    "utils",
    "utils.xianyu_utils",
]


def _install_import_stubs():
    originals = {name: sys.modules.get(name) for name in _STUBBED_MODULE_NAMES}
    loguru = types.ModuleType("loguru")
    setattr(loguru, "logger", _Logger())
    sys.modules["loguru"] = loguru

    dotenv = types.ModuleType("dotenv")
    setattr(dotenv, "load_dotenv", lambda *args, **kwargs: None)
    setattr(dotenv, "set_key", lambda *args, **kwargs: None)
    sys.modules["dotenv"] = dotenv

    websockets = types.ModuleType("websockets")
    websockets.exceptions = types.SimpleNamespace(ConnectionClosed=Exception)
    websockets.connect = lambda *args, **kwargs: None
    sys.modules["websockets"] = websockets

    xianyu_apis = types.ModuleType("XianyuApis")

    class XianyuApis:
        def __init__(self):
            self.session = types.SimpleNamespace(cookies={})

    setattr(xianyu_apis, "XianyuApis", XianyuApis)
    sys.modules["XianyuApis"] = xianyu_apis

    xianyu_agent = types.ModuleType("XianyuAgent")

    class XianyuReplyBot:
        last_intent = None

        def generate_reply(self, *args, **kwargs):
            return "-"

    setattr(xianyu_agent, "XianyuReplyBot", XianyuReplyBot)
    sys.modules["XianyuAgent"] = xianyu_agent

    context_manager = types.ModuleType("context_manager")

    class ChatContextManager:
        pass

    setattr(context_manager, "ChatContextManager", ChatContextManager)
    sys.modules["context_manager"] = context_manager

    bridge = types.ModuleType("xianyu_telegram_bridge")

    class TelegramBridge:
        enabled = False

        @classmethod
        def from_env(cls, *args, **kwargs):
            return cls()

    setattr(bridge, "TelegramBridge", TelegramBridge)
    sys.modules["xianyu_telegram_bridge"] = bridge

    utils_pkg = types.ModuleType("utils")
    sys.modules["utils"] = utils_pkg

    xianyu_utils = types.ModuleType("utils.xianyu_utils")
    setattr(xianyu_utils, "generate_mid", lambda: "mid-test")
    setattr(xianyu_utils, "generate_uuid", lambda: "uuid-test")
    setattr(xianyu_utils, "trans_cookies", lambda value: {"unb": "seller-id", "tracknick": "seller"})
    setattr(xianyu_utils, "generate_device_id", lambda value: "device-test")
    setattr(xianyu_utils, "decrypt", lambda value: "{}")
    sys.modules["utils.xianyu_utils"] = xianyu_utils
    return originals


def _restore_import_stubs(originals):
    for name in _STUBBED_MODULE_NAMES:
        original = originals[name]
        if original is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = original


_ORIGINAL_MODULES = _install_import_stubs()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import main  # noqa: E402
_restore_import_stubs(_ORIGINAL_MODULES)


class FakeContextManager:
    def __init__(self):
        self.messages = []
        self.delivery_status = {}
        self.manual_status = {}

    def add_message_by_chat(self, *args):
        if len(args) == 5:
            chat_id, user_id, item_id, role, content = args
            self.messages.append({
                "chat_id": chat_id,
                "user_id": user_id,
                "item_id": item_id,
                "role": role,
                "content": content,
            })
        else:
            self.messages.append(args)

    def _delivery_key(self, chat_id, user_id, item_id):
        return (str(chat_id or ""), str(user_id or ""), str(item_id or ""))

    def recent_assistant_message_exists(self, chat_id, content, within_seconds=300):
        return any(
            isinstance(msg, dict)
            and msg["chat_id"] == chat_id
            and msg["role"] == "assistant"
            and msg["content"] == content
            for msg in self.messages
        )

    def _delivery_markers(self):
        return [
            "pan.quark.cn",
            "我用夸克网盘给你分享",
            "[我已发货",
            "我已发货，请查看发货凭证",
            "脚本授权码",
            "TEATIME-",
            "teatime-license.dahucn.top",
            "授权码暂时缺货",
        ]

    def is_delivery_message(self, content):
        return any(marker in str(content or "") for marker in self._delivery_markers())

    def recent_assistant_delivery_exists(self, chat_id, item_id, within_seconds=86400):
        delivery_markers = self._delivery_markers()
        return any(
            isinstance(msg, dict)
            and msg["chat_id"] == chat_id
            and msg["item_id"] == item_id
            and msg["role"] == "assistant"
            and any(marker in msg["content"] for marker in delivery_markers)
            for msg in self.messages
        )

    def get_delivery_confirmation_status(self, chat_id, user_id, item_id):
        return self.delivery_status.get(self._delivery_key(chat_id, user_id, item_id))

    def find_single_pending_delivery_confirmation(self, chat_id, item_id):
        matches = [
            key
            for key, status in self.delivery_status.items()
            if key[0] == str(chat_id or "") and key[2] == str(item_id or "") and status == "pending"
        ]
        if len(matches) != 1:
            return None
        key = matches[0]
        return {"chat_id": key[0], "user_id": key[1], "item_id": key[2], "status": "pending"}

    def mark_delivery_confirmation_pending(self, chat_id, user_id, item_id):
        key = self._delivery_key(chat_id, user_id, item_id)
        if self.delivery_status.get(key) == "delivered":
            return "delivered"
        self.delivery_status[key] = "pending"
        return "pending"

    def mark_delivery_delivered(self, chat_id, user_id, item_id):
        key = self._delivery_key(chat_id, user_id, item_id)
        self.delivery_status[key] = "delivered"
        return "delivered"

    def mark_delivery_delivered_by_chat_item(self, chat_id, item_id):
        changed = 0
        for key, status in list(self.delivery_status.items()):
            key_chat_id, _key_user_id, key_item_id = key
            if key_chat_id == str(chat_id or "") and key_item_id == str(item_id or "") and status != "delivered":
                self.delivery_status[key] = "delivered"
                changed += 1
        return changed

    def get_item_info(self, item_id):
        return {"title": "测试商品", "desc": "", "soldPrice": 4, "quantity": 1, "skuList": []}

    def save_item_info(self, item_id, item_data):
        pass

    def get_context_by_chat(self, chat_id):
        return [msg for msg in self.messages if isinstance(msg, dict) and msg.get("chat_id") == chat_id]

    def increment_bargain_count_by_chat(self, chat_id):
        pass

    def get_bargain_count_by_chat(self, chat_id):
        return 0

    def get_latest_item_id_by_chat(self, chat_id):
        for msg in reversed(self.messages):
            if isinstance(msg, dict) and msg.get("chat_id") == chat_id and msg.get("item_id"):
                return msg["item_id"]
        return ""

    def mark_manual_mode(self, chat_id, entered_at, expires_at):
        self.manual_status[str(chat_id or "")] = {
            "entered_at": float(entered_at),
            "expires_at": float(expires_at),
        }

    def get_manual_mode(self, chat_id, now_ts):
        key = str(chat_id or "")
        state = self.manual_status.get(key)
        if not state:
            return None
        if state["expires_at"] <= float(now_ts):
            self.manual_status.pop(key, None)
            return None
        return state

    def clear_manual_mode(self, chat_id):
        self.manual_status.pop(str(chat_id or ""), None)

class FakeTelegramBridge:
    def __init__(self):
        self.customer_messages = []
        self.customer_media = []
        self.ai_replies = []
        self.auto_deliveries = []
        self.alerts = []
        self.account_name = "马车旁的杨桃"

    def push_customer_message(self, *args):
        self.customer_messages.append(args)

    def push_customer_media(self, *args, **kwargs):
        self.customer_media.append((args, kwargs))

    def push_ai_reply(self, *args):
        self.ai_replies.append(args)

    def push_auto_delivery(self, *args):
        self.auto_deliveries.append(args)

    def push_ambiguous_order_alert(self, *args):
        self.alerts.append(args)

    def notify_account_alert(self, *args):
        self.alerts.append(args)

    def notify_payment_extraction_failed(self, *args, **kwargs):
        self.alerts.append((args, kwargs))


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(json.loads(payload))

    def last_text(self):
        custom = self.sent[-1]["body"][0]["content"]["custom"]
        decoded = base64.b64decode(custom["data"]).decode("utf-8")
        return json.loads(decoded)["text"]["text"]


class PaidDeliveryCardTest(unittest.TestCase):
    def make_live(self):
        live = main.XianyuLive.__new__(main.XianyuLive)
        live.message_expire_time = 300000
        live.myid = "seller-id"
        live.manual_mode_conversations = set()
        live.manual_mode_timestamps = {}
        live.manual_mode_timeout = 1800
        live.toggle_keywords = "。"
        live.connection_alert_active = False
        live.recent_order_updates = {}
        live.payment_uncertain_grace_seconds = 30
        live.pending_payment_uncertain_alerts = {}
        live.teatime_license_codes_path = Path("/tmp") / f"xianyu_test_teatime_codes_{time.time_ns()}.json"
        live.teatime_license_codes_path.write_text(json.dumps([
            {
                "code": "TEATIME-0776-4A25-12C8-CE14",
                "status": "unused",
                "used_at": "",
                "chat_id": "",
                "user_id": "",
                "item_id": "",
                "customer_name": "",
                "note": "test",
            }
        ], ensure_ascii=False), encoding="utf-8")
        live.unified_state = main.UnifiedState(f"/tmp/xianyu_test_state_{time.time_ns()}.db")
        with live.unified_state.connect() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO license_codes(code,status,updated_at) VALUES(?, 'unused', ?)",
                ("TEATIME-0776-4A25-12C8-CE14", live.unified_state.now()),
            )
            conn.commit()
        fake_bridge = FakeTelegramBridge()
        setattr(live, "context_manager", FakeContextManager())
        setattr(live, "tg_bridge", fake_bridge)
        return live, fake_bridge

    def test_heartbeat_timeout_waits_for_latest_sent_heartbeat(self):
        live, _ = self.make_live()
        live.heartbeat_interval = 15
        live.heartbeat_timeout = 5
        live.last_heartbeat_time = 100
        live.last_heartbeat_response = 80

        self.assertFalse(live.heartbeat_response_timed_out(102))
        self.assertTrue(live.heartbeat_response_timed_out(106))

    def test_heartbeat_timeout_does_not_fire_before_next_heartbeat_window(self):
        live, _ = self.make_live()
        live.heartbeat_interval = 15
        live.heartbeat_timeout = 5
        live.last_heartbeat_time = 80
        live.last_heartbeat_response = 100

        self.assertFalse(live.heartbeat_response_timed_out(119))
        self.assertTrue(live.heartbeat_response_timed_out(121))

    def test_remote_rate_limit_token_unavailable_skips_cookie_alert(self):
        live, fake_bridge = self.make_live()
        live.project_notify_timestamps = {}
        live.last_token_error = "REMOTE_RATE_LIMIT"

        live.notify_connection_exception(Exception("TOKEN_UNAVAILABLE"))

        self.assertEqual(fake_bridge.alerts, [])

    def test_transient_dns_error_skips_cookie_alert(self):
        live, fake_bridge = self.make_live()
        live.project_notify_timestamps = {}

        live.notify_connection_exception(Exception("[Errno -3] Try again"))

        self.assertEqual(fake_bridge.alerts, [])
        self.assertFalse(live.connection_alert_active)

    def test_auto_reply_text_gets_robot_prefix(self):
        live, _ = self.make_live()
        websocket = FakeWebSocket()

        asyncio.run(live.send_auto_reply_msg(websocket, "chat-a", "buyer-a", "可以的"))

        self.assertEqual(websocket.last_text(), "🤖可以的")

    def test_manual_send_msg_does_not_get_robot_prefix(self):
        live, _ = self.make_live()
        websocket = FakeWebSocket()

        asyncio.run(live.send_msg(websocket, "chat-a", "buyer-a", "人工回复"))

        self.assertEqual(websocket.last_text(), "人工回复")

    def test_extract_media_from_decoded_custom_payload(self):
        live, _ = self.make_live()
        custom_payload = {
            "contentType": 2,
            "image": {
                "pics": [
                    {
                        "url": "https://img.alicdn.com/imgextra/i2/example.jpg",
                        "width": 1920,
                        "height": 1440,
                    }
                ]
            },
        }
        detail_payload = {
            "message": {
                "content": {
                    "custom": {
                        "summary": "[图片]",
                        "data": base64.b64encode(json.dumps(custom_payload).encode("utf-8")).decode("ascii"),
                    },
                    "contentType": 101,
                }
            }
        }

        media = live.extract_media_from_any_payload(detail_payload)

        self.assertEqual(media["media_type"], "图片")
        self.assertEqual(media["media_url"], "https://img.alicdn.com/imgextra/i2/example.jpg")

    def test_video_placeholder_ignores_pnm_seen_before_placeholder(self):
        live, fake_bridge = self.make_live()
        now_ms = int(time.time() * 1000)
        live.pending_customer_media_placeholders = {
            "chat-media": {
                "chat_id": "chat-media",
                "send_user_id": "buyer-media",
                "item_id": "item-media",
                "send_user_name": "买家A",
                "media_type": "视频",
                "seen_at": now_ms,
            }
        }
        live.recent_media_message_refs = {
            "chat-media": [{"message_id": "old-image.PNM", "seen_at": now_ms - 10000}]
        }
        rpc_calls = []

        async def fake_rpc(*args, **kwargs):
            rpc_calls.append((args, kwargs))
            return {"code": 200, "body": {}}

        live.ws_rpc_call = fake_rpc

        media = asyncio.run(live.resolve_customer_media_placeholder(FakeWebSocket(), "chat-media", "buyer-media", "item-media", "买家A", "视频"))

        self.assertIsNone(media)
        self.assertEqual(rpc_calls, [])
        self.assertEqual(fake_bridge.customer_media, [])
        self.assertIn("chat-media", live.pending_customer_media_placeholders)

    def test_video_placeholder_skips_image_pnm_type_mismatch(self):
        live, fake_bridge = self.make_live()
        now_ms = int(time.time() * 1000)
        live.pending_customer_media_placeholders = {
            "chat-media": {
                "chat_id": "chat-media",
                "send_user_id": "buyer-media",
                "item_id": "item-media",
                "send_user_name": "买家A",
                "media_type": "视频",
                "seen_at": now_ms,
            }
        }
        live.recent_media_message_refs = {
            "chat-media": [{"message_id": "new-image.PNM", "seen_at": now_ms + 100}]
        }
        image_payload = {"contentType": 2, "image": {"pics": [{"url": "https://img.alicdn.com/imgextra/i2/example.jpg"}]}}

        async def fake_rpc(*args, **kwargs):
            return {
                "code": 200,
                "body": {
                    "message": {
                        "content": {
                            "custom": {
                                "data": base64.b64encode(json.dumps(image_payload).encode("utf-8")).decode("ascii")
                            }
                        }
                    }
                },
            }

        live.ws_rpc_call = fake_rpc

        media = asyncio.run(live.resolve_customer_media_placeholder(FakeWebSocket(), "chat-media", "buyer-media", "item-media", "买家A", "视频"))

        self.assertIsNone(media)
        self.assertEqual(fake_bridge.customer_media, [])
        self.assertIn("chat-media", live.pending_customer_media_placeholders)

    def test_extract_chat_media_detects_image_and_video_urls(self):
        live, _ = self.make_live()
        image_message = {
            "1": {
                "10": {
                    "reminderContent": "看图",
                    "imageInfo": {"picUrl": "https://example.com/a.jpg"},
                }
            }
        }
        video_message = {
            "1": {
                "10": {
                    "reminderContent": "看视频",
                    "content": json.dumps({"video": {"videoUrl": "https://example.com/a.mp4"}}),
                }
            }
        }

        self.assertEqual(live.extract_chat_media(image_message)["media_type"], "图片")
        self.assertEqual(live.extract_chat_media(image_message)["media_url"], "https://example.com/a.jpg")
        self.assertEqual(live.extract_chat_media(video_message)["media_type"], "视频")
        self.assertEqual(live.extract_chat_media(video_message)["media_url"], "https://example.com/a.mp4")

    def test_send_queued_outbox_media_uses_real_media_sender_not_text_url(self):
        live, _ = self.make_live()
        websocket = FakeWebSocket()
        sent_media = []

        async def fake_send_photo(ws, chat_id, user_id, local_path, meta=None):
            sent_media.append({
                "chat_id": chat_id,
                "user_id": user_id,
                "local_path": local_path,
                "meta": meta or {},
            })

        live.send_xianyu_photo_msg = fake_send_photo
        row = {
            "id": 1,
            "chat_id": "chat-media",
            "user_id": "buyer-media",
            "item_id": "item-media",
            "text": "【图片】\n这张图\nhttps://media.example.test/a.jpg",
            "media_type": "图片",
            "media_local_path": "/tmp/a.jpg",
            "media_public_url": "https://media.example.test/a.jpg",
            "media_meta_json": json.dumps({"width": 100, "height": 80}),
        }

        sent_text = asyncio.run(live.send_queued_outbox_row(websocket, row))

        self.assertEqual(sent_media[0]["local_path"], "/tmp/a.jpg")
        self.assertEqual(sent_media[0]["meta"]["width"], 100)
        self.assertEqual(websocket.last_text(), "这张图")
        self.assertNotIn("https://media.example.test/a.jpg", websocket.last_text())
        self.assertEqual(sent_text, "【图片】\n这张图")

    def test_send_queued_outbox_media_missing_file_fails_before_customer_text(self):
        live, _ = self.make_live()
        websocket = FakeWebSocket()
        row = {
            "id": 2,
            "chat_id": "chat-media",
            "user_id": "buyer-media",
            "item_id": "item-media",
            "text": "【视频】\n（媒体已保存到本机）",
            "media_type": "视频",
            "media_local_path": "/tmp/not-exist-xianyu-media.mp4",
            "media_public_url": "",
            "media_meta_json": json.dumps({"width": 100, "height": 80, "duration": 3}),
        }

        with self.assertRaises(RuntimeError):
            asyncio.run(live.send_queued_outbox_row(websocket, row))
        self.assertEqual(websocket.sent, [])

    def test_send_xianyu_photo_msg_builds_content_type_2_payload(self):
        live, _ = self.make_live()
        websocket = FakeWebSocket()
        sent_rpc = []

        async def fake_upload(ws, chat_id, local_path, media_type, meta=None):
            return {
                "authMediaId": "auth-photo-1",
                "fileInfo": {
                    "name": "a.jpg",
                    "size": 123,
                    "type": "jpg",
                    "typeOrigin": "image/jpeg",
                    "width": 640,
                    "height": 480,
                },
            }

        async def fake_rpc(ws, lwp, body=None, headers=None, timeout=None):
            sent_rpc.append({"lwp": lwp, "body": body})
            return {"code": 200, "body": {}}

        live.upload_xianyu_media_file = fake_upload
        live.ws_rpc_call = fake_rpc

        asyncio.run(live.send_xianyu_photo_msg(websocket, "chat-media", "buyer-media", "/tmp/a.jpg"))

        self.assertEqual(sent_rpc[0]["lwp"], "/r/MessageSend/sendByReceiverScope")
        content = sent_rpc[0]["body"][0]["content"]
        self.assertEqual(content["contentType"], 2)
        self.assertEqual(content["photo"]["mediaId"], "auth-photo-1")
        self.assertEqual(content["photo"]["filename"], "a.jpg")


    def test_bracket_media_placeholder_is_forwarded_to_telegram_media(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        inner_message = {
            "1": {
                "2": "chat-media@goofish",
                "5": int(time.time() * 1000),
                "10": {
                    "reminderTitle": "买家A",
                    "senderUserId": "buyer-media",
                    "reminderContent": "[图片]",
                    "reminderUrl": "https://www.goofish.com/item?itemId=item-media",
                },
            }
        }
        payload = {
            "headers": {},
            "body": {
                "syncPushPackage": {
                    "data": [
                        {
                            "data": base64.b64encode(
                                json.dumps(inner_message, ensure_ascii=False).encode("utf-8")
                            ).decode("utf-8")
                        }
                    ]
                }
            },
        }

        asyncio.run(live.handle_message(payload, websocket))

        self.assertEqual(len(fake_bridge.customer_media), 1)
        args, kwargs = fake_bridge.customer_media[0]
        self.assertEqual(args[:5], ("chat-media", "buyer-media", "item-media", "买家A", "图片"))
        self.assertEqual(kwargs.get("media_url", ""), "")
        self.assertEqual(fake_bridge.customer_messages, [])
        self.assertTrue(
            any(
                isinstance(msg, dict)
                and msg.get("role") == "user"
                and msg.get("content") == "[客户发来图片]"
                for msg in live.context_manager.messages
            )
        )

    def test_multi_sync_package_processes_confirm_after_typing_status(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-confirm", "buyer-confirm", "item-confirm")

        typing_message = {
            "1": [
                {
                    "1": "chat-confirm@goofish",
                }
            ]
        }
        confirm_message = {
            "1": {
                "2": "chat-confirm@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家确认",
                    "senderUserId": "buyer-confirm",
                    "reminderContent": "确认发货",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-confirm&foo=bar",
                },
            }
        }

        def encode_sync(payload):
            return {
                "data": base64.b64encode(
                    json.dumps(payload, ensure_ascii=False).encode("utf-8")
                ).decode("utf-8")
            }

        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [encode_sync(typing_message), encode_sync(confirm_message)]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        self.assertIn("脚本授权码", websocket.last_text())
        self.assertEqual(live.context_manager.get_delivery_confirmation_status("chat-confirm", "buyer-confirm", "item-confirm"), "delivered")
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)

    def test_bracket_emoji_message_is_customer_message_not_system_message(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()

        class FakeBot:
            last_intent = None
            def generate_reply(self, *args, **kwargs):
                return "-"

        original_bot = getattr(main, "bot", None)
        main.bot = FakeBot()
        try:
            inner_message = {
                "1": {
                    "2": "chat-emoji@goofish",
                    "5": str(int(time.time() * 1000)),
                    "10": {
                        "reminderTitle": "渔民老六的快乐生活",
                        "senderUserId": "buyer-emoji",
                        "reminderContent": "[暗中观察]",
                        "reminderUrl": "https://www.goofish.com/im?itemId=item-emoji&foo=bar",
                    },
                }
            }
            main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
            outer_message = {
                "headers": {"mid": "incoming-mid", "sid": "sid-test"},
                "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
            }

            asyncio.run(live.handle_message(outer_message, websocket))
        finally:
            main.bot = original_bot

        self.assertFalse(live.is_bracket_system_message("[暗中观察]"))
        self.assertTrue(live.is_bracket_emoji_message("[暗中观察]"))
        self.assertEqual(fake_bridge.customer_messages[-1], ("chat-emoji", "buyer-emoji", "item-emoji", "渔民老六的快乐生活", "[暗中观察]"))
        self.assertTrue(
            any(
                isinstance(msg, dict)
                and msg.get("role") == "user"
                and msg.get("content") == "[暗中观察]"
                for msg in live.context_manager.messages
            )
        )
        self.assertEqual(len(fake_bridge.ai_replies), 1)
        self.assertIn("在的", fake_bridge.ai_replies[0][-1])
        self.assertIn("看中哪款", fake_bridge.ai_replies[0][-1])
        self.assertEqual(websocket.last_text(), fake_bridge.ai_replies[0][-1])

    def test_arbitrary_bracket_expression_is_low_signal_customer_message(self):
        live, _ = self.make_live()
        self.assertFalse(live.is_bracket_system_message("[任意新表情名]"))
        self.assertTrue(live.is_bracket_emoji_message("[任意新表情名]"))
        self.assertTrue(live.is_low_signal_but_should_reply("[任意新表情名]"))

    def test_media_and_system_bracket_messages_do_not_trigger_expression_fallback(self):
        live, _ = self.make_live()
        for message in ["[图片]", "[视频]"]:
            self.assertFalse(live.is_bracket_system_message(message))
            self.assertFalse(live.is_bracket_emoji_message(message))
            self.assertFalse(live.is_low_signal_but_should_reply(message))
        for message in ["[已付款]", "[退款成功]", "[等待卖家发货]", "[确认收货]"]:
            self.assertTrue(live.is_bracket_system_message(message))
            self.assertFalse(live.is_bracket_emoji_message(message))
            self.assertFalse(live.is_low_signal_but_should_reply(message))

    def test_short_low_signal_plain_messages_still_trigger_fallback(self):
        live, _ = self.make_live()
        for message in ["好", "？", "👌"]:
            self.assertTrue(live.is_low_signal_but_should_reply(message))


    def test_recovered_notice_only_after_real_alert(self):
        live, fake_bridge = self.make_live()
        live.project_notify_timestamps = {}

        live.notify_connection_exception(Exception("real auth failure"))

        self.assertEqual(len(fake_bridge.alerts), 1)
        self.assertTrue(live.connection_alert_active)

    def test_opening_greeting_detected_before_ai_router(self):
        live, _ = self.make_live()

        self.assertTrue(live.is_opening_greeting("你好"))
        self.assertTrue(live.is_opening_greeting("老板在吗？"))
        self.assertFalse(live.is_opening_greeting("可以用吗"))
        self.assertEqual(live.build_opening_greeting_reply(), "你好，在的，看中哪款直接问我就行")

    def test_delivery_confirmation_prompt_matches_configured_text(self):
        live, _ = self.make_live()

        self.assertEqual(
            live.build_delivery_confirmation_prompt(),
            '这是给瓶子说和叔叔不约用的浏览器脚本\n\n筛选通过大量匹配实现，并非官方指定筛选\n\n虚拟商品一经发出（脚本功能无异常）不接受退款，请先回复"确认发货"，我再发授权码和安装入口\n\n见谅',
        )

    def test_reserve_teatime_license_code_marks_inventory_reserved(self):
        live, _ = self.make_live()

        code = live.reserve_teatime_license_code("chat-code", "buyer-code", "item-code", "买家Code")
        with live.unified_state.connect() as conn:
            row = conn.execute(
                "SELECT status, chat_id, user_id, item_id, customer_name, reserved_at FROM license_codes WHERE code=?",
                (code,),
            ).fetchone()

        self.assertEqual(code, "TEATIME-0776-4A25-12C8-CE14")
        self.assertEqual(row["status"], "reserved")
        self.assertEqual(row["chat_id"], "chat-code")
        self.assertEqual(row["user_id"], "buyer-code")
        self.assertEqual(row["item_id"], "item-code")
        self.assertEqual(row["customer_name"], "买家Code")
        self.assertTrue(row["reserved_at"])

    def test_send_paid_delivery_marks_inventory_used_after_send_success(self):
        live, _ = self.make_live()
        websocket = FakeWebSocket()

        asyncio.run(live.send_paid_delivery(websocket, "chat-code", "buyer-code", "item-code", "买家Code"))
        with live.unified_state.connect() as conn:
            row = conn.execute(
                "SELECT status, used_at FROM license_codes WHERE code=?",
                ("TEATIME-0776-4A25-12C8-CE14",),
            ).fetchone()

        self.assertEqual(row["status"], "used")
        self.assertTrue(row["used_at"])

    def test_send_paid_delivery_releases_inventory_after_send_failure(self):
        live, _ = self.make_live()

        class FailingWebSocket:
            async def send(self, payload):
                raise RuntimeError("send failed")

        with self.assertRaises(RuntimeError):
            asyncio.run(live.send_paid_delivery(FailingWebSocket(), "chat-code", "buyer-code", "item-code", "买家Code"))
        inventory = json.loads(live.teatime_license_codes_path.read_text(encoding="utf-8"))

        self.assertEqual(inventory[0]["status"], "unused")
        self.assertEqual(inventory[0]["chat_id"], "")
        self.assertEqual(inventory[0]["user_id"], "")
        self.assertEqual(inventory[0]["item_id"], "")

    def test_paid_system_card_with_waiting_seller_delivery_red_reminder_sends_delivery(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        inner_message = {
            "1": {
                "2": "chat-1@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家A",
                    "senderUserId": "buyer-1",
                    "reminderContent": "[我已付款,等待你发货]",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-1&foo=bar",
                },
            },
            "3": {
                "needPush": "false",
                "redReminder": "等待卖家发货",
            },
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("虚拟商品", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-1", "buyer-1", "item-1"),
            "pending",
        )

    def test_paid_red_reminder_without_buyer_fields_uses_chat_and_recent_item(self):
        live, fake_bridge = self.make_live()
        live.context_manager.add_message_by_chat("chat-paid", "buyer-paid", "item-paid", "user", "这个怎么发货")
        websocket = FakeWebSocket()
        inner_message = {
            "1": "chat-paid@goofish",
            "3": {
                "needPush": "false",
                "redReminder": "等待卖家发货",
            },
            "4": int(time.time() * 1000),
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("虚拟商品", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-paid", "chat-paid", "item-paid"),
            "pending",
        )

    def test_generic_pending_delivery_card_without_paid_signal_is_not_payment(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        inner_message = {
            "1": {
                "2": "chat-3@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家B",
                    "senderUserId": "buyer-3",
                    "reminderContent": "[订单状态：待发货]",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-3&foo=bar",
                },
            },
            "3": {
                "needPush": "false",
                "redReminder": "等待卖家发货",
            },
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 0)
        self.assertEqual(len(fake_bridge.customer_messages), 0)
        self.assertEqual(len(fake_bridge.auto_deliveries), 0)
        self.assertIsNone(live.context_manager.get_delivery_confirmation_status("chat-3", "buyer-3", "item-3"))

    def test_order_update_paid_waiting_delivery_card_sends_delivery(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        inner_message = {
            "1": "order-card-message-id.PNM",
            "2": "chat-2@goofish",
            "3": 1,
            "4": {
                "redReminder": "等待买家付款",
                "reminderContent": "[已付款，待发货]",
                "reminderNotice": "买家已拍下，待付款",
                "reminderTitle": "买家已拍下，待付款",
                "reminderUrl": "fleamarket://message_chat?itemId=item-2&peerUserId=buyer-2&sid=chat-2&messageId=msg-2",
                "senderUserId": "buyer-2",
                "_CONTENT_MAP_UPDATE_PRE_dxCard.item.main.exContent.button": '{"text":"已付款"}',
            },
            "5": int(time.time() * 1000),
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.customer_messages), 1)
        self.assertEqual(fake_bridge.customer_messages[0][-1], "[已付款，待发货]")
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("虚拟商品", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-2", "buyer-2", "item-2"),
            "pending",
        )

    def test_order_update_paid_signal_in_detail_notice_sends_confirmation_prompt(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        inner_message = {
            "1": "order-card-message-id.PNM",
            "2": "chat-2797@goofish",
            "3": 1,
            "4": {
                "detailNotice": "[我已付款，等待你发货]",
                "extJson": '{"updateKey":"chat-2797:order-1:63:TRADE_PAID_DONE_SELLER:26"}',
                "redReminder": "等待买家收货",
                "reminderContent": "[你已发货]",
                "reminderNotice": "请包装好商品，并按我在闲鱼上提供的地址发货",
                "reminderTitle": "等待你发货",
                "reminderUrl": "fleamarket://message_chat?itemId=item-2797&peerUserId=buyer-2797&sid=chat-2797&messageId=msg-2797",
                "senderUserId": "buyer-2797",
                "bizTag": '{"taskName":"付款完成待发货_卖家-正向升级"}',
            },
            "5": int(time.time() * 1000),
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.customer_messages), 1)
        self.assertEqual(fake_bridge.customer_messages[0][-1], "[我已付款，等待你发货]")
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("确认发货", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-2797", "buyer-2797", "item-2797"),
            "pending",
        )

    def test_order_update_waiting_you_to_deliver_without_paid_signal_does_not_prompt(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        inner_message = {
            "1": "order-card-message-id.PNM",
            "2": "chat-wait-you@goofish",
            "3": 1,
            "4": {
                "orderId": "order-wait-you",
                "redReminder": "订单更新缺少付款状态",
                "reminderContent": "[你已发货]",
                "reminderNotice": "请尽快处理，等待你发货",
                "reminderTitle": "等待你发货",
                "reminderUrl": "fleamarket://message_chat?itemId=item-wait-you&peerUserId=buyer-wait-you&sid=chat-wait-you&messageId=msg-wait-you",
                "senderUserId": "buyer-wait-you",
            },
            "5": int(time.time() * 1000),
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(send_payloads, [])
        self.assertEqual(fake_bridge.alerts, [])
        self.assertEqual(fake_bridge.customer_messages, [])
        self.assertEqual(fake_bridge.auto_deliveries, [])
        self.assertIsNone(live.context_manager.get_delivery_confirmation_status("chat-wait-you", "buyer-wait-you", "item-wait-you"))

    def test_order_packet_without_paid_status_records_context_without_manual_alert(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        inner_message = {
            "1": "chat-ambiguous@goofish",
            "2": 1,
            "3": {
                "extUserId": "buyer-ambiguous",
                "itemId": "item-ambiguous",
                "orderId": "order-ambiguous",
                "itemTitle": "瓶子说",
            },
            "4": int(time.time() * 1000),
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(send_payloads, [])
        self.assertEqual(fake_bridge.auto_deliveries, [])
        self.assertEqual(fake_bridge.alerts, [])
        recent = live.get_recent_order_update("chat-ambiguous")
        self.assertIsNotNone(recent)
        self.assertEqual(recent["item_id"], "item-ambiguous")

    def test_pending_payment_order_packet_records_context_without_manual_alert(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        pending_message = {
            "1": "chat-pending-order@goofish",
            "2": 1,
            "3": {
                "extUserId": "buyer-pending-order",
                "itemId": "item-pending-order",
                "orderId": "order-pending-order",
                "redReminder": "等待买家付款",
                "reminderContent": "[我已拍下，待付款]",
                "itemTitle": "瓶子说",
            },
            "4": int(time.time() * 1000),
        }
        paid_message = {
            "1": "chat-pending-order@goofish",
            "3": {
                "redReminder": "等待卖家发货",
                "redReminderStyle": "red",
            },
            "4": int(time.time() * 1000),
        }
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        main.decrypt = lambda value: json.dumps(pending_message, ensure_ascii=False)
        asyncio.run(live.handle_message(outer_message, websocket))

        self.assertEqual(fake_bridge.alerts, [])
        self.assertEqual(fake_bridge.auto_deliveries, [])
        self.assertEqual(live.pending_payment_uncertain_alerts, {})
        recent = live.get_recent_order_update("chat-pending-order")
        self.assertIsNotNone(recent)
        self.assertEqual(recent and recent["send_user_id"], "buyer-pending-order")
        self.assertEqual(recent and recent["item_id"], "item-pending-order")

        main.decrypt = lambda value: json.dumps(paid_message, ensure_ascii=False)
        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(fake_bridge.alerts, [])
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("确认发货", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-pending-order", "buyer-pending-order", "item-pending-order"),
            "pending",
        )

    def test_order_packet_after_delivery_does_not_alert_manual_review(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.add_message_by_chat(
            "chat-delivered",
            "seller-id",
            "item-delivered",
            "assistant",
            "[我已发货，请查看发货凭证]",
        )
        inner_message = {
            "1": "chat-delivered@goofish",
            "2": 1,
            "3": {
                "extUserId": "buyer-delivered",
                "itemId": "item-delivered",
                "orderId": "order-delivered",
                "itemTitle": "瓶子说",
            },
            "4": int(time.time() * 1000),
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(send_payloads, [])
        self.assertEqual(fake_bridge.auto_deliveries, [])
        self.assertEqual(fake_bridge.alerts, [])

    def test_paid_red_reminder_uses_recent_ambiguous_order_when_item_missing(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        ambiguous_message = {
            "1": "chat-recent@goofish",
            "2": 1,
            "3": {
                "extUserId": "buyer-recent",
                "itemId": "item-recent",
                "orderId": "order-recent",
                "itemTitle": "瓶子说",
            },
            "4": int(time.time() * 1000),
        }
        paid_message = {
            "1": "chat-recent@goofish",
            "3": {
                "redReminder": "等待卖家发货",
                "redReminderStyle": "red",
            },
            "4": int(time.time() * 1000),
        }
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        main.decrypt = lambda value: json.dumps(ambiguous_message, ensure_ascii=False)
        asyncio.run(live.handle_message(outer_message, websocket))
        self.assertEqual(fake_bridge.alerts, [])
        recent = live.get_recent_order_update("chat-recent")
        self.assertIsNotNone(recent)
        self.assertEqual(recent["item_id"], "item-recent")

        main.decrypt = lambda value: json.dumps(paid_message, ensure_ascii=False)
        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("确认发货", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-recent", "buyer-recent", "item-recent"),
            "pending",
        )

    def test_paid_red_reminder_uses_pending_payment_context_without_field_shortage_alert(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        pending_card = {
            "1": {
                "2": "chat-pending-context@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家Context",
                    "senderUserId": "buyer-context",
                    "reminderContent": "[我已拍下，待付款]",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-context&foo=bar",
                },
            },
            "3": {"needPush": "false", "redReminder": "等待买家付款"},
        }
        field_short_paid = {
            "1": "chat-pending-context@goofish",
            "3": {
                "redReminder": "等待卖家发货",
                "redReminderStyle": "red",
            },
            "4": int(time.time() * 1000),
        }
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        main.decrypt = lambda value: json.dumps(pending_card, ensure_ascii=False)
        asyncio.run(live.handle_message(outer_message, websocket))
        main.decrypt = lambda value: json.dumps(field_short_paid, ensure_ascii=False)
        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(fake_bridge.alerts, [])
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("确认发货", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-pending-context", "buyer-context", "item-context"),
            "pending",
        )

    def test_paid_red_reminder_field_shortage_alert_is_deferred_until_grace_expires(self):
        live, fake_bridge = self.make_live()
        live.payment_uncertain_grace_seconds = 30
        live.defer_payment_uncertain_alert(
            chat_id="chat-short",
            user_id="chat-short",
            item_id="",
            status="等待卖家发货",
            detail="字段不完整：meta_keys=['redReminder']",
        )

        asyncio.run(live.flush_payment_uncertain_alerts())
        self.assertEqual(fake_bridge.alerts, [])
        self.assertEqual(len(live.pending_payment_uncertain_alerts), 1)

        for pending in live.pending_payment_uncertain_alerts.values():
            pending["created_at"] -= 31
        asyncio.run(live.flush_payment_uncertain_alerts())
        self.assertEqual(len(fake_bridge.alerts), 1)
        self.assertEqual(live.pending_payment_uncertain_alerts, {})

    def test_paid_card_during_manual_mode_sends_confirmation_prompt(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.enter_manual_mode("chat-8")
        inner_message = {
            "1": {
                "2": "chat-8@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家H",
                    "senderUserId": "buyer-8",
                    "reminderContent": "[已付款，待发货]",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-8&foo=bar",
                },
            },
            "3": {"needPush": "false", "redReminder": "等待卖家发货"},
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.customer_messages), 1)
        self.assertEqual(fake_bridge.customer_messages[0][-1], "[已付款，待发货]")
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("确认发货", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-8", "buyer-8", "item-8"),
            "pending",
        )

    def test_paid_card_existing_pending_without_prompt_sends_confirmation_prompt(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-8b", "buyer-8b", "item-8b")
        inner_message = {
            "1": {
                "2": "chat-8b@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家H",
                    "senderUserId": "buyer-8b",
                    "reminderContent": "[已付款，待发货]",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-8b&foo=bar",
                },
            },
            "3": {"needPush": "false", "redReminder": "等待卖家发货"},
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(fake_bridge.customer_messages, [])
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("确认发货", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-8b", "buyer-8b", "item-8b"),
            "pending",
        )

    def test_pending_ok_reply_is_reminded_to_confirm_delivery(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-ok", "buyer-ok", "item-ok")
        live.context_manager.add_message_by_chat("chat-ok", "seller-id", "item-ok", "assistant", live.build_delivery_confirmation_prompt())
        inner_message = {
            "1": {
                "2": "chat-ok@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家OK",
                    "senderUserId": "buyer-ok",
                    "reminderContent": "ok",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-ok&foo=bar",
                },
            }
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.ai_replies), 1)
        self.assertEqual(fake_bridge.ai_replies[0][-1], live.format_auto_reply_text(live.build_delivery_pending_reminder()))
        self.assertEqual(len(fake_bridge.auto_deliveries), 0)
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-ok", "buyer-ok", "item-ok"),
            "pending",
        )

    def test_confirmation_uses_single_pending_alias_when_user_id_was_missing(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-alias", "chat-alias", "item-alias")
        inner_message = {
            "1": {
                "2": "chat-alias@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家Alias",
                    "senderUserId": "buyer-real",
                    "reminderContent": "确认发货",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-alias&foo=bar",
                },
            }
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("脚本授权码", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(live.context_manager.get_delivery_confirmation_status("chat-alias", "buyer-real", "item-alias"), "delivered")
        self.assertEqual(live.context_manager.get_delivery_confirmation_status("chat-alias", "chat-alias", "item-alias"), "delivered")

    def test_buyer_confirmation_keyword_after_pending_sends_delivery(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-4", "buyer-4", "item-4")
        inner_message = {
            "1": {
                "2": "chat-4@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家D",
                    "senderUserId": "buyer-4",
                    "reminderContent": "确认发货",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-4&foo=bar",
                },
            }
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.customer_messages), 1)
        self.assertEqual(fake_bridge.customer_messages[0][-1], "确认发货")
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("脚本授权码", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-4", "buyer-4", "item-4"),
            "delivered",
        )

    def test_plaintext_sync_confirmation_after_pending_sends_delivery(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-2872", "buyer-2872", "item-2872")
        inner_message = {
            "1": {
                "2": "chat-2872@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家2872",
                    "senderUserId": "buyer-2872",
                    "reminderContent": "确认发货",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-2872&foo=bar",
                },
            }
        }
        encoded = base64.b64encode(json.dumps(inner_message, ensure_ascii=False).encode("utf-8")).decode("ascii")
        main.decrypt = lambda value: (_ for _ in ()).throw(AssertionError("plaintext sync must not call decrypt"))
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": encoded}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.customer_messages), 1)
        self.assertEqual(fake_bridge.customer_messages[0][-1], "确认发货")
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("脚本授权码", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-2872", "buyer-2872", "item-2872"),
            "delivered",
        )

    def test_confirmation_delivery_bypasses_manual_mode_pause(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.enter_manual_mode("chat-6")
        live.context_manager.mark_delivery_confirmation_pending("chat-6", "buyer-6", "item-6")
        inner_message = {
            "1": {
                "2": "chat-6@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家F",
                    "senderUserId": "buyer-6",
                    "reminderContent": "确认发货",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-6&foo=bar",
                },
            }
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("脚本授权码", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-6", "buyer-6", "item-6"),
            "delivered",
        )

    def test_seller_manual_reply_enters_manual_mode(self):
        live, _ = self.make_live()
        websocket = FakeWebSocket()
        inner_message = {
            "1": {
                "2": "chat-7@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "卖家",
                    "senderUserId": "seller-id",
                    "reminderContent": "我来处理",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-7&foo=bar",
                },
            }
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        self.assertTrue(live.is_manual_mode("chat-7"))

    def test_manual_mode_timeout_is_half_hour(self):
        live, _ = self.make_live()

        self.assertEqual(live.manual_mode_timeout, 1800)

    def test_manual_mode_persists_across_runtime_restart(self):
        live, _ = self.make_live()

        live.enter_manual_mode("chat-persist")
        live.manual_mode_conversations.clear()
        live.manual_mode_timestamps.clear()

        self.assertTrue(live.is_manual_mode("chat-persist"))

    def test_platform_delivery_receipt_echo_does_not_enter_manual_mode(self):
        live, _ = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-receipt", "buyer-receipt", "item-receipt")
        inner_message = {
            "1": {
                "2": "chat-receipt@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "卖家",
                    "senderUserId": "seller-id",
                    "reminderContent": "[我已发货，请查看发货凭证]",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-receipt&foo=bar",
                },
            }
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        self.assertFalse(live.is_manual_mode("chat-receipt"))
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-receipt", "buyer-receipt", "item-receipt"),
            "delivered",
        )

    def test_seller_auto_reply_echo_does_not_enter_manual_mode(self):
        live, _ = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.add_message_by_chat("chat-9", "seller-id", "item-9", "assistant", "自动回复内容")
        inner_message = {
            "1": {
                "2": "chat-9@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "卖家",
                    "senderUserId": "seller-id",
                    "reminderContent": "自动回复内容",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-9&foo=bar",
                },
            }
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        self.assertFalse(live.is_manual_mode("chat-9"))

    def test_pending_delivery_usage_question_continues_to_ai_reply(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-10", "buyer-10", "item-10")

        class FakeBot:
            last_intent = "tech"
            def generate_reply(self, *args, **kwargs):
                return "速度可以把间隔调到0.1试试"

        original_bot = getattr(main, "bot", None)
        main.bot = FakeBot()
        try:
            inner_message = {
                "1": {
                    "2": "chat-10@goofish",
                    "5": str(int(time.time() * 1000)),
                    "10": {
                        "reminderTitle": "买家J",
                        "senderUserId": "buyer-10",
                        "reminderContent": "建议调到多少嘞",
                        "reminderUrl": "https://www.goofish.com/im?itemId=item-10&foo=bar",
                    },
                }
            }
            main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
            outer_message = {
                "headers": {"mid": "incoming-mid", "sid": "sid-test"},
                "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
            }

            asyncio.run(live.handle_message(outer_message, websocket))
        finally:
            main.bot = original_bot

        self.assertEqual(fake_bridge.ai_replies[-1][-1], live.format_auto_reply_text("速度可以把间隔调到0.1试试"))
        self.assertFalse(any("确认发货" in reply[-1] for reply in fake_bridge.ai_replies))

    def test_pending_delivery_with_existing_delivery_marks_delivered_and_continues_ai_reply(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-11", "buyer-11", "item-11")
        live.context_manager.add_message_by_chat("chat-11", "seller-id", "item-11", "assistant", "我用夸克网盘给你分享了安装包 pan.quark.cn/test")

        class FakeBot:
            last_intent = "tech"
            def generate_reply(self, *args, **kwargs):
                return "打开Via浏览器重新安装一下插件"

        original_bot = getattr(main, "bot", None)
        main.bot = FakeBot()
        try:
            inner_message = {
                "1": {
                    "2": "chat-11@goofish",
                    "5": str(int(time.time() * 1000)),
                    "10": {
                        "reminderTitle": "买家K",
                        "senderUserId": "buyer-11",
                        "reminderContent": "脚本找不到诶",
                        "reminderUrl": "https://www.goofish.com/im?itemId=item-11&foo=bar",
                    },
                }
            }
            main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
            outer_message = {
                "headers": {"mid": "incoming-mid", "sid": "sid-test"},
                "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
            }

            asyncio.run(live.handle_message(outer_message, websocket))
        finally:
            main.bot = original_bot

        self.assertEqual(live.context_manager.get_delivery_confirmation_status("chat-11", "buyer-11", "item-11"), "delivered")
        self.assertEqual(fake_bridge.ai_replies[-1][-1], live.format_auto_reply_text("打开Via浏览器重新安装一下插件"))
        self.assertFalse(any("确认发货" in reply[-1] for reply in fake_bridge.ai_replies))

    def test_pending_delivery_with_generic_install_link_text_does_not_mark_delivered(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-12", "buyer-12", "item-12")
        live.context_manager.add_message_by_chat("chat-12", "seller-id", "item-12", "assistant", "能用，去 App Store 下载 Via 浏览器，再打开安装链接装插件就行")
        inner_message = {
            "1": {
                "2": "chat-12@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家L",
                    "senderUserId": "buyer-12",
                    "reminderContent": "确认发货",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-12&foo=bar",
                },
            }
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        self.assertEqual(live.context_manager.get_delivery_confirmation_status("chat-12", "buyer-12", "item-12"), "delivered")
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("脚本授权码", fake_bridge.auto_deliveries[0][-1])

    def test_pending_delivery_ask_for_package_reminds_buyer(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-5", "buyer-5", "item-5")

        class FakeBot:
            last_intent = "price"
            def generate_reply(self, *args, **kwargs):
                return "要完整回复确认发货四个字，我这边再发安装包和教程"

        original_bot = getattr(main, "bot", None)
        main.bot = FakeBot()
        try:
            inner_message = {
                "1": {
                    "2": "chat-5@goofish",
                    "5": str(int(time.time() * 1000)),
                    "10": {
                        "reminderTitle": "买家E",
                        "senderUserId": "buyer-5",
                        "reminderContent": "安装包发我一下",
                        "reminderUrl": "https://www.goofish.com/im?itemId=item-5&foo=bar",
                    },
                }
            }
            main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
            outer_message = {
                "headers": {"mid": "incoming-mid", "sid": "sid-test"},
                "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
            }

            asyncio.run(live.handle_message(outer_message, websocket))
        finally:
            main.bot = original_bot

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.ai_replies), 1)
        self.assertIn("确认发货", fake_bridge.ai_replies[0][-1])
        self.assertEqual(len(fake_bridge.auto_deliveries), 0)
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-5", "buyer-5", "item-5"),
            "pending",
        )

    def test_timely_delivery_reminder_card_triggers_confirmation_prompt(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        inner_message = {
            "1": {
                "2": "chat-remind@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "交易消息",
                    "senderUserId": "buyer-remind",
                    "reminderContent": "[记得及时发货]",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-remind&foo=bar",
                },
            },
            "3": {"needPush": "false", "redReminder": "等待卖家发货"},
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.customer_messages), 1)
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("虚拟商品", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-remind", "buyer-remind", "item-remind"),
            "pending",
        )

    def test_confirmation_after_manual_statement_reconstructs_pending_and_delivers(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        confirmation_text = live.build_delivery_confirmation_prompt()
        live.context_manager.mark_delivery_confirmation_pending("chat-late", "buyer-late", "item-late")
        live.context_manager.add_message_by_chat("chat-late", live.myid, "item-late", "assistant", confirmation_text)
        live.enter_manual_mode("chat-late")
        inner_message = {
            "1": {
                "2": "chat-late@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家Late",
                    "senderUserId": "buyer-late",
                    "reminderContent": "确认发货",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-late&foo=bar",
                },
            }
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("脚本授权码", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-late", "buyer-late", "item-late"),
            "delivered",
        )

    def test_confirmation_without_pending_does_not_deliver(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        inner_message = {
            "1": {
                "2": "chat-suspect@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家Suspect",
                    "senderUserId": "buyer-suspect",
                    "reminderContent": "确认发货",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-suspect&foo=bar",
                },
            }
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 0)
        self.assertEqual(len(fake_bridge.auto_deliveries), 0)
        self.assertEqual(live.context_manager.get_delivery_confirmation_status("chat-suspect", "buyer-suspect", "item-suspect"), None)

    def test_paid_card_replay_after_existing_delivery_does_not_reset_pending(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.add_message_by_chat("chat-replay", live.myid, "item-replay", "assistant", live.build_paid_delivery_text())
        inner_message = {
            "1": {
                "2": "chat-replay@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "等待你发货",
                    "senderUserId": "buyer-replay",
                    "reminderContent": "[我已付款，等待你发货]",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-replay&foo=bar",
                },
            },
            "3": {"needPush": "false", "redReminder": "等待卖家发货"},
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 0)
        self.assertEqual(len(fake_bridge.auto_deliveries), 0)
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-replay", "buyer-replay", "item-replay"),
            "delivered",
        )

    def test_pending_followup_after_reminder_delivers(self):
        live, fake_bridge = self.make_live()
        websocket = FakeWebSocket()
        live.context_manager.mark_delivery_confirmation_pending("chat-follow", "buyer-follow", "item-follow")
        reminder_text = live.build_delivery_pending_reminder()
        live.context_manager.add_message_by_chat("chat-follow", live.myid, "item-follow", "assistant", reminder_text)
        inner_message = {
            "1": {
                "2": "chat-follow@goofish",
                "5": str(int(time.time() * 1000)),
                "10": {
                    "reminderTitle": "买家Follow",
                    "senderUserId": "buyer-follow",
                    "reminderContent": "好了吗",
                    "reminderUrl": "https://www.goofish.com/im?itemId=item-follow&foo=bar",
                },
            }
        }
        main.decrypt = lambda value: json.dumps(inner_message, ensure_ascii=False)
        outer_message = {
            "headers": {"mid": "incoming-mid", "sid": "sid-test"},
            "body": {"syncPushPackage": {"data": [{"data": "%%%encrypted%%%"}]}},
        }

        asyncio.run(live.handle_message(outer_message, websocket))

        send_payloads = [payload for payload in websocket.sent if payload.get("lwp") == "/r/MessageSend/sendByReceiverScope"]
        self.assertEqual(len(send_payloads), 1)
        self.assertEqual(len(fake_bridge.auto_deliveries), 1)
        self.assertIn("脚本授权码", fake_bridge.auto_deliveries[0][-1])
        self.assertEqual(
            live.context_manager.get_delivery_confirmation_status("chat-follow", "buyer-follow", "item-follow"),
            "delivered",
        )

    def test_paid_delivery_card_matches_comma_variants_and_spacing(self):
        live, _ = self.make_live()

        self.assertTrue(live.is_paid_delivery_card("[我已付款,等待你发货]"))
        self.assertTrue(live.is_paid_delivery_card("[我已付款，等待你发货]"))
        self.assertTrue(live.is_paid_delivery_card(" [ 我已付款， 等待你发货 ] "))
        self.assertTrue(live.is_paid_delivery_card("[已付款，待发货]"))
        self.assertFalse(live.is_paid_delivery_card("[订单状态：待发货]"))
        self.assertTrue(live.is_paid_delivery_card("[记得及时发货]"))
        self.assertTrue(live.is_paid_delivery_card("[请记得及时发货]"))
        self.assertFalse(live.is_paid_delivery_card("[等待买家付款]"))
        self.assertFalse(live.is_paid_delivery_card("[我已拍下，待付款]"))
        self.assertTrue(live.is_delivery_confirmation_keyword("确认发货"))
        self.assertTrue(live.is_delivery_confirmation_keyword(" 确认发货。"))
        self.assertFalse(live.is_delivery_confirmation_keyword("我确认发货"))
        self.assertTrue(live.is_delivery_confirmation_keyword("确认收货"))
        self.assertFalse(live.is_delivery_confirmation_keyword("确认"))


if __name__ == "__main__":
    unittest.main()
