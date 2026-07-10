import os
import sqlite3
import tempfile
import unittest

from customer_service.memory_models import AgentMemory
from customer_service.memory_repository import MemoryRepository


def make_memory(**overrides):
    payload = {
        "course_key": "course-a",
        "item_id": "item1",
        "source_chat_id": "chat1",
        "source_customer_messages": ["有解析吗"],
        "source_seller_reply": "书里有详细解析",
        "question_type": "materials",
        "memory_kind": "fact",
        "facts": {"book_has_explanations": True},
        "strategy": "先回答已知事实",
        "reference_reply": "书里有详细解析。",
        "scope": "course",
        "volatility": "stable",
        "status": "active",
        "confidence": 0.96,
    }
    payload.update(overrides)
    return AgentMemory(**payload)


class AgentMemoryRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "chat.db")
        self.repository = MemoryRepository(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_memory_status_can_be_changed(self):
        memory_id = self.repository.insert_memory(make_memory())

        changed = self.repository.set_status(memory_id, "disabled")

        self.assertTrue(changed)
        self.assertEqual(self.repository.get_memory(memory_id).status, "disabled")

    def test_conflict_lookup_matches_course_and_question_type(self):
        self.repository.insert_memory(make_memory(
            source_customer_messages=["有群吗"],
            source_seller_reply="没有群",
            question_type="teacher_group",
            facts={"has_group": False},
            strategy="直接说明",
            reference_reply="暂时没有群。",
            confidence=0.9,
        ))
        self.repository.insert_memory(make_memory(
            course_key="course-b",
            question_type="teacher_group",
            facts={"has_group": False},
        ))

        conflicts = self.repository.find_active_conflicts(
            "course-a", "teacher_group", {"has_group": True}
        )

        self.assertEqual(len(conflicts), 1)
        self.assertEqual(conflicts[0].course_key, "course-a")

    def test_memory_round_trip_preserves_structured_fields_and_unicode(self):
        memory_id = self.repository.insert_memory(make_memory(
            unknowns=["试看"],
            conditions={"grade": "四年级"},
            expires_at="2027-01-01T00:00:00+00:00",
        ))

        restored = self.repository.get_memory(memory_id)

        self.assertEqual(restored.id, memory_id)
        self.assertEqual(restored.facts, {"book_has_explanations": True})
        self.assertEqual(restored.unknowns, ["试看"])
        self.assertEqual(restored.conditions, {"grade": "四年级"})
        self.assertEqual(restored.source_customer_messages, ["有解析吗"])
        with sqlite3.connect(self.db_path) as connection:
            raw = connection.execute(
                "SELECT facts_json FROM agent_memories WHERE id = ?",
                (memory_id,),
            ).fetchone()[0]
        self.assertIn("book_has_explanations", raw)
        self.assertNotIn("\\u", raw)

    def test_update_list_and_delete_keep_fts_in_sync(self):
        memory_id = self.repository.insert_memory(make_memory())

        updated = self.repository.update_memory(
            memory_id,
            reference_reply="纸质书内附完整解析。",
            facts={"book_has_explanations": True, "paper_book": True},
        )

        self.assertTrue(updated)
        listed = self.repository.list_memories(query="纸质书")
        self.assertEqual([memory.id for memory in listed], [memory_id])
        self.assertEqual(listed[0].facts["paper_book"], True)
        self.assertTrue(self.repository.delete_memory(memory_id))
        self.assertIsNone(self.repository.get_memory(memory_id))
        self.assertEqual(self.repository.list_memories(query="纸质书"), [])

    def test_whitelisted_fields_reject_unknown_values(self):
        for field, value in (
            ("scope", "chat"),
            ("status", "approved"),
            ("volatility", "forever"),
            ("memory_kind", "anything"),
        ):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    self.repository.insert_memory(make_memory(**{field: value}))

    def test_course_scope_requires_a_course_key(self):
        with self.assertRaises(ValueError):
            self.repository.insert_memory(make_memory(
                course_key=None,
                scope="course",
            ))


if __name__ == "__main__":
    unittest.main()
