from datetime import datetime
from typing import Any, Dict, List, Optional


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
