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


if __name__ == "__main__":
    unittest.main()
