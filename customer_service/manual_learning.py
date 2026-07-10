import json
import re
from datetime import datetime
from typing import Any, Dict, List, Optional

from customer_service.memory_models import AgentMemory, ManualLearningJob


def extract_open_customer_turn(
    context: List[Dict[str, Any]],
    limit: int = 3,
) -> List[str]:
    messages = []
    for message in reversed(context or []):
        if not isinstance(message, dict):
            continue
        role = message.get("role")
        if role == "assistant":
            break
        if role != "user":
            continue
        content = str(message.get("content") or "").strip()
        if content:
            messages.append(content)
            if len(messages) >= limit:
                break
    messages.reverse()
    return messages


class ManualLearningQueue:
    def __init__(self, repository: Any, quiet_seconds: int = 5) -> None:
        self.repository = repository
        self.quiet_seconds = int(quiet_seconds)

    def capture(
        self,
        chat_id: str,
        item_id: str,
        course_key: Optional[str],
        customer_messages: List[str],
        seller_reply: str,
        now: datetime = None,
    ) -> Optional[int]:
        normalized_messages = [
            str(message).strip()
            for message in customer_messages or []
            if str(message).strip()
        ]
        normalized_reply = str(seller_reply or "").strip()
        if not normalized_messages or not normalized_reply:
            return None
        return self.repository.append_or_create_learning_job(
            chat_id=str(chat_id),
            item_id=str(item_id),
            course_key=course_key,
            customer_messages=normalized_messages,
            seller_fragment=normalized_reply,
            now=now or datetime.utcnow(),
            quiet_seconds=self.quiet_seconds,
        )

    def capture_continuation(
        self,
        chat_id: str,
        item_id: str,
        course_key: Optional[str],
        seller_reply: str,
        now: datetime = None,
    ) -> Optional[int]:
        normalized_reply = str(seller_reply or "").strip()
        if not normalized_reply:
            return None
        return self.repository.append_learning_job_fragment(
            chat_id=str(chat_id),
            item_id=str(item_id),
            course_key=course_key,
            seller_fragment=normalized_reply,
            now=now or datetime.utcnow(),
            quiet_seconds=self.quiet_seconds,
        )


PHONE_PATTERN = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
URL_PATTERN = re.compile(r"https?://[^\s]+", flags=re.IGNORECASE)
SENSITIVE_MARKERS = (
    "微信",
    "qq",
    "支付宝",
    "银行卡",
    "账号",
    "密码",
    "地址",
)


def sanitize_reusable_text(text: str) -> str:
    cleaned = PHONE_PATTERN.sub("", str(text or ""))
    cleaned = URL_PATTERN.sub("", cleaned)
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    return cleaned.strip()


class MemoryDistiller:
    REQUIRED_FIELDS = {
        "question_type",
        "memory_kind",
        "facts",
        "unknowns",
        "conditions",
        "strategy",
        "reference_reply",
        "scope",
        "volatility",
        "expires_at",
        "confidence",
    }

    def __init__(
        self,
        repository: Any,
        json_client: Any,
        auto_activate_confidence: float = 0.85,
        quiet_seconds: int = 5,
    ) -> None:
        self.repository = repository
        self.json_client = json_client
        self.auto_activate_confidence = float(auto_activate_confidence)
        self.quiet_seconds = int(quiet_seconds)

    def process_ready_jobs(
        self,
        limit: int = 5,
        now: datetime = None,
    ) -> int:
        current = now or datetime.utcnow()
        jobs = self.repository.claim_ready_learning_jobs(
            current,
            quiet_seconds=self.quiet_seconds,
            limit=limit,
        )
        completed = 0
        for job in jobs:
            try:
                memory = self._distill(job)
                self.repository.insert_memory(memory)
                if not self.repository.complete_learning_job(job.id, now=current):
                    raise RuntimeError("learning job is no longer processing")
                completed += 1
            except Exception as error:
                self.repository.fail_learning_job(job.id, error, now=current)
        return completed

    def _distill(self, job: ManualLearningJob) -> AgentMemory:
        payload = {
            "customer_messages": job.customer_messages,
            "seller_fragments": job.seller_fragments,
            "allowed_scope": ["item", "course", "global"],
            "allowed_volatility": ["stable", "time_sensitive"],
            "output_fields": sorted(self.REQUIRED_FIELDS),
        }
        messages = [
            {
                "role": "system",
                "content": (
                    "你负责把卖家的人工客服回复提炼为可复用记忆。"
                    "只提取明确事实、未知项、处理原则和参考话术；不得猜测。"
                    "只返回一个 JSON 对象。"
                ),
            },
            {
                "role": "user",
                "content": json.dumps(payload, ensure_ascii=False),
            },
        ]
        distilled = self.json_client.complete_json(messages, temperature=0.1)
        self._validate_distilled(distilled)

        strategy = sanitize_reusable_text(distilled["strategy"])
        reference_reply = sanitize_reusable_text(distilled["reference_reply"])
        source_seller_reply = "\n".join(job.seller_fragments)
        sensitive_text = "\n".join([
            source_seller_reply,
            str(distilled["strategy"]),
            str(distilled["reference_reply"]),
            json.dumps(distilled["facts"], ensure_ascii=False),
            json.dumps(distilled["conditions"], ensure_ascii=False),
        ]).lower()
        contains_sensitive = any(
            marker in sensitive_text for marker in SENSITIVE_MARKERS
        )
        conflicts = self.repository.find_active_conflicts(
            job.course_key,
            distilled["question_type"],
            distilled["facts"],
        )
        status = "pending"
        if (
            float(distilled["confidence"]) >= self.auto_activate_confidence
            and not conflicts
            and not contains_sensitive
        ):
            status = "active"
        scope = distilled["scope"]
        if scope == "course" and not job.course_key:
            scope = "item"

        return AgentMemory(
            course_key=job.course_key,
            item_id=job.item_id,
            source_chat_id=job.chat_id,
            source_customer_messages=job.customer_messages,
            source_seller_reply=source_seller_reply,
            question_type=distilled["question_type"],
            memory_kind=distilled["memory_kind"],
            facts=distilled["facts"],
            unknowns=distilled["unknowns"],
            conditions=distilled["conditions"],
            strategy=strategy,
            reference_reply=reference_reply,
            scope=scope,
            volatility=distilled["volatility"],
            status=status,
            confidence=distilled["confidence"],
            expires_at=distilled["expires_at"],
        )

    def _validate_distilled(self, distilled: Dict[str, Any]) -> None:
        if type(distilled) is not dict:
            raise ValueError("distilled memory must be a dict")
        missing = self.REQUIRED_FIELDS - set(distilled)
        extra = set(distilled) - self.REQUIRED_FIELDS
        if missing or extra:
            raise ValueError(
                "invalid distilled fields; missing={}, extra={}".format(
                    sorted(missing),
                    sorted(extra),
                )
            )
        if type(distilled["facts"]) is not dict:
            raise ValueError("facts must be a dict")
        if type(distilled["unknowns"]) is not list:
            raise ValueError("unknowns must be a list")
        if type(distilled["conditions"]) is not dict:
            raise ValueError("conditions must be a dict")
        for field_name in (
            "question_type",
            "memory_kind",
            "strategy",
            "reference_reply",
            "scope",
            "volatility",
        ):
            if not isinstance(distilled[field_name], str):
                raise ValueError("{} must be a string".format(field_name))
        if distilled["expires_at"] is not None and not isinstance(
            distilled["expires_at"], str
        ):
            raise ValueError("expires_at must be a string or null")
