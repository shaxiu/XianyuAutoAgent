import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import memory_admin
from customer_service.admin import create_memory_admin_app, validate_admin_bind
from customer_service.memory_models import AgentMemory
from customer_service.memory_repository import MemoryRepository


def make_memory(name, **overrides):
    payload = {
        "course_key": "course-a",
        "item_id": "item1",
        "source_chat_id": "chat-secret-full-id-{}".format(name),
        "source_customer_messages": ["有解析吗"],
        "source_seller_reply": "书里有详细解析",
        "question_type": "materials",
        "memory_kind": "fact",
        "facts": {"book_has_explanations": True},
        "unknowns": [],
        "conditions": {},
        "strategy": "先回答已知事实",
        "reference_reply": "{}：书里有详细解析。".format(name),
        "scope": "course",
        "volatility": "stable",
        "status": "active",
        "confidence": 0.96,
    }
    payload.update(overrides)
    return AgentMemory(**payload)


class MemoryAdminTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "chat.db")
        self.repository = MemoryRepository(self.db_path)
        self.active_id = self.repository.insert_memory(make_memory("生效"))
        self.disabled_id = self.repository.insert_memory(make_memory(
            "停用",
            status="disabled",
            reference_reply="停用记忆不应出现",
        ))
        self.app = create_memory_admin_app(self.repository)
        self.app.config.update(TESTING=True)
        self.client = self.app.test_client()

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_active_filter_hides_disabled_memory_and_full_chat_id(self):
        response = self.client.get("/memories?status=active")

        self.assertEqual(response.status_code, 200)
        html = response.get_data(as_text=True)
        self.assertIn("生效：书里有详细解析", html)
        self.assertNotIn("停用记忆不应出现", html)
        self.assertNotIn("chat-secret-full-id", html)
        self.assertIn("memories.css", html)

    def test_search_and_detail_show_memory_without_exposing_full_chat_id(self):
        response = self.client.get("/memories?q=生效")
        self.assertEqual(response.status_code, 200)
        self.assertIn("生效：书里有详细解析", response.get_data(as_text=True))

        detail = self.client.get("/memories/{}".format(self.active_id))
        html = detail.get_data(as_text=True)
        self.assertEqual(detail.status_code, 200)
        self.assertIn("有解析吗", html)
        self.assertNotIn("chat-secret-full-id-生效", html)

    def test_edit_reference_reply_and_change_status(self):
        response = self.client.post(
            "/memories/{}/edit".format(self.active_id),
            data={
                "reference_reply": "纸质书内有完整解析。",
                "strategy": "先直接回答资料事实",
                "facts": '{"book_has_explanations": true}',
                "unknowns": "[]",
                "conditions": "{}",
                "scope": "course",
                "volatility": "stable",
                "expires_at": "",
            },
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(
            self.repository.get_memory(self.active_id).reference_reply,
            "纸质书内有完整解析。",
        )

        response = self.client.post(
            "/memories/{}/status".format(self.active_id),
            data={"status": "disabled"},
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(
            self.repository.get_memory(self.active_id).status,
            "disabled",
        )

    def test_invalid_status_and_missing_memory_return_errors(self):
        response = self.client.post(
            "/memories/{}/status".format(self.active_id),
            data={"status": "unknown"},
        )
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.client.get("/memories/99999").status_code, 404)

    def test_delete_removes_memory_and_fts_row(self):
        response = self.client.post(
            "/memories/{}/delete".format(self.disabled_id)
        )

        self.assertEqual(response.status_code, 303)
        self.assertIsNone(self.repository.get_memory(self.disabled_id))
        self.assertEqual(
            self.repository.list_memories(query="停用记忆"),
            [],
        )

    def test_merge_moves_sources_and_usage_to_target(self):
        target_id = self.repository.insert_memory(make_memory(
            "目标",
            source_customer_messages=["第一问"],
            source_seller_reply="第一答",
        ))
        source_id = self.repository.insert_memory(make_memory(
            "来源",
            source_customer_messages=["第二问"],
            source_seller_reply="第二答",
        ))
        self.repository.record_usage([target_id], "chat-a", None)
        self.repository.record_usage([source_id], "chat-b", None)

        response = self.client.post(
            "/memories/{}/merge".format(source_id),
            data={"target_id": str(target_id)},
        )

        self.assertEqual(response.status_code, 303)
        target = self.repository.get_memory(target_id)
        self.assertIsNone(self.repository.get_memory(source_id))
        self.assertEqual(target.usage_count, 2)
        self.assertEqual(target.source_customer_messages, ["第一问", "第二问"])
        self.assertIn("第一答", target.source_seller_reply)
        self.assertIn("第二答", target.source_seller_reply)
        usage_ids = [
            row["memory_id"]
            for row in self.repository.list_memory_usage(target_id)
        ]
        self.assertEqual(usage_ids, [target_id, target_id])

    def test_merge_rejects_different_course_or_question_type(self):
        source_id = self.repository.insert_memory(make_memory(
            "其他课程",
            course_key="course-b",
        ))

        response = self.client.post(
            "/memories/{}/merge".format(source_id),
            data={"target_id": str(self.active_id)},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIsNotNone(self.repository.get_memory(source_id))

    def test_token_protection_and_non_loopback_validation(self):
        with self.assertRaises(ValueError):
            validate_admin_bind("0.0.0.0", "")
        validate_admin_bind("0.0.0.0", "secret")
        validate_admin_bind("127.0.0.1", "")

        protected = create_memory_admin_app(self.repository, token="secret")
        protected.config.update(TESTING=True)
        client = protected.test_client()
        self.assertEqual(client.get("/memories").status_code, 401)
        self.assertEqual(
            client.get("/memories?token=secret").status_code,
            200,
        )
        self.assertEqual(
            client.get(
                "/memories",
                headers={"Authorization": "Bearer secret"},
            ).status_code,
            200,
        )
        static_response = client.get("/static/memories.css")
        self.assertEqual(static_response.status_code, 200)
        static_response.close()

    def test_runtime_config_loads_dotenv_file(self):
        env_path = Path(self.tmpdir.name) / ".env"
        configured_db = Path(self.tmpdir.name) / "configured.db"
        env_path.write_text(
            "AGENT_V2_ENABLED=True\n"
            "CHAT_DB_PATH={}\n"
            "MEMORY_ADMIN_PORT=9876\n".format(configured_db),
            encoding="utf-8",
        )

        with patch.dict(os.environ, {}, clear=True):
            config = memory_admin.load_runtime_config(str(env_path))

        self.assertTrue(config.enabled)
        self.assertEqual(config.chat_db_path, str(configured_db))
        self.assertEqual(config.memory_admin_port, 9876)


if __name__ == "__main__":
    unittest.main()
