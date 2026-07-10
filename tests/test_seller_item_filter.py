import json
import time
import unittest
import warnings
from unittest.mock import patch

from loguru import logger

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
import main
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

    def generate_reply(self, message, item_description, context=None, after_sale=False, **kwargs):
        self.calls.append(
            {
                "message": message,
                "item_description": item_description,
                "context": context,
                "after_sale": after_sale,
                **kwargs,
            }
        )
        return "自动回复"


class FakeContextManager:
    def __init__(self):
        self.messages = []
        self.saved_orders = []

    def has_paid_order(self, buyer_id, item_id):
        return False

    def get_context_by_chat(self, chat_id):
        return []

    def add_message_by_chat(self, chat_id, user_id, item_id, role, content):
        self.messages.append((chat_id, user_id, item_id, role, content))

    def increment_bargain_count_by_chat(self, chat_id):
        pass

    def get_bargain_count_by_chat(self, chat_id):
        return 0

    def save_paid_order(self, buyer_id, chat_id, item_id, status):
        self.saved_orders.append((buyer_id, chat_id, item_id, status))
        return True


class SellerItemFilterTest(unittest.IsolatedAsyncioTestCase):
    def make_live(self):
        live = XianyuLive.__new__(XianyuLive)
        live.myid = "3920813553"
        live.message_expire_time = 300000
        live.capture_non_chat_messages = False
        live.manual_mode_conversations = set()
        live.manual_mode_timestamps = {}
        live.manual_mode_timeout = 3600
        live.toggle_keywords = "。"
        live.simulate_human_typing = False
        live.reply_only_for_my_items = True
        live.after_payment_followup_enabled = True
        live.after_payment_text = "这个是售后➕下"
        live.after_payment_image_url = "https://img.alicdn.com/imgextra/i3/3920813553/O1CN01fJ7TBp1c7KNEZDgSo_!!3920813553-0-xy_chat.jpg"
        live.after_payment_image_width = 1200
        live.after_payment_image_height = 900
        live.sent_payment_followups = set()
        live.context_manager = FakeContextManager()
        live.customer_service_repository = type(
            "AlwaysClaimRepository",
            (),
            {"claim_message": lambda self, dedupe_key, chat_id: True},
        )()
        live.is_price_related_question = lambda message: False
        live.append_course_knowledge_to_description = lambda desc, question, context_text="": desc
        live.append_item_reply_examples_to_description = lambda desc, item_id, question: desc
        return live

    def chat_sync_package(self, *, item_id="foreign-item", sender_id="other-seller", content="还有吗"):
        chat_message = {
            "1": {
                "2": "chat123@goofish",
                "5": int(time.time() * 1000),
                "10": {
                    "reminderTitle": "对方卖家",
                    "senderUserId": sender_id,
                    "reminderContent": content,
                    "reminderUrl": f"fleamarket://message_chat?itemId={item_id}&peerUserId={sender_id}&sid=chat123",
                },
            }
        }
        return {
            "headers": {"mid": "mid-1", "sid": "sid-1"},
            "body": {"syncPushPackage": {"data": [{"data": "encrypted"}]}},
        }, chat_message

    def test_recognizes_item_as_mine_from_track_params_seller_id(self):
        live = self.make_live()

        self.assertTrue(live.is_my_selling_item({"trackParams": {"sellerId": "3920813553"}}))

    def test_recognizes_item_as_mine_from_sku_seller_id(self):
        live = self.make_live()

        self.assertTrue(live.is_my_selling_item({"skuList": [{"sellerId": 3920813553}]}))

    def test_foreign_item_is_not_mine(self):
        live = self.make_live()

        self.assertFalse(live.is_my_selling_item({"trackParams": {"sellerId": "other-seller"}}))

    def test_item_without_seller_id_is_not_mine_by_default(self):
        live = self.make_live()

        self.assertFalse(live.is_my_selling_item({"title": "缺少卖家信息"}))

    async def test_chat_on_foreign_item_is_acknowledged_but_not_auto_replied(self):
        live = self.make_live()
        foreign_item = {
            "title": "别人卖的课程",
            "desc": "不是我的商品",
            "soldPrice": "100",
            "skuList": [],
            "trackParams": {"sellerId": "other-seller"},
        }
        live.get_current_item_info = lambda item_id, current_question: foreign_item
        ws = FakeWebSocket()
        fake_bot = FakeBot()
        package, decrypted_chat = self.chat_sync_package()

        with patch.object(main, "decrypt", return_value=json.dumps(decrypted_chat, ensure_ascii=False)), \
             patch.object(main, "bot", fake_bot, create=True):
            await live.handle_message(package, ws)

        self.assertEqual(fake_bot.calls, [])
        self.assertEqual(live.context_manager.messages, [])
        self.assertEqual(len(ws.sent), 1)  # 只回 ACK，不发送自动客服内容
        self.assertEqual(json.loads(ws.sent[0])["code"], 200)

    async def test_paid_order_update_for_foreign_item_does_not_send_followup(self):
        live = self.make_live()
        foreign_item = {"trackParams": {"sellerId": "other-seller"}, "title": "别人商品"}
        live.get_current_item_info = lambda item_id, current_question: foreign_item
        followup_calls = []

        async def fake_followup(*args, **kwargs):
            followup_calls.append((args, kwargs))
            return True

        live.send_after_payment_followup = fake_followup
        ws = FakeWebSocket()
        order_message = {
            "1": "order.PNM",
            "2": "chat-order@goofish",
            "3": 1,
            "4": {
                "receiver": "3920813553",
                "redReminder": "等待卖家发货",
                "reminderUrl": "fleamarket://message_chat?itemId=foreign-item&peerUserId=other-seller&sid=chat-order",
                "senderUserId": "other-seller",
            },
            "5": int(time.time() * 1000),
        }
        package = {
            "headers": {"mid": "mid-order", "sid": "sid-order"},
            "body": {"syncPushPackage": {"data": [{"data": "encrypted"}]}},
        }

        with patch.object(main, "decrypt", return_value=json.dumps(order_message, ensure_ascii=False)):
            await live.handle_message(package, ws)

        self.assertEqual(followup_calls, [])
        self.assertEqual(live.context_manager.saved_orders, [])
        self.assertEqual(len(ws.sent), 1)


if __name__ == "__main__":
    unittest.main()
