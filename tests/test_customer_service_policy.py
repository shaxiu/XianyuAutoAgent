import unittest
from datetime import datetime, timedelta

from customer_service.models import (
    ConversationSignal,
    ConversationState,
    ReplyAction,
    SalesStage,
)
from customer_service.policy import (
    build_fast_decision,
    cta_allowed,
    detect_local_signal,
    fallback_decision,
    is_repeated_reply,
)


class CustomerServicePolicyTest(unittest.TestCase):
    def test_acknowledgement_uses_short_closing_reply(self):
        signal = detect_local_signal(" 好的。 ")
        decision = build_fast_decision(signal, ConversationState("chat1", "item1"))

        self.assertEqual(signal, ConversationSignal.ACKNOWLEDGEMENT)
        self.assertEqual(decision.action, ReplyAction.CLOSE_CONVERSATION)
        self.assertEqual(decision.stage, SalesStage.CLOSED)
        self.assertEqual(decision.customer_text(), "好的，有需要随时联系哦。")

    def test_expensive_message_is_hesitation_not_acknowledgement(self):
        self.assertEqual(
            detect_local_signal("有点贵，我再考虑下"),
            ConversationSignal.HESITATION,
        )

    def test_purchase_intent_is_detected_locally(self):
        self.assertEqual(
            detect_local_signal("可以拍吗，我要这个"),
            ConversationSignal.PURCHASE_INTENT,
        )

    def test_aftersale_is_used_when_no_more_specific_signal_matches(self):
        self.assertEqual(
            detect_local_signal("登不上", after_sale=True),
            ConversationSignal.AFTERSALE,
        )
        self.assertEqual(
            detect_local_signal("好的", after_sale=True),
            ConversationSignal.ACKNOWLEDGEMENT,
        )

    def test_hesitation_fallback_asks_for_concern(self):
        decision = fallback_decision(
            ConversationSignal.HESITATION,
            ConversationState("chat1", "item1"),
        )

        self.assertEqual(decision.action, ReplyAction.ASK_OBJECTION)
        self.assertEqual(decision.stage, SalesStage.CONSIDERING)
        self.assertIn("主要顾虑哪方面", decision.customer_text())

    def test_purchase_fallback_only_asks_for_missing_selection(self):
        state = ConversationState(
            "chat1",
            "item1",
            slots={"grade": "四年级"},
        )

        decision = fallback_decision(ConversationSignal.PURCHASE_INTENT, state)

        self.assertEqual(decision.action, ReplyAction.ASK_MISSING_INFORMATION)
        self.assertIn("班型", decision.customer_text())
        self.assertNotIn("年级和班型", decision.customer_text())

    def test_purchase_fallback_gives_instruction_when_selection_is_known(self):
        state = ConversationState(
            "chat1",
            "item1",
            slots={"grade": "四年级", "class_type": "浅奥"},
        )

        decision = fallback_decision(ConversationSignal.PURCHASE_INTENT, state)

        self.assertEqual(decision.action, ReplyAction.PURCHASE_INSTRUCTION)
        self.assertIn("当前商品页拍下", decision.customer_text())

    def test_soft_cta_has_five_minute_cooldown(self):
        now = datetime(2026, 7, 10, 12, 0, 0)
        state = ConversationState("chat1", "item1")
        state.last_cta_at = (now - timedelta(seconds=120)).isoformat()
        self.assertFalse(cta_allowed(state, now=now, cooldown_seconds=300))

        state.last_cta_at = (now - timedelta(seconds=301)).isoformat()
        self.assertTrue(cta_allowed(state, now=now, cooldown_seconds=300))

    def test_cta_is_allowed_without_previous_timestamp(self):
        self.assertTrue(cta_allowed(ConversationState("chat1", "item1")))

    def test_detects_repeated_assistant_reply(self):
        context = [
            {"role": "user", "content": "有群吗"},
            {"role": "assistant", "content": "这套主要是自己学习，书里有解析。"},
        ]

        self.assertTrue(
            is_repeated_reply("这套主要是自己学习，书里有解析。", context)
        )
        self.assertFalse(is_repeated_reply("群和老师暂时没有写明。", context))


if __name__ == "__main__":
    unittest.main()
