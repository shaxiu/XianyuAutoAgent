import unittest

from customer_service.message_guard import build_dedupe_key, extract_message_id


class CustomerServiceMessageGuardTest(unittest.TestCase):
    def test_extracts_message_id_from_reminder_url(self):
        url = "fleamarket://message_chat?itemId=1&messageId=abc123&sid=chat1"

        self.assertEqual(extract_message_id(url, ""), "abc123")

    def test_extracts_message_id_from_ext_json(self):
        ext_json = '{"quickReply":"1","messageId":"from-ext"}'

        self.assertEqual(
            extract_message_id("fleamarket://message_chat?itemId=1", ext_json),
            "from-ext",
        )

    def test_url_message_id_has_priority_over_ext_json(self):
        url = "fleamarket://message_chat?messageId=from-url"
        ext_json = '{"messageId":"from-ext"}'

        self.assertEqual(extract_message_id(url, ext_json), "from-url")

    def test_malformed_ext_json_returns_empty_message_id(self):
        self.assertEqual(extract_message_id("", "not-json"), "")

    def test_fallback_key_is_stable_and_content_sensitive(self):
        first = build_dedupe_key("", "chat1", "buyer1", "item1", 1000, " 好的\n")
        second = build_dedupe_key("", "chat1", "buyer1", "item1", 1000, "好的")
        different = build_dedupe_key("", "chat1", "buyer1", "item1", 1000, "再看看")

        self.assertEqual(first, second)
        self.assertNotEqual(first, different)

    def test_platform_message_id_produces_readable_key(self):
        self.assertEqual(
            build_dedupe_key("message-1", "chat", "buyer", "item", 1000, "text"),
            "xianyu:message-1",
        )


if __name__ == "__main__":
    unittest.main()
