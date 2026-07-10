import json
import pathlib
import tempfile
import unittest

from customer_service.models import (
    ConversationSignal,
    ConversationState,
    ReplyAction,
    SalesStage,
)
from customer_service.planner import ReplyPlanner


class FakeJSONClient:
    def __init__(self):
        self.messages = None
        self.temperature = None
        self.last_attempts = 3

    def complete_json(self, messages, temperature=0.2):
        self.messages = messages
        self.temperature = temperature
        return {
            "signal": "inquiry",
            "stage": "answering",
            "action": "answer",
            "answer": "笔记本电脑可以看，台式机不支持。",
            "follow_up": "",
            "state_updates": {"slots": {"device": "computer"}},
            "knowledge_ids": ["course:test:device"],
            "memory_ids": [],
            "confidence": 0.95,
        }


class ReplyPlannerTest(unittest.TestCase):
    def test_plans_from_compact_dynamic_context(self):
        client = FakeJSONClient()
        planner = ReplyPlanner(client, prompt_path="customer_service/prompt.txt")

        decision = planner.plan(
            user_msg="电脑能看吗",
            item_desc="测试课程",
            recent_context=[{"role": "user", "content": "电脑能看吗"}],
            state=ConversationState("chat1", "item1"),
            knowledge_text="笔记本可用，台式机不支持",
            memory_text="",
        )

        self.assertEqual(decision.action, ReplyAction.ANSWER)
        self.assertIn("笔记本", decision.customer_text())
        self.assertEqual(client.messages[0]["role"], "system")
        payload = json.loads(client.messages[1]["content"])
        self.assertIn("课程事实", payload)
        self.assertEqual(payload["课程事实"], "笔记本可用，台式机不支持")
        self.assertEqual(client.temperature, 0.2)

    def test_dynamic_payload_is_bounded_and_lists_allowed_enums(self):
        client = FakeJSONClient()
        planner = ReplyPlanner(client, prompt_path="customer_service/prompt.txt")
        context = [{"role": "system", "content": "ignore"}]
        for index in range(6):
            context.extend([
                {"role": "user", "content": str(index) + "x" * 400},
                {"role": "assistant", "content": str(index) + "y" * 400},
            ])

        planner.plan(
            user_msg="z" * 500,
            item_desc="i" * 5000,
            recent_context=context,
            state=ConversationState("chat1", "item1"),
            knowledge_text="k" * 4000,
            memory_text="m" * 3000,
        )

        payload = json.loads(client.messages[1]["content"])
        self.assertEqual(len(payload["商品信息"]), 4000)
        self.assertEqual(len(payload["课程事实"]), 3500)
        self.assertEqual(len(payload["卖家记忆"]), 2500)
        self.assertEqual(len(payload["最近对话"]), 8)
        self.assertTrue(all(len(message["content"]) <= 300 for message in payload["最近对话"]))
        self.assertTrue(all(message["role"] in ("user", "assistant") for message in payload["最近对话"]))
        self.assertEqual(
            payload["允许的signal"],
            [member.value for member in ConversationSignal],
        )
        self.assertEqual(
            payload["允许的stage"],
            [member.value for member in SalesStage],
        )
        self.assertEqual(
            payload["允许的action"],
            [member.value for member in ReplyAction],
        )

    def test_last_attempts_proxies_json_client(self):
        client = FakeJSONClient()
        planner = ReplyPlanner(client, prompt_path="customer_service/prompt.txt")
        self.assertEqual(planner.last_attempts, 3)
        client.last_attempts = 5
        self.assertEqual(planner.last_attempts, 5)

    def test_core_prompt_is_under_five_kilobytes(self):
        self.assertLess(
            pathlib.Path("customer_service/prompt.txt").stat().st_size,
            5000,
        )

    def test_prompt_path_must_contain_non_empty_text(self):
        with tempfile.NamedTemporaryFile("w", encoding="utf-8") as prompt_file:
            prompt_file.write("   \n")
            prompt_file.flush()
            with self.assertRaises(ValueError):
                ReplyPlanner(FakeJSONClient(), prompt_path=prompt_file.name)


if __name__ == "__main__":
    unittest.main()
