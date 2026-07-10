import json
from pathlib import Path
from typing import Any, Dict, List

from customer_service.models import (
    ConversationSignal,
    ConversationState,
    ReplyAction,
    ReplyDecision,
    SalesStage,
)


class ReplyPlanner:
    def __init__(self, json_client: Any, prompt_path: str) -> None:
        self.json_client = json_client
        self.prompt_path = Path(prompt_path)
        self.core_prompt = self.prompt_path.read_text(encoding="utf-8").strip()
        if not self.core_prompt:
            raise ValueError("core prompt cannot be empty")

    @property
    def last_attempts(self) -> int:
        return int(getattr(self.json_client, "last_attempts", 0))

    def plan(
        self,
        user_msg: str,
        item_desc: str,
        recent_context: List[Dict[str, Any]],
        state: ConversationState,
        knowledge_text: str,
        memory_text: str,
    ) -> ReplyDecision:
        recent = [
            {
                "role": message.get("role"),
                "content": str(message.get("content", ""))[:300],
            }
            for message in recent_context[-8:]
            if message.get("role") in ("user", "assistant")
        ]
        payload = {
            "客户消息": str(user_msg),
            "商品信息": str(item_desc)[:4000],
            "课程事实": str(knowledge_text)[:3500],
            "卖家记忆": str(memory_text)[:2500],
            "最近对话": recent,
            "会话状态": state.to_dict(),
            "允许的signal": [member.value for member in ConversationSignal],
            "允许的stage": [member.value for member in SalesStage],
            "允许的action": [member.value for member in ReplyAction],
        }
        messages = [
            {"role": "system", "content": self.core_prompt},
            {
                "role": "user",
                "content": json.dumps(payload, ensure_ascii=False),
            },
        ]
        response = self.json_client.complete_json(messages, temperature=0.2)
        return ReplyDecision.from_dict(response)
