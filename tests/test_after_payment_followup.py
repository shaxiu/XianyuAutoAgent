import base64
import json
import unittest
import warnings

from loguru import logger

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
from main import XianyuLive

logger.disable("main")


class FakeWebSocket:
    def __init__(self):
        self.sent = []

    async def send(self, payload):
        self.sent.append(payload)


class FakeContextManager:
    def __init__(self, chat=None):
        self.chat = chat
        self.lookups = []

    def get_latest_chat_by_user_id(self, user_id):
        self.lookups.append(user_id)
        return self.chat


class AfterPaymentFollowupTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.live = XianyuLive.__new__(XianyuLive)
        self.live.myid = "3920813553"
        self.live.after_payment_followup_enabled = True
        self.live.after_payment_text = "这个是售后➕下"
        self.live.after_payment_image_url = "https://img.alicdn.com/imgextra/i3/3920813553/O1CN01fJ7TBp1c7KNEZDgSo_!!3920813553-0-xy_chat.jpg"
        self.live.after_payment_image_width = 1200
        self.live.after_payment_image_height = 900
        self.live.sent_payment_followups = set()

    def decode_inner_payloads(self, ws):
        payloads = []
        for raw in ws.sent:
            msg = json.loads(raw)
            encoded = msg["body"][0]["content"]["custom"]["data"]
            payloads.append(json.loads(base64.b64decode(encoded).decode("utf-8")))
        return payloads

    async def test_sends_text_then_image_after_payment(self):
        self.live.context_manager = FakeContextManager({"chat_id": "63302051083", "item_id": "921360684077"})
        ws = FakeWebSocket()

        sent = await self.live.send_after_payment_followup(ws, "3527919744")

        self.assertTrue(sent)
        self.assertEqual(len(ws.sent), 2)
        payloads = self.decode_inner_payloads(ws)
        self.assertEqual(payloads[0], {"contentType": 1, "text": {"text": "这个是售后➕下"}})
        self.assertEqual(payloads[1]["contentType"], 2)
        self.assertEqual(payloads[1]["image"]["pics"][0]["url"], self.live.after_payment_image_url)
        first_msg = json.loads(ws.sent[0])
        self.assertEqual(first_msg["body"][0]["cid"], "63302051083@goofish")
        self.assertEqual(first_msg["body"][1]["actualReceivers"], ["3527919744@goofish", "3920813553@goofish"])

    async def test_does_not_send_without_recent_chat(self):
        self.live.context_manager = FakeContextManager(None)
        ws = FakeWebSocket()

        sent = await self.live.send_after_payment_followup(ws, "3527919744")

        self.assertFalse(sent)
        self.assertEqual(ws.sent, [])

    async def test_deduplicates_same_buyer_chat_item_in_process(self):
        self.live.context_manager = FakeContextManager({"chat_id": "63302051083", "item_id": "921360684077"})
        ws = FakeWebSocket()

        first = await self.live.send_after_payment_followup(ws, "3527919744")
        second = await self.live.send_after_payment_followup(ws, "3527919744")

        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(len(ws.sent), 2)

    def test_extracts_order_info_from_card_update_message(self):
        message = {
            "1": "4199375483943.PNM",
            "2": "63302051083@goofish",
            "3": 1,
            "4": {
                "receiver": "3527919744",
                "redReminder": "等待卖家发货",
                "reminderUrl": "fleamarket://message_chat?itemId=921360684077&peerUserId=3920813553&sid=63302051083&messageId=abc&adv=no",
                "senderUserId": "3920813553",
            },
            "5": 1783434455505,
        }

        result = self.live.extract_order_info(message)

        self.assertEqual(result, {
            "status": "等待卖家发货",
            "buyer_id": "3527919744",
            "chat_id": "63302051083",
            "item_id": "921360684077",
        })

    def test_extracts_order_info_from_bare_trade_status_message_as_chat_id(self):
        message = {
            "1": "62975188663@goofish",
            "2": 1,
            "3": {
                "redReminder": "交易成功",
                "redReminderStyle": "10",
            },
            "4": 1783431855688,
        }

        result = self.live.extract_order_info(message)

        self.assertEqual(result, {
            "status": "交易成功",
            "buyer_id": None,
            "chat_id": "62975188663",
            "item_id": None,
        })

    async def test_sends_after_payment_followup_with_direct_chat_info(self):
        self.live.context_manager = FakeContextManager(None)
        ws = FakeWebSocket()

        sent = await self.live.send_after_payment_followup(
            ws,
            buyer_id="3527919744",
            chat_id="63302051083",
            item_id="921360684077",
        )

        self.assertTrue(sent)
        self.assertEqual(self.live.context_manager.lookups, [])
        payloads = self.decode_inner_payloads(ws)
        self.assertEqual(payloads[0]["text"]["text"], "这个是售后➕下")
        self.assertEqual(payloads[1]["image"]["pics"][0]["url"], self.live.after_payment_image_url)

    async def test_sends_after_payment_followup_by_chat_lookup_when_buyer_missing(self):
        class ChatLookupContextManager(FakeContextManager):
            def __init__(self):
                super().__init__(None)
                self.chat_lookups = []

            def get_latest_buyer_by_chat_id(self, chat_id):
                self.chat_lookups.append(chat_id)
                return {
                    "buyer_id": "3527919744",
                    "chat_id": "63302051083",
                    "item_id": "921360684077",
                }

        self.live.context_manager = ChatLookupContextManager()
        ws = FakeWebSocket()

        sent = await self.live.send_after_payment_followup(ws, buyer_id=None, chat_id="63302051083")

        self.assertTrue(sent)
        self.assertEqual(self.live.context_manager.chat_lookups, ["63302051083"])
        first_msg = json.loads(ws.sent[0])
        self.assertEqual(first_msg["body"][0]["cid"], "63302051083@goofish")
        self.assertEqual(first_msg["body"][1]["actualReceivers"], ["3527919744@goofish", "3920813553@goofish"])


    def test_records_paid_order_from_direct_order_info(self):
        class PaidOrderContextManager(FakeContextManager):
            def __init__(self):
                super().__init__(None)
                self.saved_orders = []

            def save_paid_order(self, buyer_id, chat_id, item_id, status):
                self.saved_orders.append((buyer_id, chat_id, item_id, status))
                return True

        self.live.context_manager = PaidOrderContextManager()
        order_info = {
            "status": "等待卖家发货",
            "buyer_id": "3527919744",
            "chat_id": "63302051083",
            "item_id": "921360684077",
        }

        saved = self.live.record_paid_order_from_info(order_info)

        self.assertTrue(saved)
        self.assertEqual(
            self.live.context_manager.saved_orders,
            [("3527919744", "63302051083", "921360684077", "等待卖家发货")],
        )

    def test_records_paid_order_by_chat_lookup_when_buyer_missing(self):
        class PaidOrderContextManager(FakeContextManager):
            def __init__(self):
                super().__init__(None)
                self.saved_orders = []

            def get_latest_buyer_by_chat_id(self, chat_id):
                return {
                    "buyer_id": "3527919744",
                    "chat_id": "63302051083",
                    "item_id": "921360684077",
                }

            def save_paid_order(self, buyer_id, chat_id, item_id, status):
                self.saved_orders.append((buyer_id, chat_id, item_id, status))
                return True

        self.live.context_manager = PaidOrderContextManager()
        order_info = {
            "status": "交易成功",
            "buyer_id": None,
            "chat_id": "63302051083",
            "item_id": None,
        }

        saved = self.live.record_paid_order_from_info(order_info)

        self.assertFalse(saved)
        self.assertEqual(self.live.context_manager.saved_orders, [])


    def test_records_paid_order_for_buyer_paid_status_by_chat_lookup(self):
        class PaidOrderContextManager(FakeContextManager):
            def __init__(self):
                super().__init__(None)
                self.saved_orders = []

            def get_latest_buyer_by_chat_id(self, chat_id):
                return {
                    "buyer_id": "3840813242",
                    "chat_id": "63291214983",
                    "item_id": "1060725473870",
                }

            def save_paid_order(self, buyer_id, chat_id, item_id, status):
                self.saved_orders.append((buyer_id, chat_id, item_id, status))
                return True

        self.live.context_manager = PaidOrderContextManager()
        order_info = {
            "status": "买家已付款",
            "buyer_id": None,
            "chat_id": "63291214983",
            "item_id": None,
        }

        saved = self.live.record_paid_order_from_info(order_info)

        self.assertTrue(saved)
        self.assertEqual(
            self.live.context_manager.saved_orders,
            [("3840813242", "63291214983", "1060725473870", "买家已付款")],
        )

    def test_after_sale_contact_request_detection(self):
        self.assertTrue(self.live.is_after_sale_contact_request("售后怎么加"))
        self.assertTrue(self.live.is_after_sale_contact_request("客服在哪里"))
        self.assertFalse(self.live.is_after_sale_contact_request("怎么登录"))

    def test_after_payment_status_detection_only_triggers_before_receipt(self):
        self.assertTrue(self.live.is_paid_order_status("买家已付款"))
        self.assertTrue(self.live.is_paid_order_status("等待卖家发货"))
        self.assertFalse(self.live.is_paid_order_status("交易成功"))
        self.assertFalse(self.live.is_paid_order_status("等待买家收货"))
        self.assertFalse(self.live.is_paid_order_status("等待买家付款"))
        self.assertFalse(self.live.is_paid_order_status("交易关闭"))


if __name__ == "__main__":
    unittest.main()
