import unittest
from types import SimpleNamespace

from loguru import logger

from XianyuAgent import BaseAgent, PriceAgent, TechAgent

logger.disable("XianyuAgent")


class FakeCompletions:
    def __init__(self, response=None, error=None):
        self.response = response
        self.error = error
        self.last_kwargs = None

    def create(self, **kwargs):
        self.last_kwargs = kwargs
        if self.error:
            raise self.error
        return self.response


class FakeClient:
    def __init__(self, response=None, error=None):
        self.completions = FakeCompletions(response=response, error=error)
        self.chat = SimpleNamespace(completions=self.completions)


def openai_like_response(content):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content))]
    )


class LLMResponseParsingTest(unittest.TestCase):
    def test_base_agent_accepts_plain_string_response(self):
        agent = BaseAgent(FakeClient(response="可以的"), "", lambda text: text)

        reply = agent.generate("hi", "商品", "")

        self.assertEqual(reply, "可以的")

    def test_price_agent_accepts_plain_string_response(self):
        agent = PriceAgent(FakeClient(response="最低 99"), "", lambda text: text)

        reply = agent.generate("能便宜吗", "商品", "", bargain_count=0)

        self.assertEqual(reply, "最低 99")

    def test_tech_agent_accepts_plain_string_response(self):
        agent = TechAgent(FakeClient(response="支持的"), "", lambda text: text)

        reply = agent.generate("支持连接吗", "商品", "", bargain_count=0)

        self.assertEqual(reply, "支持的")

    def test_openai_like_response_still_works(self):
        agent = BaseAgent(FakeClient(response=openai_like_response("对象回复")), "", lambda text: text)

        reply = agent.generate("hi", "商品", "")

        self.assertEqual(reply, "对象回复")

    def test_extracts_json_content_after_provider_ping_prefix(self):
        provider_response = (
            ': PING\n\n'
            '{"id":"chatcmpl-test","object":"chat.completion","choices":['
            '{"index":0,"message":{"role":"assistant","content":"只发给客户这句"},'
            '"finish_reason":"stop"}]}'
        )
        agent = BaseAgent(FakeClient(response=provider_response), "", lambda text: text)

        reply = agent.generate("hi", "商品", "")

        self.assertEqual(reply, "只发给客户这句")

    def test_llm_error_returns_fallback_instead_of_raising(self):
        agent = BaseAgent(FakeClient(error=RuntimeError("blocked")), "", lambda text: text)

        reply = agent.generate("hi", "商品", "")

        self.assertEqual(reply, "我看下，稍后回复你")

    def test_polishes_awkward_honorific_after_modal_particle(self):
        agent = BaseAgent(FakeClient(response="150 出不了哦您，166 给您吧，含纸质书包邮。"), "", lambda text: text)

        reply = agent.generate("150可以吗", "商品", "")

        self.assertEqual(reply, "150 出不了哦，166 给您吧，含纸质书包邮。")

    def test_polishes_multiple_modal_particle_honorifics(self):
        agent = BaseAgent(FakeClient(response="可以呀您，稍等呢您。"), "", lambda text: text)

        reply = agent.generate("hi", "商品", "")

        self.assertEqual(reply, "可以呀，稍等呢。")

    def test_polishes_awkward_honorific_after_confirmation_phrase(self):
        agent = BaseAgent(FakeClient(response="是的您，火箭班也是这个价159。"), "", lambda text: text)

        reply = agent.generate("火箭班也是159吗", "商品", "")

        self.assertEqual(reply, "是的，火箭班也是这个价159。")


if __name__ == "__main__":
    unittest.main()
