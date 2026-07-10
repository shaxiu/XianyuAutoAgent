import unittest
from types import SimpleNamespace
from unittest.mock import patch

from customer_service.factory import AgentV2Config
from customer_service.models import ReplyDecision
from XianyuAgent import XianyuReplyBot


class FakeOrchestrator:
    def __init__(self):
        self.requests = []

    def generate(self, request):
        self.requests.append(request)
        return ReplyDecision.from_dict({
            "signal": "hesitation",
            "stage": "considering",
            "action": "ask_objection",
            "answer": "可以的，您主要顾虑哪方面呢？",
            "follow_up": "",
            "state_updates": {},
            "knowledge_ids": [],
            "memory_ids": [],
            "confidence": 1.0,
        })


class FakeAgent:
    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def generate(self, **kwargs):
        self.calls.append(kwargs)
        return self.reply


class FakeRouter:
    def __init__(self, intent):
        self.intent = intent
        self.calls = []

    def detect(self, user_msg, item_desc, context):
        self.calls.append((user_msg, item_desc, context))
        return self.intent


class AgentV2IntegrationTest(unittest.TestCase):
    def test_enabled_v2_does_not_initialize_legacy_prompts_or_agents(self):
        config = AgentV2Config.from_env({"AGENT_V2_ENABLED": "True"})
        components = SimpleNamespace(
            orchestrator=FakeOrchestrator(),
            manual_learning_queue=object(),
            memory_distiller=object(),
        )

        def set_legacy_agents(instance):
            instance.agents = {"classify": object()}

        with (
            patch("XianyuAgent.OpenAI", return_value=object()),
            patch(
                "XianyuAgent.create_agent_v2_components",
                return_value=components,
            ),
            patch.object(
                XianyuReplyBot,
                "_init_system_prompts",
                autospec=True,
            ) as load_prompts,
            patch.object(
                XianyuReplyBot,
                "_init_agents",
                autospec=True,
                side_effect=set_legacy_agents,
            ) as init_agents,
        ):
            bot = XianyuReplyBot(agent_v2_config=config)

        load_prompts.assert_not_called()
        init_agents.assert_not_called()
        self.assertEqual(bot.agents, {})
        self.assertIsNone(bot.router)

    def test_enabled_v2_builds_scoped_request_and_returns_decision_text(self):
        bot = XianyuReplyBot.__new__(XianyuReplyBot)
        bot.agent_v2_enabled = True
        bot.customer_service_orchestrator = FakeOrchestrator()
        bot.last_intent = None
        bot.last_decision = None

        reply = bot.generate_reply(
            "我再考虑一下",
            "四年级课程",
            [{"role": "user", "content": "适合自学吗"}],
            after_sale=True,
            chat_id="chat1",
            item_id="item1",
            course_key="course-a",
        )

        self.assertEqual(reply, "可以的，您主要顾虑哪方面呢？")
        self.assertEqual(bot.last_intent, "hesitation")
        self.assertEqual(bot.last_decision.action.value, "ask_objection")
        self.assertEqual(len(bot.customer_service_orchestrator.requests), 1)
        request = bot.customer_service_orchestrator.requests[0]
        self.assertEqual(request.user_msg, "我再考虑一下")
        self.assertEqual(request.item_desc, "四年级课程")
        self.assertTrue(request.after_sale)
        self.assertEqual(request.chat_id, "chat1")
        self.assertEqual(request.item_id, "item1")
        self.assertEqual(request.course_key, "course-a")

    def test_disabled_v2_keeps_legacy_router_and_agent(self):
        bot = XianyuReplyBot.__new__(XianyuReplyBot)
        bot.agent_v2_enabled = False
        bot.agents = {
            "classify": FakeAgent("classify"),
            "price": FakeAgent("price reply"),
            "tech": FakeAgent("tech reply"),
            "default": FakeAgent("default reply"),
            "aftersale": FakeAgent("aftersale reply"),
        }
        bot.router = FakeRouter("tech")
        bot.last_intent = None

        reply = bot.generate_reply(
            "电脑能看吗",
            "商品",
            [],
            chat_id="chat1",
            item_id="item1",
        )

        self.assertEqual(reply, "tech reply")
        self.assertEqual(bot.last_intent, "tech")
        self.assertEqual(len(bot.agents["tech"].calls), 1)


if __name__ == "__main__":
    unittest.main()
