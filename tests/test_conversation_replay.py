import json
import os
import tempfile
import unittest
from pathlib import Path

from customer_service.message_guard import build_dedupe_key
from customer_service.models import ReplyDecision
from customer_service.orchestrator import CustomerServiceOrchestrator
from customer_service.repository import CustomerServiceRepository
from scripts.replay_conversations import evaluate_case


class EmptyEvidence:
    def search(self, request, state):
        return {
            "knowledge_text": "",
            "memory_text": "",
            "knowledge_ids": [],
            "memory_ids": [],
        }


class GoldenPlanner:
    def __init__(self):
        self.calls = []
        self.last_attempts = 0

    def plan(self, user_msg, **kwargs):
        self.calls.append(user_msg)
        self.last_attempts = 1
        decisions = {
            "浅奥": {
                "signal": "provide_information",
                "stage": "matching",
                "action": "answer",
                "answer": "浅奥收到，四年级这套可以继续了解课程内容。",
                "state_updates": {"slots": {"class_type": "浅奥"}},
            },
            "有解析吗": {
                "signal": "inquiry",
                "stage": "answering",
                "action": "answer",
                "answer": "书里有详细解析。",
            },
            "我再考虑一下": {
                "signal": "hesitation",
                "stage": "considering",
                "action": "ask_objection",
                "answer": "可以的，您主要顾虑难度、学习方式还是价格呢？",
            },
            "有点贵": {
                "signal": "hesitation",
                "stage": "considering",
                "action": "ask_objection",
                "answer": "理解，您主要是预算方面有顾虑吗？我帮您具体看下。",
            },
            "可以拍吗": {
                "signal": "purchase_intent",
                "stage": "ready_to_buy",
                "action": "purchase_instruction",
                "answer": "可以，直接在当前商品页拍下即可。",
            },
            "登不上": {
                "signal": "aftersale",
                "stage": "aftersale",
                "action": "aftersale_help",
                "answer": "您把登录提示或截图发我下，我帮您看。",
            },
            "有老师一对一答疑吗": {
                "signal": "inquiry",
                "stage": "answering",
                "action": "request_clarification",
                "answer": "课程资料暂未写明这项服务，我帮您确认下。",
            },
            "书里有解析吗": {
                "signal": "inquiry",
                "stage": "answering",
                "action": "answer",
                "answer": "书里有详细解析。",
            },
        }
        payload = decisions[user_msg]
        payload.update({
            "follow_up": "",
            "state_updates": payload.get("state_updates", {}),
            "knowledge_ids": [],
            "memory_ids": [],
            "confidence": 0.95,
        })
        return ReplyDecision.from_dict(payload)


class ConversationReplayTest(unittest.TestCase):
    def setUp(self):
        self.cases = json.loads(
            Path("tests/fixtures/golden_conversations.json").read_text(
                encoding="utf-8"
            )
        )
        self.tmpdir = tempfile.TemporaryDirectory()
        self.repository = CustomerServiceRepository(
            os.path.join(self.tmpdir.name, "replay.db")
        )
        self.planner = GoldenPlanner()
        self.orchestrator = CustomerServiceOrchestrator(
            self.repository,
            self.planner,
            EmptyEvidence(),
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_fixture_contains_nine_required_scenarios(self):
        self.assertEqual(len(self.cases), 9)
        self.assertEqual(
            {case["name"] for case in self.cases},
            {
                "acknowledgement_after_complete_answer",
                "customer_provides_requested_class_type",
                "repeated_question_avoids_verbatim_reply",
                "unclear_hesitation_asks_objection",
                "price_objection_is_handled_before_cta",
                "explicit_purchase_intent_gets_purchase_action",
                "paid_customer_login_problem_is_aftersale",
                "unknown_course_fact_is_not_invented",
                "duplicate_platform_message_only_decides_once",
            },
        )

    def test_all_golden_conversations_satisfy_required_and_forbidden_text(self):
        results = [
            evaluate_case(case, self.orchestrator)
            for case in self.cases[:-1]
        ]

        failures = [result for result in results if not result["passed"]]
        self.assertEqual(failures, [])
        self.assertNotIn("好的", self.planner.calls)

    def test_same_message_id_only_produces_one_decision(self):
        case = self.cases[-1]
        state = case["state"]
        dedupe_key = build_dedupe_key(
            state["message_id"],
            state["chat_id"],
            "buyer-1",
            state["item_id"],
            123456,
            case["message"],
        )
        results = []
        for _ in range(2):
            if self.repository.claim_message(dedupe_key, state["chat_id"]):
                results.append(evaluate_case(case, self.orchestrator))

        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["passed"])


if __name__ == "__main__":
    unittest.main()
