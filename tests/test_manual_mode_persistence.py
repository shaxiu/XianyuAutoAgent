import os
import tempfile
import unittest
import warnings

from loguru import logger

from context_manager import ChatContextManager

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
from main import XianyuLive

logger.disable("context_manager")
logger.disable("main")


class ManualModePersistenceTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "chat.db")

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_context_manager_persists_manual_mode_across_instances(self):
        first = ChatContextManager(db_path=self.db_path)

        saved = first.save_manual_mode("chat1", "item1")

        second = ChatContextManager(db_path=self.db_path)
        modes = second.get_manual_modes()

        self.assertTrue(saved)
        self.assertEqual(len(modes), 1)
        self.assertEqual(modes[0]["chat_id"], "chat1")
        self.assertEqual(modes[0]["item_id"], "item1")
        self.assertIn("entered_at", modes[0])

    def test_context_manager_removes_manual_mode_only_after_manual_restore(self):
        manager = ChatContextManager(db_path=self.db_path)
        manager.save_manual_mode("chat1", "item1")

        removed = manager.remove_manual_mode("chat1")

        self.assertTrue(removed)
        self.assertEqual(manager.get_manual_modes(), [])

    def make_live(self, manager):
        live = XianyuLive.__new__(XianyuLive)
        live.context_manager = manager
        live.manual_mode_conversations = set()
        live.manual_mode_timestamps = {}
        live.manual_mode_timeout = 0
        live.persist_manual_mode = True
        return live

    def test_xianyu_live_loads_persisted_manual_modes_on_startup(self):
        manager = ChatContextManager(db_path=self.db_path)
        manager.save_manual_mode("chat1", "item1")
        live = self.make_live(manager)

        live.load_persisted_manual_modes()

        self.assertTrue(live.is_manual_mode("chat1"))

    def test_enter_and_exit_manual_mode_updates_database(self):
        manager = ChatContextManager(db_path=self.db_path)
        live = self.make_live(manager)

        live.enter_manual_mode("chat1", "item1")
        self.assertTrue(manager.get_manual_modes())

        live.exit_manual_mode("chat1")
        self.assertEqual(manager.get_manual_modes(), [])

    def test_manual_mode_with_zero_timeout_does_not_auto_expire(self):
        manager = ChatContextManager(db_path=self.db_path)
        live = self.make_live(manager)
        live.manual_mode_timeout = 0
        live.manual_mode_conversations.add("chat1")
        live.manual_mode_timestamps["chat1"] = 1

        self.assertTrue(live.is_manual_mode("chat1"))


if __name__ == "__main__":
    unittest.main()
