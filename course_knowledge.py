import os
import re
import sqlite3
from typing import List, Tuple

from loguru import logger


class CourseKnowledgeIndex:
    """Markdown 课程知识库的 SQLite FTS 检索索引。"""

    def __init__(self, md_path="data/course_knowledge.md", db_path="data/course_knowledge_index.db"):
        self.md_path = md_path
        self.db_path = db_path

    def search(self, query, limit=5):
        """检索课程知识库，只返回与 query 最相关的少量课程块。"""
        if not self.md_path or not os.path.exists(self.md_path):
            return ""

        self.ensure_index()
        query_terms = self.extract_query_terms(query)
        if not query_terms:
            return ""

        blocks = self._search_fts(query_terms, limit=max(limit * 4, limit))
        if not blocks:
            blocks = self._search_like(query_terms, limit=max(limit * 4, limit))

        scored = []
        for block in blocks:
            score = self.score_block(block, query_terms)
            if score > 0:
                scored.append((score, block))

        scored.sort(key=lambda item: item[0], reverse=True)
        selected = []
        seen = set()
        for _, block in scored:
            fingerprint = block.strip()
            if fingerprint in seen:
                continue
            selected.append(block)
            seen.add(fingerprint)
            if len(selected) >= limit:
                break

        if not selected:
            return ""

        global_rules = self._get_global_rules()
        lines = [
            "【课程知识库参考】",
            "以下内容来自卖家维护的课程MD，并通过本地SQLite FTS检索得到，只参考匹配片段。",
            "注意：内部成本只给卖家判断底线，禁止直接告诉客户；没有明确对客报价时要说“价格我帮您确认下”。",
        ]
        if global_rules:
            lines.append(global_rules)
        lines.extend(selected)
        return "\n\n".join(line.strip() for line in lines if line and line.strip())

    def ensure_index(self):
        """如果 Markdown 新增或改动，自动重建 FTS 索引。"""
        signature = self._md_signature()
        if not signature:
            return

        self._ensure_db_dir()
        conn = sqlite3.connect(self.db_path)
        try:
            self._init_schema(conn)
            current_signature = self._get_meta(conn, "md_signature")
            if current_signature == signature:
                return

            content = self._read_md()
            global_rules, blocks = self.split_markdown(content)
            self._rebuild(conn, global_rules, blocks, signature)
        finally:
            conn.close()

    def split_markdown(self, content) -> Tuple[str, List[str]]:
        """把 Markdown 拆成全局规则和课程块。"""
        lines = str(content or "").splitlines()
        global_lines = []
        blocks = []
        current_block = []
        in_global_rules = False

        for raw_line in lines:
            comparable = raw_line.strip().lstrip('"').strip()

            if comparable.startswith("## 全局规则") or comparable.startswith("## 报价规则"):
                in_global_rules = True
                continue

            if comparable.startswith("## ") and not (
                comparable.startswith("## 全局规则") or comparable.startswith("## 报价规则")
            ):
                in_global_rules = False

            if in_global_rules:
                global_lines.append(raw_line)

            is_new_block = (
                comparable.startswith("### ")
                or comparable.startswith("- 原始名称：")
                or comparable.startswith("- 原始名称:")
            )
            if is_new_block:
                if current_block:
                    blocks.append("\n".join(current_block).strip())
                current_block = [raw_line]
            elif current_block:
                current_block.append(raw_line)

        if current_block:
            blocks.append("\n".join(current_block).strip())

        return (
            "\n".join(line for line in global_lines if line.strip()).strip(),
            [block for block in blocks if block.strip()],
        )

    def extract_query_terms(self, text):
        """提取课程检索关键词，兼容中文年级、班型、季节等。"""
        raw = str(text or "")
        normalized = self.normalize_text(raw)
        terms = set()

        keyword_groups = [
            ["拾伍", "15", "十五"],
            ["思维", "数学"],
            ["英语"],
            ["语文", "美育"],
            ["物理", "格物"],
            ["浅奥"],
            ["纯奥"],
            ["拔尖"],
            ["拔尖创新"],
            ["贯通"],
            ["培优"],
            ["京城名师"],
            ["录播"],
            ["直播"],
            ["定制班"],
            ["强基"],
            ["竞赛"],
            ["中考"],
            ["校内满分"],
            ["暑秋"],
            ["寒春"],
            ["试看", "试听", "视频", "感受"],
            ["书", "书本", "纸质书", "电子资料", "电子书"],
            ["A级", "A+", "A➕", "A＋"],
            ["S级", "S班"],
        ]

        for group in keyword_groups:
            if any(self.normalize_text(keyword) in normalized for keyword in group):
                terms.update(group)

        patterns = [
            r"\d+升\d+",
            r"\d+年级",
            r"[一二三四五六七八九]年级",
            r"初[一二三123]",
            r"\d+阶",
            r"\d+级",
            r"\d+讲",
            r"20\d{2}",
            r"2[56]暑秋",
            r"2[56]寒春",
        ]
        for pattern in patterns:
            for match in re.findall(pattern, raw, flags=re.IGNORECASE):
                terms.add(match)
                if match.endswith("年级") and match[:-2].isdigit():
                    terms.add(self._arabic_grade_to_chinese(match))

        return {self.normalize_text(term) for term in terms if str(term).strip()}

    def score_block(self, block, query_terms):
        normalized_block = self.normalize_text(block)
        score = 0
        matched_terms = set()
        for term in query_terms:
            if term and term in normalized_block:
                matched_terms.add(term)
                score += max(1, min(len(term), 8))
        if matched_terms and matched_terms <= {"拾伍"}:
            return 0
        if any(term in query_terms for term in ("试看", "试听", "视频", "感受")) and "推荐回复" in block:
            score += 4
        return score

    def normalize_text(self, text):
        normalized = str(text or "").lower()
        replacements = {
            "➕": "+",
            "＋": "+",
            "十五": "拾伍",
            "15": "拾伍",
            "一年级": "1年级",
            "二年级": "2年级",
            "三年级": "3年级",
            "四年级": "4年级",
            "五年级": "5年级",
            "六年级": "6年级",
            "七年级": "7年级",
            "八年级": "8年级",
            "九年级": "9年级",
            "初一": "7年级",
            "初二": "8年级",
            "初三": "9年级",
            "ａ": "a",
            "Ａ": "a",
            "ｓ": "s",
            "Ｓ": "s",
        }
        for old, new in replacements.items():
            normalized = normalized.replace(old.lower(), new.lower())
        return normalized

    def _search_fts(self, query_terms, limit):
        match_query = self._build_fts_match_query(query_terms)
        if not match_query:
            return []

        conn = sqlite3.connect(self.db_path)
        try:
            cursor = conn.execute(
                """
                SELECT block
                FROM course_knowledge_fts
                WHERE course_knowledge_fts MATCH ?
                ORDER BY rank
                LIMIT ?
                """,
                (match_query, limit),
            )
            return [row[0] for row in cursor.fetchall()]
        except sqlite3.Error as e:
            logger.debug(f"FTS检索失败，降级LIKE: {e}")
            return []
        finally:
            conn.close()

    def _search_like(self, query_terms, limit):
        conn = sqlite3.connect(self.db_path)
        try:
            cursor = conn.execute("SELECT block FROM course_knowledge_blocks")
            rows = [row[0] for row in cursor.fetchall()]
        finally:
            conn.close()

        rows.sort(key=lambda block: self.score_block(block, query_terms), reverse=True)
        return rows[:limit]

    def _build_fts_match_query(self, query_terms):
        safe_terms = []
        for term in query_terms:
            cleaned = re.sub(r"[^\w\u4e00-\u9fff+]+", " ", term).strip()
            if cleaned:
                safe_terms.append(f'"{cleaned}"')
        return " OR ".join(safe_terms[:20])

    def _init_schema(self, conn):
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS course_knowledge_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS course_knowledge_blocks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                block TEXT NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS course_knowledge_fts
            USING fts5(block)
            """
        )
        conn.commit()

    def _rebuild(self, conn, global_rules, blocks, signature):
        conn.execute("DELETE FROM course_knowledge_blocks")
        conn.execute("DELETE FROM course_knowledge_fts")
        for block in blocks:
            conn.execute("INSERT INTO course_knowledge_blocks (block) VALUES (?)", (block,))
            conn.execute("INSERT INTO course_knowledge_fts (block) VALUES (?)", (block,))
        self._set_meta(conn, "global_rules", global_rules)
        self._set_meta(conn, "md_signature", signature)
        conn.commit()

    def _get_global_rules(self):
        conn = sqlite3.connect(self.db_path)
        try:
            return self._get_meta(conn, "global_rules") or ""
        finally:
            conn.close()

    def _get_meta(self, conn, key):
        cursor = conn.execute("SELECT value FROM course_knowledge_meta WHERE key = ?", (key,))
        row = cursor.fetchone()
        return row[0] if row else None

    def _set_meta(self, conn, key, value):
        conn.execute(
            """
            INSERT INTO course_knowledge_meta (key, value)
            VALUES (?, ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (key, value or ""),
        )

    def _read_md(self):
        with open(self.md_path, "r", encoding="utf-8") as f:
            return f.read()

    def _md_signature(self):
        try:
            stat = os.stat(self.md_path)
            return f"{stat.st_mtime_ns}:{stat.st_size}"
        except OSError:
            return ""

    def _ensure_db_dir(self):
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)

    def _arabic_grade_to_chinese(self, grade):
        mapping = {
            "1年级": "一年级",
            "2年级": "二年级",
            "3年级": "三年级",
            "4年级": "四年级",
            "5年级": "五年级",
            "6年级": "六年级",
            "7年级": "七年级",
            "8年级": "八年级",
            "9年级": "九年级",
        }
        return mapping.get(str(grade), str(grade))
