import os
import tempfile
import unittest
import warnings

from loguru import logger

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL.*")
from main import XianyuLive

logger.disable("main")


class CourseKnowledgeMarkdownTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.knowledge_path = os.path.join(self.tmpdir.name, "course_knowledge.md")
        with open(self.knowledge_path, "w", encoding="utf-8") as f:
            f.write(
                """# 课程知识库\n\n"
                "## 全局规则\n"
                "- 内部成本只给卖家参考，禁止直接告诉客户。\n"
                "- 没写试看时，不要承诺有试看。\n\n"
                "## 拾伍课程清单\n\n"
                "### 26暑秋拾伍机构京城名师思维培优录播4年级课程\n"
                "- 原始名称：26暑秋拾伍机构京城名师思维培优录播4年级课程➕6本书（浅奥）+电子资料\n"
                "- 关键词：拾伍, 思维, 四年级, 4年级, 浅奥, 暑秋, 京城名师, 培优录播\n"
                "- 包含：课程, 6本书, 电子资料\n"
                "- 内部成本：90\n"
                "- 对客报价：需确认\n"
                "- 试看：不确定\n"
                "- 推荐回复：好的，浅奥我确认下，有试看就发您。\n\n"
                "### 26暑秋拾伍思维拔尖创新A级4年级课程\n"
                "- 原始名称：26暑秋拾伍思维拔尖创新A级4年级课程➕6本书（纯奥）+电子资料\n"
                "- 关键词：拾伍, 思维, 四年级, 4年级, A级, 拔尖创新, 纯奥, 暑秋\n"
                "- 包含：课程, 6本书, 电子资料\n"
                "- 内部成本：价格单独问我\n"
                "- 对客报价：需人工确认\n"
                "- 备注：不要纸质书无电子书，书本成本减50\n\n"
                "### 26暑秋拾伍英语5升6贯通45讲A级\n"
                "- 原始名称：26暑秋拾伍英语（5升6）贯通45讲A级课程➕书本+电子资料\n"
                "- 关键词：拾伍, 英语, 5升6, A级, 贯通45讲, 暑秋\n"
                "- 内部成本：300\n"
                """
            )
        self.live = XianyuLive.__new__(XianyuLive)
        self.live.course_knowledge_path = self.knowledge_path
        self.live.course_knowledge_max_blocks = 3

    def tearDown(self):
        self.tmpdir.cleanup()

    def test_extracts_relevant_course_blocks_from_md(self):
        result = self.live.get_course_knowledge_snippets(
            item_description="拾伍 四年级 思维 课程",
            current_question="浅奥能不能试看",
            context_text="assistant: 您是想看浅奥还是拔尖？\nuser: 浅奥",
        )

        self.assertIn("【课程知识库参考】", result)
        self.assertIn("京城名师思维培优录播4年级", result)
        self.assertIn("推荐回复：好的，浅奥我确认下，有试看就发您。", result)
        self.assertNotIn("英语（5升6）", result)
        self.assertIn("内部成本只给卖家参考，禁止直接告诉客户", result)

    def test_appends_course_knowledge_to_item_description(self):
        enriched = self.live.append_course_knowledge_to_description(
            item_description="当前商品的信息如下：拾伍四年级浅奥",
            current_question="有试看吗",
            context_text="user: 浅奥",
        )

        self.assertIn("当前商品的信息如下", enriched)
        self.assertIn("【课程知识库参考】", enriched)
        self.assertIn("试看：不确定", enriched)

    def test_returns_original_description_when_md_missing(self):
        self.live.course_knowledge_path = os.path.join(self.tmpdir.name, "missing.md")

        enriched = self.live.append_course_knowledge_to_description(
            item_description="当前商品的信息如下：{}",
            current_question="有四年级吗",
            context_text="",
        )

        self.assertEqual(enriched, "当前商品的信息如下：{}")


if __name__ == "__main__":
    unittest.main()
