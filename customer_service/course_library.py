import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

import yaml

from customer_service.database import connect_database


@dataclass
class CourseDefinition:
    course_key: str
    name: str
    aliases: List[str]
    item_ids: List[str]
    subject: str
    grade: str
    updated_at: str
    source_path: str
    sections: List[Tuple[str, str]] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)


@dataclass
class CourseKnowledgeResult:
    text: str = ""
    knowledge_ids: List[str] = field(default_factory=list)
    course_key: Optional[str] = None


class CourseLibrary:
    REQUIRED_FIELDS = {
        "course_key",
        "name",
        "aliases",
        "item_ids",
        "subject",
        "grade",
        "updated_at",
    }
    CLASS_TYPE_MARKERS = (
        "浅奥",
        "纯奥",
        "拔尖",
        "拔尖创新",
        "培优",
        "强基",
        "竞赛",
        "贯通",
        "校内满分",
    )

    def __init__(
        self,
        knowledge_dir: str = "data/knowledge",
        db_path: str = "data/chat_history.db",
        fallback_index: Any = None,
    ) -> None:
        self.knowledge_dir = Path(knowledge_dir)
        self.db_path = db_path
        self.fallback_index = fallback_index
        self.global_rules = ""
        self.courses: Dict[str, CourseDefinition] = {}
        self.item_index: Dict[str, Set[str]] = {}
        self.alias_index: Dict[str, Set[str]] = {}
        self._load_and_index()

    def resolve(self, item_id: str, item_desc: str, query: str) -> Optional[str]:
        exact_matches = self.item_index.get(str(item_id or ""), set())
        if len(exact_matches) == 1:
            return next(iter(exact_matches))
        if len(exact_matches) > 1:
            return None

        combined = self._normalize("{}\n{}".format(item_desc or "", query or ""))
        alias_matches = set()
        for alias, course_keys in self.alias_index.items():
            if alias and alias in combined:
                alias_matches.update(course_keys)
        if len(alias_matches) == 1:
            return next(iter(alias_matches))
        if len(alias_matches) > 1:
            return None

        composite_matches = []
        for course in self.courses.values():
            grade = self._normalize(course.grade)
            subject = self._normalize(course.subject)
            if not grade or grade not in combined:
                continue
            if not subject or subject not in combined:
                continue
            class_markers = self._course_class_markers(course)
            if class_markers and not any(
                self._normalize(marker) in combined for marker in class_markers
            ):
                continue
            composite_matches.append(course.course_key)
        if len(composite_matches) == 1:
            return composite_matches[0]
        return None

    def search(
        self,
        course_key: str,
        query: str,
        limit: int = 5,
    ) -> CourseKnowledgeResult:
        course = self.courses.get(course_key)
        if course is None:
            return CourseKnowledgeResult()

        rows = self._course_rows(course_key, query)
        terms = self._query_terms(query)
        scored = []
        for row in rows:
            searchable = self._normalize(
                "{}\n{}".format(row["section"], row["content"])
            )
            score = sum(
                max(1, min(len(term), 8))
                for term in terms
                if term and term in searchable
            )
            if not terms:
                score = 1
            if score > 0:
                scored.append((score, int(row["rowid"]), row))
        scored.sort(key=lambda entry: (entry[0], -entry[1]), reverse=True)

        selected = [entry[2] for entry in scored[: int(limit)]]
        knowledge_ids = []
        sections = []
        for row in selected:
            knowledge_id = "course:{}:{}".format(
                course_key,
                self._section_slug(row["section"]),
            )
            knowledge_ids.append(knowledge_id)
            sections.append(
                "- [knowledge_id={}] {}\n{}".format(
                    knowledge_id,
                    row["section"],
                    row["content"].strip(),
                )
            )

        text_parts = []
        if self.global_rules:
            text_parts.append("【全局规则】\n{}".format(self.global_rules.strip()))
        if sections:
            text_parts.append(
                "【课程知识：{}】\n{}".format(
                    course.name,
                    "\n".join(sections),
                )
            )
        return CourseKnowledgeResult(
            text="\n\n".join(text_parts),
            knowledge_ids=knowledge_ids,
            course_key=course_key,
        )

    def retrieve(
        self,
        item_id: str,
        item_desc: str,
        query: str,
        limit: int = 5,
    ) -> CourseKnowledgeResult:
        course_key = self.resolve(item_id, item_desc, query)
        if course_key:
            return self.search(course_key, query, limit=limit)

        if self.fallback_index is not None:
            fallback_query = "\n".join(
                part for part in (str(item_desc or "").strip(), str(query or "").strip())
                if part
            )
            fallback_text = self.fallback_index.search(fallback_query, limit=limit)
            if fallback_text:
                return CourseKnowledgeResult(text=fallback_text)
        if self.global_rules:
            return CourseKnowledgeResult(
                text="【全局规则】\n{}".format(self.global_rules.strip())
            )
        return CourseKnowledgeResult()

    def _load_and_index(self) -> None:
        global_path = self.knowledge_dir / "global_rules.md"
        if global_path.exists():
            self.global_rules = global_path.read_text(encoding="utf-8").strip()

        courses_dir = self.knowledge_dir / "courses"
        for path in sorted(courses_dir.glob("*.md")) if courses_dir.exists() else []:
            course = self._parse_course(path)
            if course.course_key in self.courses:
                raise ValueError("duplicate course_key: {}".format(course.course_key))
            self.courses[course.course_key] = course
            for item_id in course.item_ids:
                self.item_index.setdefault(str(item_id), set()).add(course.course_key)
            for alias in [course.name] + course.aliases:
                normalized = self._normalize(alias)
                if normalized:
                    self.alias_index.setdefault(normalized, set()).add(course.course_key)

        self._rebuild_fts()

    def _parse_course(self, path: Path) -> CourseDefinition:
        content = path.read_text(encoding="utf-8")
        if not content.startswith("---"):
            raise ValueError("course markdown missing YAML front matter: {}".format(path))
        parts = content.split("---", 2)
        if len(parts) != 3:
            raise ValueError("invalid YAML front matter: {}".format(path))
        metadata = yaml.safe_load(parts[1]) or {}
        if not isinstance(metadata, dict):
            raise ValueError("course front matter must be a mapping: {}".format(path))
        missing = self.REQUIRED_FIELDS - set(metadata)
        if missing:
            raise ValueError(
                "course front matter missing {}: {}".format(
                    sorted(missing),
                    path,
                )
            )
        aliases = metadata["aliases"]
        item_ids = metadata["item_ids"]
        if not isinstance(aliases, list) or not isinstance(item_ids, list):
            raise ValueError("aliases and item_ids must be lists: {}".format(path))
        sections = self._split_sections(parts[2])
        return CourseDefinition(
            course_key=str(metadata["course_key"]).strip(),
            name=str(metadata["name"]).strip(),
            aliases=[str(alias).strip() for alias in aliases if str(alias).strip()],
            item_ids=[str(item_id).strip() for item_id in item_ids if str(item_id).strip()],
            subject=str(metadata["subject"]).strip(),
            grade=str(metadata["grade"]).strip(),
            updated_at=str(metadata["updated_at"]),
            source_path=str(path),
            sections=sections,
            metadata=dict(metadata),
        )

    @staticmethod
    def _split_sections(body: str) -> List[Tuple[str, str]]:
        sections = []
        current_title = None
        current_lines: List[str] = []
        for line in str(body or "").splitlines():
            if line.startswith("## "):
                if current_title is not None:
                    content = "\n".join(current_lines).strip()
                    if content:
                        sections.append((current_title, content))
                current_title = line[3:].strip()
                current_lines = []
            elif current_title is not None:
                current_lines.append(line)
        if current_title is not None:
            content = "\n".join(current_lines).strip()
            if content:
                sections.append((current_title, content))
        return sections

    def _rebuild_fts(self) -> None:
        connection = connect_database(self.db_path)
        try:
            with connection:
                connection.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS course_sections_fts USING fts5(
                        course_key UNINDEXED,
                        section,
                        content,
                        source_path UNINDEXED,
                        tokenize='unicode61'
                    )
                    """
                )
                connection.execute("DELETE FROM course_sections_fts")
                for course in self.courses.values():
                    for section, content in course.sections:
                        connection.execute(
                            """
                            INSERT INTO course_sections_fts (
                                course_key,
                                section,
                                content,
                                source_path
                            ) VALUES (?, ?, ?, ?)
                            """,
                            (
                                course.course_key,
                                section,
                                content,
                                course.source_path,
                            ),
                        )
        finally:
            connection.close()

    def _course_rows(self, course_key: str, query: str) -> List[sqlite3.Row]:
        terms = self._query_terms(query)
        matched_rows = []
        connection = connect_database(self.db_path)
        try:
            if terms:
                match_query = " OR ".join(
                    '"{}"'.format(term.replace('"', '""'))
                    for term in terms[:20]
                )
                try:
                    matched_rows = connection.execute(
                        """
                        SELECT rowid, section, content
                        FROM course_sections_fts
                        WHERE course_sections_fts MATCH ?
                          AND course_key = ?
                        """,
                        (match_query, course_key),
                    ).fetchall()
                except sqlite3.Error:
                    matched_rows = []
            all_rows = connection.execute(
                """
                SELECT rowid, section, content
                FROM course_sections_fts
                WHERE course_key = ?
                """,
                (course_key,),
            ).fetchall()
        finally:
            connection.close()
        rows_by_id = {int(row["rowid"]): row for row in matched_rows}
        for row in all_rows:
            rows_by_id.setdefault(int(row["rowid"]), row)
        return list(rows_by_id.values())

    def _course_class_markers(self, course: CourseDefinition) -> Set[str]:
        explicit = course.metadata.get("class_type") or course.metadata.get("class_types")
        values = []
        if isinstance(explicit, list):
            values.extend(str(value) for value in explicit)
        elif explicit:
            values.append(str(explicit))
        haystack = "\n".join([course.name] + course.aliases + values)
        return {
            marker for marker in self.CLASS_TYPE_MARKERS if marker in haystack
        }

    @classmethod
    def _normalize(cls, text: str) -> str:
        normalized = str(text or "").lower()
        replacements = {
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
            "十五": "拾伍",
        }
        for old, new in replacements.items():
            normalized = normalized.replace(old, new)
        return re.sub(r"[^a-z0-9_+\u4e00-\u9fff]", "", normalized)

    @classmethod
    def _query_terms(cls, query: str) -> List[str]:
        normalized = cls._normalize(query)
        terms = set(re.findall(r"[a-z0-9_+]{2,}", normalized))
        for sequence in re.findall(r"[\u4e00-\u9fff]{2,}", normalized):
            terms.add(sequence)
            for size in range(2, min(4, len(sequence)) + 1):
                for index in range(len(sequence) - size + 1):
                    terms.add(sequence[index:index + size])
        return sorted(terms, key=lambda term: (-len(term), term))[:30]

    @staticmethod
    def _section_slug(section: str) -> str:
        slug = re.sub(
            r"[^a-z0-9_\u4e00-\u9fff]+",
            "-",
            str(section or "").lower(),
        ).strip("-")
        return slug or "section"
