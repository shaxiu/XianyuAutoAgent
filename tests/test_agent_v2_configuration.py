import dataclasses
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from customer_service.factory import AgentV2Config, create_agent_v2_components


class AgentV2ConfigurationTest(unittest.TestCase):
    def test_defaults_are_safe_and_do_not_read_real_dotenv(self):
        config = AgentV2Config.from_env({})

        self.assertFalse(config.enabled)
        self.assertEqual(config.chat_db_path, "data/chat_history.db")
        self.assertEqual(config.model_timeout_seconds, 20)
        self.assertEqual(config.model_max_retries, 2)
        self.assertEqual(config.memory_auto_activate_confidence, 0.85)
        self.assertEqual(config.memory_learning_quiet_seconds, 5)
        self.assertEqual(config.memory_admin_host, "127.0.0.1")
        self.assertEqual(config.memory_admin_port, 8765)
        self.assertEqual(config.memory_admin_token, "")
        self.assertEqual(config.course_knowledge_dir, "data/knowledge")

    def test_config_is_immutable_and_parses_explicit_values(self):
        config = AgentV2Config.from_env({
            "AGENT_V2_ENABLED": "true",
            "CHAT_DB_PATH": "/tmp/chat.db",
            "MODEL_TIMEOUT_SECONDS": "7",
            "MODEL_MAX_RETRIES": "1",
            "MEMORY_AUTO_ACTIVATE_CONFIDENCE": "0.91",
            "MEMORY_LEARNING_QUIET_SECONDS": "8",
            "MEMORY_ADMIN_HOST": "localhost",
            "MEMORY_ADMIN_PORT": "9000",
            "MEMORY_ADMIN_TOKEN": "secret",
            "COURSE_KNOWLEDGE_DIR": "/tmp/knowledge",
        })

        self.assertTrue(config.enabled)
        self.assertEqual(config.model_timeout_seconds, 7)
        self.assertEqual(config.memory_admin_port, 9000)
        with self.assertRaises(dataclasses.FrozenInstanceError):
            config.enabled = False

    def test_factory_uses_passed_config_instead_of_reparsing_environment(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            knowledge_dir = Path(tmpdir) / "knowledge"
            (knowledge_dir / "courses").mkdir(parents=True)
            config = AgentV2Config.from_env({
                "CHAT_DB_PATH": str(Path(tmpdir) / "chat.db"),
                "MODEL_TIMEOUT_SECONDS": "6",
                "MODEL_MAX_RETRIES": "1",
                "MEMORY_AUTO_ACTIVATE_CONFIDENCE": "0.92",
                "MEMORY_LEARNING_QUIET_SECONDS": "11",
                "COURSE_KNOWLEDGE_DIR": str(knowledge_dir),
            })
            with patch.dict(os.environ, {
                "MODEL_TIMEOUT_SECONDS": "99",
                "MODEL_MAX_RETRIES": "9",
            }, clear=False):
                components = create_agent_v2_components(
                    object(),
                    config=config,
                )

        planner_client = components.orchestrator.planner.json_client
        self.assertEqual(planner_client.timeout_seconds, 6)
        self.assertEqual(planner_client.max_retries, 1)
        self.assertEqual(components.manual_learning_queue.quiet_seconds, 11)
        self.assertEqual(
            components.memory_distiller.auto_activate_confidence,
            0.92,
        )

    def test_invalid_numeric_configuration_is_rejected(self):
        with self.assertRaises(ValueError):
            AgentV2Config.from_env({"MODEL_TIMEOUT_SECONDS": "0"})
        with self.assertRaises(ValueError):
            AgentV2Config.from_env({
                "MEMORY_AUTO_ACTIVATE_CONFIDENCE": "1.2"
            })

    def test_container_includes_v2_runtime_assets(self):
        dockerfile = Path("Dockerfile").read_text(encoding="utf-8")
        dockerignore = Path(".dockerignore").read_text(encoding="utf-8")

        for instruction in (
            "COPY customer_service/ customer_service/",
            "COPY prompts/ prompts/",
            "COPY templates/ templates/",
            "COPY static/ static/",
            "COPY data/knowledge/ data/knowledge/",
        ):
            self.assertIn(instruction, dockerfile)
        self.assertNotIn("COPY prompts/classify_prompt_example.txt", dockerfile)
        self.assertIn("data/*", dockerignore)
        self.assertIn("!data/knowledge/**", dockerignore)
        self.assertIn("!prompts/*.txt", dockerignore)

    def test_compose_builds_this_checkout_instead_of_upstream_image(self):
        compose = Path("docker-compose.yml").read_text(encoding="utf-8")

        self.assertNotIn("\x00", compose)
        self.assertIn("build: .", compose)
        self.assertIn("image: monsterqiu/xianyu-auto-agent:agent-v2", compose)
        self.assertNotIn("shaxiu/", compose)


if __name__ == "__main__":
    unittest.main()
