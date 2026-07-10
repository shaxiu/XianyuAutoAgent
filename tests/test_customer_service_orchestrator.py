import json
import os
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone

from customer_service.models import (
    ConversationState,
    ReplyAction,
    ReplyDecision,
    ReplyRequest,
    SalesStage,
)
from customer_service.orchestrator import CustomerServiceOrchestrator
from customer_service.repository import CustomerServiceRepository


def answer_decision(**overrides):
    payload = {
        "signal": "inquiry",
        "stage": "answering",
        "action": "answer",
        "answer": "书里有详细解析。",
        "follow_up": "",
        "state_updates": {},
        "knowledge_ids": ["course:test:materials"],
        "memory_ids": [7],
        "confidence": 0.95,
    }
    payload.update(overrides)
    return ReplyDecision.from_dict(payload)


class FakePlanner:
    def __init__(self, decision=None, error=None, attempts=1):
        self.decision = decision or answer_decision()
        self.error = error
        self.attempts = attempts
        self.last_attempts = 0
        self.calls = []

    def plan(self, **kwargs):
        self.calls.append(kwargs)
        self.last_attempts = self.attempts
        if self.error:
            raise self.error
        return self.decision


class FakeEvidenceProvider:
    def __init__(self, evidence=None, error=None):
        self.evidence = evidence or {
            "knowledge_text": "课程资料说明：书里有详细解析。",
            "memory_text": "卖家通常直接说明解析情况。",
            "knowledge_ids": ["course:test:materials"],
            "memory_ids": [7],
        }
        self.error = error
        self.calls = []

    def search(self, request, state):
        self.calls.append((request, state.to_dict()))
        if self.error:
            raise self.error
        return self.evidence


class CustomerServiceOrchestratorTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "chat.db")
        self.repository = CustomerServiceRepository(self.db_path)

    def tearDown(self):
        self.tmpdir.cleanup()

    def build_orchestrator(self, planner=None, evidence_provider=None):
        return CustomerServiceOrchestrator(
            repository=self.repository,
            planner=planner or FakePlanner(),
            evidence_provider=evidence_provider or FakeEvidenceProvider(),
        )

    def latest_audit(self):
        with sqlite3.connect(self.db_path) as connection:
            connection.row_factory = sqlite3.Row
            row = connection.execute(
                "SELECT * FROM reply_audits ORDER BY id DESC LIMIT 1"
            ).fetchone()
        return dict(row)

    def test_acknowledgement_skips_evidence_and_planner(self):
        planner = FakePlanner()
        evidence_provider = FakeEvidenceProvider()
        orchestrator = self.build_orchestrator(planner, evidence_provider)

        decision = orchestrator.generate(
            ReplyRequest("好的", "商品", [], False, "chat1", "item1")
        )

        self.assertEqual(decision.customer_text(), "好的，有需要随时联系哦。")
        self.assertEqual(planner.calls, [])
        self.assertEqual(evidence_provider.calls, [])
        self.assertEqual(self.latest_audit()["model_attempts"], 0)

    def test_complex_question_calls_planner_once_with_evidence(self):
        planner = FakePlanner()
        orchestrator = self.build_orchestrator(planner)

        decision = orchestrator.generate(
            ReplyRequest("有解析吗", "商品", [], False, "chat1", "item1")
        )

        self.assertEqual(decision.action, ReplyAction.ANSWER)
        self.assertEqual(len(planner.calls), 1)
        self.assertEqual(
            planner.calls[0]["knowledge_text"],
            "课程资料说明：书里有详细解析。",
        )
        self.assertEqual(self.latest_audit()["model_attempts"], 1)

    def test_planner_failure_uses_question_fallback_and_audits_attempts(self):
        planner = FakePlanner(error=RuntimeError("provider down"), attempts=2)
        orchestrator = self.build_orchestrator(planner)

        decision = orchestrator.generate(
            ReplyRequest("课程怎么样", "商品", [], False, "chat1", "item1")
        )

        self.assertEqual(decision.action, ReplyAction.REQUEST_CLARIFICATION)
        self.assertIn("具体想了解", decision.customer_text())
        audit = self.latest_audit()
        self.assertEqual(audit["model_attempts"], 2)
        self.assertIn("RuntimeError: provider down", audit["fallback_reason"])

    def test_evidence_failure_uses_intent_aware_fallback(self):
        planner = FakePlanner()
        evidence_provider = FakeEvidenceProvider(error=RuntimeError("index unavailable"))
        orchestrator = self.build_orchestrator(planner, evidence_provider)

        decision = orchestrator.generate(
            ReplyRequest("我再考虑一下", "商品", [], False, "chat1", "item1")
        )

        self.assertEqual(decision.action, ReplyAction.ASK_OBJECTION)
        self.assertEqual(planner.calls, [])
        self.assertIn("RuntimeError: index unavailable", self.latest_audit()["fallback_reason"])

    def test_unknown_evidence_reference_is_rejected(self):
        planner = FakePlanner(
            decision=answer_decision(knowledge_ids=["course:invented:fact"])
        )
        orchestrator = self.build_orchestrator(planner)

        decision = orchestrator.generate(
            ReplyRequest("有解析吗", "商品", [], False, "chat1", "item1")
        )

        self.assertEqual(decision.action, ReplyAction.REQUEST_CLARIFICATION)
        self.assertIn("unknown knowledge IDs", self.latest_audit()["fallback_reason"])

    def test_customer_text_over_120_characters_is_rejected(self):
        planner = FakePlanner(decision=answer_decision(answer="长" * 121))
        orchestrator = self.build_orchestrator(planner)

        decision = orchestrator.generate(
            ReplyRequest("有解析吗", "商品", [], False, "chat1", "item1")
        )

        self.assertEqual(decision.action, ReplyAction.REQUEST_CLARIFICATION)
        self.assertIn("120", self.latest_audit()["fallback_reason"])

    def test_repeated_reply_becomes_specific_clarification(self):
        planner = FakePlanner(decision=answer_decision(answer="书里有详细解析。"))
        orchestrator = self.build_orchestrator(planner)

        decision = orchestrator.generate(
            ReplyRequest(
                "还有吗",
                "商品",
                [{"role": "assistant", "content": "书里有详细解析。"}],
                False,
                "chat1",
                "item1",
            )
        )

        self.assertEqual(decision.action, ReplyAction.REQUEST_CLARIFICATION)
        self.assertEqual(
            decision.customer_text(),
            "这点前面已经说明过了，您还想具体确认哪部分呢？",
        )

    def test_cta_in_cooldown_is_downgraded_and_purchase_follow_up_removed(self):
        self.repository.save_state(ConversationState(
            chat_id="chat1",
            item_id="item1",
            last_cta_at=datetime.now(timezone.utc).isoformat(),
        ))
        planner = FakePlanner(decision=answer_decision(
            action="soft_call_to_action",
            answer="这套适合自主学习。",
            follow_up="需要的话可以直接拍下。",
        ))
        orchestrator = self.build_orchestrator(planner)

        decision = orchestrator.generate(
            ReplyRequest("适合自学吗", "商品", [], False, "chat1", "item1")
        )

        self.assertEqual(decision.action, ReplyAction.ANSWER)
        self.assertEqual(decision.customer_text(), "这套适合自主学习。")

    def test_purchase_instruction_requires_purchase_signal_or_ready_stage(self):
        planner = FakePlanner(decision=answer_decision(
            action="purchase_instruction",
            answer="直接拍下就可以。",
        ))
        orchestrator = self.build_orchestrator(planner)

        decision = orchestrator.generate(
            ReplyRequest("课程怎么样", "商品", [], False, "chat1", "item1")
        )

        self.assertEqual(decision.action, ReplyAction.REQUEST_CLARIFICATION)
        self.assertIn("purchase instruction", self.latest_audit()["fallback_reason"])

    def test_commit_persists_request_scope_state_and_cta_time(self):
        planner = FakePlanner(decision=answer_decision(
            signal="purchase_intent",
            stage="ready_to_buy",
            action="purchase_instruction",
            answer="可以直接拍下。",
            state_updates={"slots": {"grade": "四年级"}},
        ))
        orchestrator = self.build_orchestrator(planner)

        decision = orchestrator.generate(ReplyRequest(
            "可以拍吗",
            "商品",
            [],
            False,
            "chat1",
            "item1",
            "course-a",
        ))

        state = self.repository.load_state("chat1", "item1")
        self.assertEqual(decision.action, ReplyAction.PURCHASE_INSTRUCTION)
        self.assertEqual(state.course_key, "course-a")
        self.assertEqual(state.slots["grade"], "四年级")
        self.assertEqual(state.stage, SalesStage.READY_TO_BUY)
        self.assertEqual(state.last_action, ReplyAction.PURCHASE_INSTRUCTION)
        self.assertIsNotNone(state.last_cta_at)
        self.assertIsNotNone(datetime.fromisoformat(state.last_cta_at).tzinfo)
        audit = self.latest_audit()
        self.assertEqual(json.loads(audit["knowledge_ids_json"]), ["course:test:materials"])
        self.assertEqual(json.loads(audit["memory_ids_json"]), [7])

    def test_after_sale_request_overrides_loaded_stage_before_planning(self):
        planner = FakePlanner(decision=answer_decision(
            signal="aftersale",
            stage="aftersale",
            action="aftersale_help",
            answer="您把登录提示发我看下。",
        ))
        orchestrator = self.build_orchestrator(planner)

        orchestrator.generate(
            ReplyRequest("登不上", "商品", [], True, "chat1", "item1")
        )

        self.assertEqual(planner.calls[0]["state"].stage, SalesStage.AFTERSALE)

    def test_model_state_updates_cannot_override_trusted_course_or_cta_time(self):
        planner = FakePlanner(decision=answer_decision(state_updates={
            "course_key": "invented-course",
            "last_action": "soft_call_to_action",
            "last_cta_at": "2099-01-01T00:00:00+00:00",
        }))
        evidence_provider = FakeEvidenceProvider(evidence={
            "knowledge_text": "课程资料说明：书里有详细解析。",
            "memory_text": "",
            "knowledge_ids": ["course:test:materials"],
            "memory_ids": [7],
            "course_key": "trusted-course",
        })
        orchestrator = self.build_orchestrator(planner, evidence_provider)

        orchestrator.generate(
            ReplyRequest("有解析吗", "商品", [], False, "chat1", "item1")
        )

        state = self.repository.load_state("chat1", "item1")
        self.assertEqual(state.course_key, "trusted-course")
        self.assertEqual(state.last_action, ReplyAction.ANSWER)
        self.assertIsNone(state.last_cta_at)

    def test_after_sale_request_cannot_be_turned_into_purchase_promotion(self):
        planner = FakePlanner(decision=answer_decision(
            signal="purchase_intent",
            stage="ready_to_buy",
            action="purchase_instruction",
            answer="直接拍下就可以。",
        ))
        orchestrator = self.build_orchestrator(planner)

        decision = orchestrator.generate(
            ReplyRequest("登不上", "商品", [], True, "chat1", "item1")
        )

        self.assertEqual(decision.action, ReplyAction.AFTERSALE_HELP)
        self.assertNotIn("拍下", decision.customer_text())
        self.assertIn("after-sale request", self.latest_audit()["fallback_reason"])


if __name__ == "__main__":
    unittest.main()
