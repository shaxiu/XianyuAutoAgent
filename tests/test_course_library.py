import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from customer_service.course_library import CourseLibrary
from customer_service.factory import CombinedEvidenceProvider
from customer_service.models import ConversationState, ReplyDecision, ReplyRequest
from customer_service.orchestrator import CustomerServiceOrchestrator
from customer_service.repository import CustomerServiceRepository


COURSE_QIANAO = """---
course_key: shiwu-math-qianao-4
name: 拾伍思维四年级浅奥
aliases:
  - 4年级浅奥
item_ids:
  - item-4
subject: 数学
grade: 四年级
updated_at: 2026-07-10
---

## 课程定位
主要用于自主学习。

## 资料与纸质书
书内有详细解析。
"""


COURSE_BAJIAN = """---
course_key: shiwu-math-bajian-4
name: 拾伍思维四年级拔尖
aliases:
  - 拾伍四拔
item_ids:
  - item-5
subject: 数学
grade: 四年级
updated_at: 2026-07-10
---

## 课程定位
用于拔尖拓展学习。

## 资料与纸质书
仅提供电子讲义。
"""


class FakeFallbackIndex:
    def __init__(self):
        self.calls = []

    def search(self, query, limit=5):
        self.calls.append((query, limit))
        return "旧版课程知识命中"


class CourseLibraryTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.knowledge_dir = Path(self.tmpdir.name) / "knowledge"
        self.courses_dir = self.knowledge_dir / "courses"
        self.courses_dir.mkdir(parents=True)
        (self.knowledge_dir / "global_rules.md").write_text(
            "## 全局规则\n未写明的资料不得承诺。",
            encoding="utf-8",
        )
        (self.courses_dir / "qianao.md").write_text(
            COURSE_QIANAO,
            encoding="utf-8",
        )
        (self.courses_dir / "bajian.md").write_text(
            COURSE_BAJIAN,
            encoding="utf-8",
        )
        self.db_path = str(Path(self.tmpdir.name) / "chat.db")
        self.fallback = FakeFallbackIndex()
        self.library = CourseLibrary(
            knowledge_dir=str(self.knowledge_dir),
            db_path=self.db_path,
            fallback_index=self.fallback,
        )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_item_id_exact_mapping_has_highest_priority(self):
        resolved = self.library.resolve(
            item_id="item-4",
            item_desc="商品描述里误写了拔尖",
            query="拔尖怎么样",
        )
        self.assertEqual(resolved, "shiwu-math-qianao-4")

    def test_alias_and_grade_subject_class_type_can_resolve_course(self):
        self.assertEqual(
            self.library.resolve("", "", "想问4年级浅奥"),
            "shiwu-math-qianao-4",
        )
        self.assertEqual(
            self.library.resolve("", "数学课程", "四年级拔尖适合吗"),
            "shiwu-math-bajian-4",
        )
        self.assertIsNone(
            self.library.resolve("", "数学课程", "四年级适合吗")
        )

    def test_search_is_course_scoped_and_includes_global_rules(self):
        result = self.library.search(
            "shiwu-math-qianao-4",
            "书里有解析吗",
        )

        self.assertIn("未写明的资料不得承诺", result.text)
        self.assertIn("书内有详细解析", result.text)
        self.assertNotIn("仅提供电子讲义", result.text)
        self.assertTrue(result.knowledge_ids)
        self.assertTrue(all(
            knowledge_id.startswith("course:shiwu-math-qianao-4:")
            for knowledge_id in result.knowledge_ids
        ))
        with sqlite3.connect(self.db_path) as connection:
            indexed = connection.execute(
                "SELECT COUNT(*) FROM course_sections_fts"
            ).fetchone()[0]
        self.assertEqual(indexed, 4)

    def test_unknown_course_uses_existing_knowledge_index_fallback(self):
        result = self.library.retrieve(
            item_id="unknown-item",
            item_desc="不存在的新课程",
            query="怎么观看",
        )

        self.assertEqual(result.text, "旧版课程知识命中")
        self.assertEqual(result.knowledge_ids, [])
        self.assertIsNone(result.course_key)
        self.assertEqual(
            self.fallback.calls,
            [("不存在的新课程\n怎么观看", 5)],
        )

    def test_combined_provider_resolves_course_before_memory_search(self):
        class FakeMemoryRetriever:
            def __init__(self):
                self.calls = []

            def retrieve(self, **kwargs):
                self.calls.append(kwargs)
                return SimpleNamespace(text="", memory_ids=[])

        memory_retriever = FakeMemoryRetriever()
        provider = CombinedEvidenceProvider(
            memory_retriever,
            course_library=self.library,
        )
        request = ReplyRequest(
            "有解析吗",
            "商品",
            [],
            False,
            "chat1",
            "item-4",
        )

        evidence = provider.search(
            request,
            ConversationState("chat1", "item-4"),
        )

        self.assertEqual(evidence["course_key"], "shiwu-math-qianao-4")
        self.assertEqual(
            memory_retriever.calls[0]["course_key"],
            "shiwu-math-qianao-4",
        )
        self.assertIn("书内有详细解析", evidence["knowledge_text"])

    def test_orchestrator_persists_course_key_returned_by_evidence(self):
        repository = CustomerServiceRepository(self.db_path)

        class Evidence:
            def search(self, request, state):
                return {
                    "knowledge_text": "",
                    "memory_text": "",
                    "knowledge_ids": [],
                    "memory_ids": [],
                    "course_key": "resolved-course",
                }

        class Planner:
            last_attempts = 1

            def plan(self, **kwargs):
                return ReplyDecision.from_dict({
                    "signal": "inquiry",
                    "stage": "answering",
                    "action": "answer",
                    "answer": "有详细解析。",
                    "follow_up": "",
                    "state_updates": {},
                    "knowledge_ids": [],
                    "memory_ids": [],
                    "confidence": 0.9,
                })

        orchestrator = CustomerServiceOrchestrator(
            repository,
            Planner(),
            Evidence(),
        )

        orchestrator.generate(ReplyRequest(
            "有解析吗", "商品", [], False, "chat-course", "item-course"
        ))

        state = repository.load_state("chat-course", "item-course")
        self.assertEqual(state.course_key, "resolved-course")


if __name__ == "__main__":
    unittest.main()
