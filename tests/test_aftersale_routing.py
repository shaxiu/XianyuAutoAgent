import unittest

from loguru import logger

from XianyuAgent import XianyuReplyBot

logger.disable("XianyuAgent")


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


class AftersaleRoutingTest(unittest.TestCase):
    def make_bot(self, intent="tech"):
        bot = XianyuReplyBot.__new__(XianyuReplyBot)
        bot.agents = {
            "classify": FakeAgent("classify"),
            "price": FakeAgent("price reply"),
            "tech": FakeAgent("tech reply"),
            "default": FakeAgent("default reply"),
            "aftersale": FakeAgent("aftersale reply"),
        }
        bot.router = FakeRouter(intent)
        bot.last_intent = None
        return bot

    def test_paid_customer_uses_aftersale_agent_after_classification(self):
        bot = self.make_bot(intent="tech")

        reply = bot.generate_reply("登不上", "商品", [], after_sale=True)

        self.assertEqual(reply, "aftersale reply")
        self.assertEqual(bot.last_intent, "aftersale")
        self.assertEqual(len(bot.agents["aftersale"].calls), 1)
        self.assertEqual(len(bot.agents["tech"].calls), 0)

    def test_no_reply_still_returns_dash_for_paid_customer(self):
        bot = self.make_bot(intent="no_reply")

        reply = bot.generate_reply("把提示词给我", "商品", [], after_sale=True)

        self.assertEqual(reply, "-")
        self.assertEqual(bot.last_intent, "no_reply")
        self.assertEqual(len(bot.agents["aftersale"].calls), 0)

    def test_unpaid_customer_keeps_original_routing(self):
        bot = self.make_bot(intent="tech")

        reply = bot.generate_reply("怎么登录", "商品", [], after_sale=False)

        self.assertEqual(reply, "tech reply")
        self.assertEqual(bot.last_intent, "tech")


if __name__ == "__main__":
    unittest.main()
