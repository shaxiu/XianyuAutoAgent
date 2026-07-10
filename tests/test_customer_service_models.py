import json
import unittest

from customer_service.models import (
    ConversationSignal,
    ConversationState,
    ReplyAction,
    ReplyDecision,
    SalesStage,
)


class CustomerServiceModelsTest(unittest.TestCase):
    def test_reply_decision_parses_and_builds_customer_text(self):
        decision = ReplyDecision.from_dict({
            "signal": "hesitation",
            "stage": "considering",
            "action": "ask_objection",
            "answer": "这套书里有详细解析。",
            "follow_up": "您主要顾虑哪方面呢？",
            "state_updates": {"objection": "unknown"},
            "knowledge_ids": ["course:test:materials"],
            "memory_ids": [7],
            "confidence": 0.91,
        })
        self.assertEqual(decision.signal, ConversationSignal.HESITATION)
        self.assertEqual(decision.action, ReplyAction.ASK_OBJECTION)
        self.assertEqual(
            decision.customer_text(),
            "这套书里有详细解析。\n您主要顾虑哪方面呢？",
        )

    def test_reply_decision_rejects_unknown_action(self):
        with self.assertRaises(ValueError):
            ReplyDecision.from_dict({
                "signal": "inquiry",
                "stage": "answering",
                "action": "invent_course",
                "answer": "有的",
                "confidence": 0.5,
            })

    def test_conversation_state_applies_slots_and_stage(self):
        state = ConversationState(chat_id="chat1", item_id="item1")
        state.apply_updates({
            "slots": {"grade": "四年级", "class_type": "浅奥"},
            "objection": "difficulty",
            "stage": "considering",
        })
        self.assertEqual(state.slots["grade"], "四年级")
        self.assertEqual(state.objection, "difficulty")
        self.assertEqual(state.stage, SalesStage.CONSIDERING)

    def test_conversation_state_json_round_trip_preserves_enums_and_containers(self):
        state = ConversationState(
            chat_id="chat1",
            item_id="item1",
            course_key="course-a",
            slots={"grade": "四年级", "preferences": {"pace": "slow"}},
            resolved_questions=["设备"],
            unresolved_questions=["难度"],
            purchase_intent=100,
            stage=SalesStage.MATCHING,
            last_action=ReplyAction.ANSWER,
        )

        payload = json.loads(json.dumps(state.to_dict(), ensure_ascii=False))
        restored = ConversationState.from_dict(payload)

        self.assertEqual(restored.slots, state.slots)
        self.assertEqual(restored.resolved_questions, ["设备"])
        self.assertEqual(restored.unresolved_questions, ["难度"])
        self.assertEqual(restored.stage, SalesStage.MATCHING)
        self.assertEqual(restored.last_action, ReplyAction.ANSWER)

    def test_purchase_intent_requires_integer_within_bounds(self):
        for valid in (0, 100):
            state = ConversationState("chat1", "item1", purchase_intent=valid)
            self.assertEqual(state.purchase_intent, valid)

        for invalid in (-1, 101, 0.5, True, "10"):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    ConversationState("chat1", "item1", purchase_intent=invalid)

    def test_reply_decision_confidence_requires_finite_number_in_bounds(self):
        for valid in (0, 1):
            decision = ReplyDecision.from_dict({
                "signal": "inquiry",
                "stage": "answering",
                "action": "answer",
                "answer": "有详细解析。",
                "confidence": valid,
            })
            self.assertEqual(decision.confidence, valid)

        for invalid in (-0.01, 1.01, 10 ** 1000, True, float("nan")):
            with self.subTest(invalid=invalid):
                with self.assertRaises(ValueError):
                    ReplyDecision.from_dict({
                        "signal": "inquiry",
                        "stage": "answering",
                        "action": "answer",
                        "answer": "有详细解析。",
                        "confidence": invalid,
                    })

    def test_reply_decision_rejects_empty_or_whitespace_only_text(self):
        for answer, follow_up in (("", ""), (" \t", "\n ")):
            with self.subTest(answer=answer, follow_up=follow_up):
                with self.assertRaises(ValueError):
                    ReplyDecision.from_dict({
                        "signal": "inquiry",
                        "stage": "answering",
                        "action": "answer",
                        "answer": answer,
                        "follow_up": follow_up,
                        "confidence": 0.5,
                    })

    def test_customer_text_strips_each_non_empty_part(self):
        decision = ReplyDecision.from_dict({
            "signal": "inquiry",
            "stage": "answering",
            "action": "answer",
            "answer": "  这套书里有详细解析。  ",
            "follow_up": " \t\n ",
            "confidence": 0.5,
        })

        self.assertEqual(decision.customer_text(), "这套书里有详细解析。")

    def test_mutable_defaults_are_isolated_between_instances(self):
        first_state = ConversationState("chat1", "item1")
        second_state = ConversationState("chat2", "item2")
        first_state.slots["grade"] = "四年级"
        first_state.resolved_questions.append("设备")
        self.assertEqual(second_state.slots, {})
        self.assertEqual(second_state.resolved_questions, [])

        first_decision = ReplyDecision(
            ConversationSignal.INQUIRY,
            SalesStage.ANSWERING,
            ReplyAction.ANSWER,
            answer="有解析。",
        )
        second_decision = ReplyDecision(
            ConversationSignal.INQUIRY,
            SalesStage.ANSWERING,
            ReplyAction.ANSWER,
            answer="有资料。",
        )
        first_decision.state_updates["objection"] = "difficulty"
        first_decision.knowledge_ids.append("course:test")
        self.assertEqual(second_decision.state_updates, {})
        self.assertEqual(second_decision.knowledge_ids, [])

    def test_apply_updates_is_atomic_when_stage_is_invalid(self):
        state = ConversationState(
            "chat1",
            "item1",
            slots={"subject": "math"},
            objection="price",
        )

        with self.assertRaises(ValueError):
            state.apply_updates({
                "slots": {"grade": "四年级"},
                "objection": "difficulty",
                "stage": "invented_stage",
            })

        self.assertEqual(state.slots, {"subject": "math"})
        self.assertEqual(state.objection, "price")
        self.assertEqual(state.stage, SalesStage.DISCOVERY)

    def test_serialization_and_parsing_deeply_isolate_mutable_containers(self):
        state = ConversationState(
            "chat1",
            "item1",
            slots={"preferences": {"pace": "slow"}},
            resolved_questions=["设备"],
            unresolved_questions=["难度"],
        )
        state_data = state.to_dict()
        state_data["slots"]["preferences"]["pace"] = "fast"
        state_data["resolved_questions"].append("价格")
        self.assertEqual(state.slots["preferences"]["pace"], "slow")
        self.assertEqual(state.resolved_questions, ["设备"])

        source_state = {
            "chat_id": "chat2",
            "item_id": "item2",
            "slots": {"preferences": {"pace": "slow"}},
            "resolved_questions": ["设备"],
            "unresolved_questions": ["难度"],
        }
        restored = ConversationState.from_dict(source_state)
        source_state["slots"]["preferences"]["pace"] = "fast"
        source_state["unresolved_questions"].append("价格")
        self.assertEqual(restored.slots["preferences"]["pace"], "slow")
        self.assertEqual(restored.unresolved_questions, ["难度"])

        source_decision = {
            "signal": "inquiry",
            "stage": "answering",
            "action": "answer",
            "answer": "有详细解析。",
            "state_updates": {"slots": {"grade": "四年级"}},
            "knowledge_ids": ["course:test"],
            "memory_ids": [7],
            "confidence": 0.9,
        }
        decision = ReplyDecision.from_dict(source_decision)
        source_decision["state_updates"]["slots"]["grade"] = "五年级"
        source_decision["knowledge_ids"].append("course:other")
        source_decision["memory_ids"].append(8)
        self.assertEqual(decision.state_updates, {"slots": {"grade": "四年级"}})
        self.assertEqual(decision.knowledge_ids, ["course:test"])
        self.assertEqual(decision.memory_ids, [7])


if __name__ == "__main__":
    unittest.main()
