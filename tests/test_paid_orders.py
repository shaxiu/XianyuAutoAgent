import os
import tempfile
import unittest

from loguru import logger

from context_manager import ChatContextManager

logger.disable("context_manager")


class PaidOrdersTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.manager = ChatContextManager(db_path=os.path.join(self.tmpdir.name, "chat.db"))

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_save_and_check_paid_order_by_buyer_and_item(self):
        saved = self.manager.save_paid_order(
            buyer_id="buyer1",
            chat_id="chat1",
            item_id="item1",
            status="等待卖家发货",
        )

        self.assertTrue(saved)
        self.assertTrue(self.manager.has_paid_order("buyer1", "item1"))
        self.assertFalse(self.manager.has_paid_order("buyer1", "item2"))
        self.assertFalse(self.manager.has_paid_order("buyer2", "item1"))

    def test_save_paid_order_updates_existing_status(self):
        self.manager.save_paid_order("buyer1", "chat1", "item1", "等待卖家发货")
        self.manager.save_paid_order("buyer1", "chat1", "item1", "交易成功")

        order = self.manager.get_paid_order("buyer1", "item1")

        self.assertEqual(order["buyer_id"], "buyer1")
        self.assertEqual(order["chat_id"], "chat1")
        self.assertEqual(order["item_id"], "item1")
        self.assertEqual(order["status"], "交易成功")

    def test_does_not_save_paid_order_without_required_ids(self):
        self.assertFalse(self.manager.save_paid_order("", "chat1", "item1", "等待卖家发货"))
        self.assertFalse(self.manager.save_paid_order("buyer1", "", "item1", "等待卖家发货"))
        self.assertFalse(self.manager.save_paid_order("buyer1", "chat1", "", "等待卖家发货"))


if __name__ == "__main__":
    unittest.main()
