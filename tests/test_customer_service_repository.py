import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from customer_service.database import connect_database
from customer_service.models import ConversationState, SalesStage
from customer_service.repository import CustomerServiceRepository


class CustomerServiceRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary_directory.cleanup)
        self.db_path = Path(self.temporary_directory.name) / "nested" / "chat_history.db"

    def test_message_claim_is_shared_between_repository_instances(self):
        first_repository = CustomerServiceRepository(self.db_path)
        second_repository = CustomerServiceRepository(self.db_path)

        self.assertTrue(first_repository.claim_message("key-1", "chat1"))
        self.assertFalse(second_repository.claim_message("key-1", "chat1"))

    def test_saved_state_can_be_loaded_by_another_repository(self):
        first_repository = CustomerServiceRepository(self.db_path)
        second_repository = CustomerServiceRepository(self.db_path)
        state = ConversationState(
            chat_id="chat1",
            item_id="item1",
            course_key="course-a",
            slots={"grade": "四年级"},
            stage=SalesStage.MATCHING,
        )

        first_repository.save_state(state)
        restored = second_repository.load_state("chat1", "item1")

        self.assertEqual(restored.course_key, "course-a")
        self.assertEqual(restored.slots, {"grade": "四年级"})
        self.assertEqual(restored.stage, SalesStage.MATCHING)

    def test_missing_state_uses_requested_identifiers_and_defaults(self):
        repository = CustomerServiceRepository(self.db_path)

        state = repository.load_state("missing-chat", "missing-item")

        self.assertEqual(state.chat_id, "missing-chat")
        self.assertEqual(state.item_id, "missing-item")
        self.assertEqual(state.stage, SalesStage.DISCOVERY)
        self.assertEqual(state.slots, {})

    def test_database_settings_enable_wal_and_busy_timeout(self):
        repository = CustomerServiceRepository(self.db_path)

        journal_mode, busy_timeout = repository.database_settings()

        self.assertEqual(journal_mode.lower(), "wal")
        self.assertGreaterEqual(busy_timeout, 5000)

    def test_record_audit_returns_queryable_row_id(self):
        repository = CustomerServiceRepository(self.db_path)

        row_id = repository.record_audit(
            chat_id="chat1",
            item_id="item1",
            prompt_version="v1",
            signal="inquiry",
            stage="answering",
            action="answer",
            knowledge_ids=["课程:四年级"],
            memory_ids=[7, 8],
            model_attempts=2,
            fallback_reason=None,
        )

        with closing(connect_database(self.db_path)) as connection:
            row = connection.execute(
                "SELECT * FROM reply_audits WHERE id = ?", (row_id,)
            ).fetchone()

        self.assertIsNotNone(row)
        self.assertEqual(row["chat_id"], "chat1")
        self.assertEqual(json.loads(row["knowledge_ids_json"]), ["课程:四年级"])
        self.assertEqual(json.loads(row["memory_ids_json"]), [7, 8])
        self.assertEqual(row["model_attempts"], 2)

    def test_cleanup_processed_messages_only_removes_expired_claims(self):
        repository = CustomerServiceRepository(self.db_path)
        repository.claim_message("expired-key", "chat1")
        repository.claim_message("recent-key", "chat1")
        with closing(connect_database(self.db_path)) as connection:
            with connection:
                connection.execute(
                    """
                    UPDATE processed_messages
                    SET created_at = datetime('now', '-8 days')
                    WHERE dedupe_key = ?
                    """,
                    ("expired-key",),
                )

        deleted_count = repository.cleanup_processed_messages(retention_days=7)

        with closing(connect_database(self.db_path)) as connection:
            remaining_keys = {
                row["dedupe_key"]
                for row in connection.execute(
                    "SELECT dedupe_key FROM processed_messages"
                ).fetchall()
            }
        self.assertEqual(deleted_count, 1)
        self.assertEqual(remaining_keys, {"recent-key"})


if __name__ == "__main__":
    unittest.main()
