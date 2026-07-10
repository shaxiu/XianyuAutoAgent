import json
from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple


@dataclass
class MemoryRetrievalResult:
    text: str = ""
    memory_ids: List[int] = field(default_factory=list)
    facts: List[str] = field(default_factory=list)
    unknowns: List[str] = field(default_factory=list)
    strategies: List[str] = field(default_factory=list)
    reference_replies: List[str] = field(default_factory=list)


def infer_question_type(query: str) -> Optional[str]:
    text = str(query or "").lower()
    rules = (
        ("teacher_group", ("老师", "群", "答疑", "带学")),
        ("materials", ("解析", "纸质", "书", "资料", "讲义")),
        ("price", ("价格", "多少钱", "便宜", "贵", "优惠")),
        ("device", ("电脑", "手机", "平板", "设备", "观看")),
        ("login", ("登录", "登不上", "账号", "密码")),
        ("purchase", ("拍", "下单", "购买", "怎么买")),
    )
    for question_type, markers in rules:
        if any(marker in text for marker in markers):
            return question_type
    return None


class MemoryRetriever:
    def __init__(self, repository: Any) -> None:
        self.repository = repository

    def retrieve(
        self,
        item_id: str,
        course_key: Optional[str],
        query: str,
        question_type: Optional[str] = None,
    ) -> MemoryRetrievalResult:
        memories = self.repository.search_active_memories(
            item_id=item_id,
            course_key=course_key,
            query=query,
            question_type=question_type or infer_question_type(query),
            limit=20,
        )
        selected = memories[:5]

        facts_with_ids: List[Tuple[int, str]] = []
        unknowns_with_ids: List[Tuple[int, str]] = []
        strategies_with_ids: List[Tuple[int, str]] = []
        replies_with_ids: List[Tuple[int, str]] = []
        for memory in selected:
            memory_id = int(memory.id)
            for key, value in memory.facts.items():
                facts_with_ids.append((
                    memory_id,
                    "{}={}".format(
                        key,
                        json.dumps(value, ensure_ascii=False),
                    ),
                ))
            for unknown in memory.unknowns:
                unknowns_with_ids.append((memory_id, str(unknown)))
            if memory.strategy.strip():
                strategies_with_ids.append((memory_id, memory.strategy.strip()))
            if memory.reference_reply.strip():
                replies_with_ids.append((memory_id, memory.reference_reply.strip()))

        facts_with_ids = self._unique(facts_with_ids, 3)
        unknowns_with_ids = self._unique(unknowns_with_ids, 3)
        strategies_with_ids = self._unique(strategies_with_ids, 3)
        replies_with_ids = self._unique(replies_with_ids, 2)
        included_ids = {
            memory_id
            for values in (
                facts_with_ids,
                unknowns_with_ids,
                strategies_with_ids,
                replies_with_ids,
            )
            for memory_id, _ in values
        }
        memory_ids = [
            int(memory.id)
            for memory in selected
            if memory.id is not None and int(memory.id) in included_ids
        ][:5]

        sections = []
        self._append_section(sections, "已确认事实", facts_with_ids)
        self._append_section(sections, "暂未确认", unknowns_with_ids)
        self._append_section(sections, "处理原则", strategies_with_ids)
        self._append_section(sections, "参考话术", replies_with_ids)
        text = "【已生效卖家记忆】\n" + "\n".join(sections) if sections else ""
        return MemoryRetrievalResult(
            text=text,
            memory_ids=memory_ids,
            facts=[content for _, content in facts_with_ids],
            unknowns=[content for _, content in unknowns_with_ids],
            strategies=[content for _, content in strategies_with_ids],
            reference_replies=[content for _, content in replies_with_ids],
        )

    @staticmethod
    def _unique(values: List[Tuple[int, str]], limit: int) -> List[Tuple[int, str]]:
        selected = []
        seen = set()
        for memory_id, content in values:
            normalized = content.strip()
            if not normalized or normalized in seen:
                continue
            selected.append((memory_id, normalized))
            seen.add(normalized)
            if len(selected) >= limit:
                break
        return selected

    @staticmethod
    def _append_section(
        sections: List[str],
        title: str,
        values: List[Tuple[int, str]],
    ) -> None:
        if not values:
            return
        sections.append("{}：".format(title))
        sections.extend(
            "- [memory_id={}] {}".format(memory_id, content)
            for memory_id, content in values
        )
