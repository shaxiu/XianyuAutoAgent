import os
import sqlite3
import tempfile
import unittest

from customer_service.admin import create_memory_admin_app
from customer_service.memory_models import AgentMemory
from customer_service.memory_repository import MemoryRepository
from customer_service.models import ReplyDecision, ReplyRequest
from customer_service.orchestrator import CustomerServiceOrchestrator, PROMPT_VERSION
from customer_service.repository import CustomerServiceRepository


class StaticEvidence:
    def __init__(self, memory_ids=None):
        self.memory_ids = memory_ids or []

    def search(self, request, state):
        return {
            "knowledge_text": "资料说明",
            "memory_text": "历史人工口径",
            "knowledge_ids": ["course:test:materials"],
            "memory_ids": self.memory_ids,
        }


class StaticPlanner:
    def __init__(self, decision=None, error=None, attempts=1):
        self.decision = decision
        self.error = error
        self.last_attempts = attempts

    def plan(self, **kwargs):
        if self.error:
            raise self.error
        return self.decision


def decision(memory_ids=None):
    return ReplyDecision.from_dict({
        "signal": "inquiry",
        "stage": "answering",
        "action": "answer",
        "answer": "书里有详细解析。",
        "follow_up": "",
        "state_updates": {},
        "knowledge_ids": ["course:test:materials"],
        "memory_ids": memory_ids or [],
        "confidence": 0.95,
    })


def memory():
    return AgentMemory(
        course_key="course-a",
        item_id="item1",
        source_chat_id="source-chat-secret",
        source_customer_messages=["有解析吗"],
        source_seller_reply="书里有解析",
        question_type="materials",
        memory_kind="fact",
        facts={"book_has_explanations": True},
        strategy="直接回答",
        reference_reply="书里有详细解析。",
        scope="course",
        volatility="stable",
        status="active",
        confidence=0.95,
    )


class ReplyAuditTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "chat.db")
        self.repository = CustomerServiceRepository(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def latest_audit_id(self):
        with sqlite3.connect(self.db_path) as connection:
            return connection.execute(
                "SELECT id FROM reply_audits ORDER BY id DESC LIMIT 1"
            ).fetchone()[0]

    def test_acknowledgement_audits_zero_model_calls_and_prompt_version(self):
        orchestrator = CustomerServiceOrchestrator(
            self.repository,
            StaticPlanner(decision()),
            StaticEvidence(),
        )

        orchestrator.generate(
            ReplyRequest("好的", "商品", [], False, "chat1", "item1")
        )

        audit = self.repository.get_reply_audit(self.latest_audit_id())
        self.assertEqual(audit["prompt_version"], PROMPT_VERSION)
        self.assertEqual(audit["signal"], "acknowledgement")
        self.assertEqual(audit["action"], "close_conversation")
        self.assertEqual(audit["knowledge_ids"], [])
        self.assertEqual(audit["memory_ids"], [])
        self.assertEqual(audit["model_attempts"], 0)
        self.assertIsNone(audit["fallback_reason"])
        metrics = self.repository.get_operational_metrics()
        self.assertEqual(metrics["reply_count"], 1)
        self.assertEqual(metrics["zero_model_call_count"], 1)

    def test_model_failure_records_fallback_reason_and_attempt_count(self):
        orchestrator = CustomerServiceOrchestrator(
            self.repository,
            StaticPlanner(error=RuntimeError("provider down"), attempts=3),
            StaticEvidence(),
        )

        orchestrator.generate(
            ReplyRequest("课程怎么样", "商品", [], False, "chat1", "item1")
        )

        audit = self.repository.get_reply_audit(self.latest_audit_id())
        self.assertEqual(audit["model_attempts"], 3)
        self.assertIn("RuntimeError: provider down", audit["fallback_reason"])
        self.assertEqual(self.repository.get_operational_metrics()["fallback_count"], 1)

    def test_memory_assisted_reply_is_counted_and_detail_shows_audit_action(self):
        memory_repository = MemoryRepository(self.db_path)
        memory_id = memory_repository.insert_memory(memory())
        orchestrator = CustomerServiceOrchestrator(
            self.repository,
            StaticPlanner(decision([memory_id])),
            StaticEvidence([memory_id]),
            memory_repository=memory_repository,
        )

        orchestrator.generate(ReplyRequest(
            "有解析吗", "商品", [], False, "chat-customer-secret", "item1"
        ))

        metrics = self.repository.get_operational_metrics()
        self.assertEqual(metrics["memory_assisted_count"], 1)
        app = create_memory_admin_app(memory_repository)
        app.config.update(TESTING=True)
        response = app.test_client().get("/memories/{}".format(memory_id))
        html = response.get_data(as_text=True)
        self.assertIn("answer", html)
        self.assertNotIn("chat-customer-secret", html)
        self.assertIn("cha…ret", html)
        self.assertIn("自动回复", html)

    def test_duplicate_claim_increments_operational_metric(self):
        self.assertTrue(self.repository.claim_message("same-key", "chat1"))
        self.assertFalse(self.repository.claim_message("same-key", "chat1"))

        metrics = self.repository.get_operational_metrics()

        self.assertEqual(metrics["duplicate_skipped_count"], 1)


if __name__ == "__main__":
    unittest.main()
