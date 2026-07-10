import os
import sqlite3
import tempfile
import time
import unittest

from course_knowledge import CourseKnowledgeIndex


class CourseKnowledgeIndexTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.md_path = os.path.join(self.tmpdir.name, "course_knowledge.md")
        self.db_path = os.path.join(self.tmpdir.name, "course_knowledge_index.db")
        with open(self.md_path, "w", encoding="utf-8") as f:
            f.write(
                "# 课程知识库\n\n"
                "## 全局规则\n"
                "- 内部成本只给卖家参考，禁止直接告诉客户。\n"
                "- 没写试看时，不要承诺有试看。\n\n"
                "## 拾伍课程清单\n\n"
                "- 原始名称：26暑秋拾伍机构京城名师思维培优录播4年级课程➕6本书（浅奥）+电子资料\n"
                "  - 关键词：拾伍, 思维, 四年级, 4年级, 浅奥, 暑秋, 京城名师, 培优录播\n"
                "  - 包含：课程, 6本书, 电子资料\n"
                "  - 内部成本：90\n"
                "  - 对客报价：需确认\n"
                "  - 试看：不确定\n"
                "  - 推荐回复：好的，浅奥我确认下，有试看就发您。\n\n"
                "- 原始名称：26暑秋拾伍英语（5升6）贯通45讲A级课程➕书本+电子资料\n"
                "  - 关键词：拾伍, 英语, 5升6, A级, 贯通45讲, 暑秋\n"
                "  - 内部成本：300\n"
            )

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_builds_sqlite_fts_index_and_searches_relevant_blocks(self):
        index = CourseKnowledgeIndex(self.md_path, self.db_path)

        result = index.search("四年级 浅奥 试看", limit=2)

        self.assertIn("【课程知识库参考】", result)
        self.assertIn("内部成本只给卖家参考，禁止直接告诉客户", result)
        self.assertIn("京城名师思维培优录播4年级", result)
        self.assertIn("推荐回复：好的，浅奥我确认下，有试看就发您。", result)
        self.assertNotIn("英语（5升6）", result)

        conn = sqlite3.connect(self.db_path)
        try:
            tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table','virtual table')")}
        finally:
            conn.close()
        self.assertIn("course_knowledge_fts", tables)
        self.assertIn("course_knowledge_meta", tables)

    def test_rebuilds_index_when_markdown_changes(self):
        index = CourseKnowledgeIndex(self.md_path, self.db_path)
        first = index.search("三年级 拔尖", limit=2)
        self.assertEqual(first, "")

        time.sleep(0.01)
        with open(self.md_path, "a", encoding="utf-8") as f:
            f.write(
                "\n- 原始名称：2026寒春拾伍思维拔尖创新A级3年级课程➕6本书（纯奥）+电子资料\n"
                "  - 关键词：拾伍, 思维, 三年级, 3年级, 拔尖创新, A级, 纯奥, 寒春\n"
                "  - 内部成本：120\n"
            )

        second = index.search("三年级 拔尖", limit=2)

        self.assertIn("拔尖创新A级3年级", second)

    def test_returns_empty_when_markdown_missing(self):
        index = CourseKnowledgeIndex(os.path.join(self.tmpdir.name, "missing.md"), self.db_path)

        self.assertEqual(index.search("四年级 浅奥", limit=2), "")


if __name__ == "__main__":
    unittest.main()
