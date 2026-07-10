import os
import sqlite3
import tempfile
import unittest

from customer_service.factory import CombinedEvidenceProvider
from customer_service.memory_models import AgentMemory
from customer_service.memory_repository import MemoryRepository
from customer_service.memory_retriever import MemoryRetriever
from customer_service.models import (
    ConversationState,
    ReplyDecision,
    ReplyRequest,
)
from customer_service.orchestrator import CustomerServiceOrchestrator
from customer_service.repository import CustomerServiceRepository


def make_memory(name, **overrides):
    payload = {
        "course_key": "course-a",
        "item_id": "item-current",
        "source_chat_id": "chat-secret-{}".format(name),
        "source_customer_messages": ["有解析吗"],
        "source_seller_reply": "书里有解析",
        "question_type": "materials",
        "memory_kind": "fact",
        "facts": {"{}_fact".format(name): True},
        "unknowns": ["{}_unknown".format(name)],
        "conditions": {},
        "strategy": "{}策略".format(name),
        "reference_reply": "{}参考回答".format(name),
        "scope": "item",
        "volatility": "stable",
        "status": "active",
        "confidence": 0.95,
    }
    payload.update(overrides)
    return AgentMemory(**payload)


class MemoryRetrievalTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "chat.db")
        self.repository = MemoryRepository(self.db_path)
        self.retriever = MemoryRetriever(self.repository)

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_retrieves_item_course_and_global_but_not_disabled_or_expired(self):
        item_id = self.repository.insert_memory(make_memory("item"))
        course_id = self.repository.insert_memory(make_memory(
            "course",
            item_id="item-other",
            scope="course",
        ))
        global_id = self.repository.insert_memory(make_memory(
            "global",
            course_key=None,
            item_id="item-source",
            scope="global",
        ))
        disabled_id = self.repository.insert_memory(make_memory(
            "disabled",
            status="disabled",
        ))
        expired_id = self.repository.insert_memory(make_memory(
            "expired",
            expires_at="2000-01-01 00:00:00",
        ))

        result = self.retriever.retrieve(
            item_id="item-current",
            course_key="course-a",
            query="有解析吗",
            question_type="materials",
        )

        self.assertEqual(result.memory_ids[0], item_id)
        self.assertEqual(set(result.memory_ids), {item_id, course_id, global_id})
        self.assertNotIn(disabled_id, result.memory_ids)
        self.assertNotIn(expired_id, result.memory_ids)
        self.assertLessEqual(len(result.facts), 3)
        self.assertLessEqual(len(result.strategies), 3)
        self.assertLessEqual(len(result.reference_replies), 2)
        self.assertLessEqual(len(result.memory_ids), 5)
        self.assertNotIn("chat-secret", result.text)

    def test_output_caps_content_across_many_matching_memories(self):
        for index in range(8):
            self.repository.insert_memory(make_memory(
                str(index),
                scope="course",
                item_id="item-{}".format(index),
                facts={
                    "fact_{}_a".format(index): True,
                    "fact_{}_b".format(index): True,
                },
            ))

        result = self.retriever.retrieve(
            item_id="item-current",
            course_key="course-a",
            query="解析",
            question_type="materials",
        )

        self.assertLessEqual(len(result.memory_ids), 5)
        for memory_id in result.memory_ids:
            self.assertIn("[memory_id={}]".format(memory_id), result.text)
        self.assertEqual(len(result.facts), 3)
        self.assertEqual(len(result.strategies), 3)
        self.assertEqual(len(result.reference_replies), 2)

    def test_combined_evidence_provider_exposes_only_retrieved_memory(self):
        memory_id = self.repository.insert_memory(make_memory("course", scope="course"))
        provider = CombinedEvidenceProvider(self.retriever)
        request = ReplyRequest(
            "有解析吗",
            "商品页说明",
            [],
            False,
            "chat1",
            "item-current",
            "course-a",
        )

        evidence = provider.search(
            request,
            ConversationState("chat1", "item-current", course_key="course-a"),
        )

        self.assertEqual(evidence["knowledge_text"], "")
        self.assertEqual(evidence["knowledge_ids"], [])
        self.assertEqual(evidence["memory_ids"], [memory_id])
        self.assertIn("course策略", evidence["memory_text"])

    def test_orchestrator_records_usage_against_reply_audit(self):
        memory_id = self.repository.insert_memory(make_memory("used", scope="course"))
        customer_repository = CustomerServiceRepository(self.db_path)
        provider = CombinedEvidenceProvider(self.retriever)

        class Planner:
            last_attempts = 1

            def plan(self, **kwargs):
                return ReplyDecision.from_dict({
                    "signal": "inquiry",
                    "stage": "answering",
                    "action": "answer",
                    "answer": "书里有详细解析。",
                    "follow_up": "",
                    "state_updates": {},
                    "knowledge_ids": [],
                    "memory_ids": [memory_id],
                    "confidence": 0.95,
                })

        orchestrator = CustomerServiceOrchestrator(
            repository=customer_repository,
            planner=Planner(),
            evidence_provider=provider,
            memory_repository=self.repository,
        )

        orchestrator.generate(ReplyRequest(
            "有解析吗",
            "商品",
            [],
            False,
            "chat1",
            "item-current",
            "course-a",
        ))

        self.assertEqual(self.repository.get_memory(memory_id).usage_count, 1)
        with sqlite3.connect(self.db_path) as connection:
            usage = connection.execute(
                "SELECT memory_id, chat_id, reply_audit_id FROM memory_usage"
            ).fetchone()
            audit_id = connection.execute(
                "SELECT id FROM reply_audits ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]
        self.assertEqual(usage, (memory_id, "chat1", audit_id))


if __name__ == "__main__":
    unittest.main()
