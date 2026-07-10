import unittest
from types import SimpleNamespace

from customer_service.llm_json import JSONChatClient, ModelCallError


class FakeCompletions:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class JSONChatClientTest(unittest.TestCase):
    def make_client(self, outcomes):
        completions = FakeCompletions(outcomes)
        raw_client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
        sleep_calls = []
        client = JSONChatClient(
            raw_client,
            model="test-model",
            sleep=sleep_calls.append,
        )
        return client, completions, sleep_calls

    def test_extracts_json_from_openai_response(self):
        response = SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content='{"signal":"inquiry"}')
                )
            ]
        )
        client, completions, _ = self.make_client([response])

        result = client.complete_json([{"role": "user", "content": "test"}])

        self.assertEqual(result, {"signal": "inquiry"})
        self.assertEqual(client.last_attempts, 1)
        self.assertEqual(completions.calls[0]["model"], "test-model")

    def test_extracts_json_after_provider_ping_prefix(self):
        client, _, _ = self.make_client([
            ': PING\n\n{"signal":"hesitation","confidence":0.9}'
        ])

        result = client.complete_json([{"role": "user", "content": "test"}])

        self.assertEqual(result["signal"], "hesitation")

    def test_retries_connection_error_then_succeeds(self):
        client, completions, sleep_calls = self.make_client([
            RuntimeError("temporary"),
            '{"signal":"hesitation"}',
        ])

        result = client.complete_json([{"role": "user", "content": "test"}])

        self.assertEqual(result["signal"], "hesitation")
        self.assertEqual(len(completions.calls), 2)
        self.assertEqual(sleep_calls, [1])
        self.assertEqual(client.last_attempts, 2)

    def test_invalid_json_gets_one_repair_request(self):
        client, completions, _ = self.make_client([
            "not-json",
            '{"signal":"inquiry"}',
        ])

        result = client.complete_json([{"role": "user", "content": "test"}])

        self.assertEqual(result, {"signal": "inquiry"})
        self.assertTrue(client.last_repair_attempted)
        self.assertEqual(client.last_attempts, 2)
        repair_message = completions.calls[1]["messages"][-1]["content"]
        self.assertIn("只返回一个合法 JSON 对象", repair_message)

    def test_invalid_repair_raises_model_call_error(self):
        client, _, _ = self.make_client(["not-json", "still-not-json"])

        with self.assertRaises(ModelCallError):
            client.complete_json([{"role": "user", "content": "test"}])

        self.assertEqual(client.last_attempts, 2)

    def test_raises_after_all_network_attempts_fail(self):
        client, completions, sleep_calls = self.make_client([
            RuntimeError("a"),
            RuntimeError("b"),
            RuntimeError("c"),
        ])

        with self.assertRaises(ModelCallError):
            client.complete_json([{"role": "user", "content": "test"}])

        self.assertEqual(len(completions.calls), 3)
        self.assertEqual(sleep_calls, [1, 2])
        self.assertEqual(client.last_attempts, 3)

    def test_provider_error_string_is_not_returned_as_json(self):
        client, _, _ = self.make_client([
            "Your request was blocked",
            "Your request was blocked",
            "Your request was blocked",
        ])

        with self.assertRaises(ModelCallError):
            client.complete_json([{"role": "user", "content": "test"}])


if __name__ == "__main__":
    unittest.main()
