import math
from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class AgentMemory:
    course_key: Optional[str]
    item_id: str
    source_chat_id: str
    source_customer_messages: List[str]
    source_seller_reply: str
    question_type: str
    memory_kind: str
    facts: Dict[str, Any]
    strategy: str
    reference_reply: str
    scope: str
    volatility: str
    status: str
    confidence: float
    unknowns: List[str] = field(default_factory=list)
    conditions: Dict[str, Any] = field(default_factory=dict)
    expires_at: Optional[str] = None
    usage_count: int = 0
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    last_used_at: Optional[str] = None
    id: Optional[int] = None

    def __post_init__(self) -> None:
        if self.course_key is not None and not isinstance(self.course_key, str):
            raise ValueError("course_key must be a string or None")
        for field_name in (
            "item_id",
            "source_chat_id",
            "source_seller_reply",
            "question_type",
            "memory_kind",
            "strategy",
            "reference_reply",
            "scope",
            "volatility",
            "status",
        ):
            if not isinstance(getattr(self, field_name), str):
                raise ValueError("{} must be a string".format(field_name))
        if type(self.source_customer_messages) is not list:
            raise ValueError("source_customer_messages must be a list")
        if type(self.facts) is not dict:
            raise ValueError("facts must be a dict")
        if type(self.unknowns) is not list:
            raise ValueError("unknowns must be a list")
        if type(self.conditions) is not dict:
            raise ValueError("conditions must be a dict")
        if type(self.confidence) not in (int, float):
            raise ValueError("confidence must be between 0 and 1")
        if not math.isfinite(self.confidence) or not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")
        if type(self.usage_count) is not int or self.usage_count < 0:
            raise ValueError("usage_count must be a non-negative integer")
        if self.id is not None and (type(self.id) is not int or self.id <= 0):
            raise ValueError("id must be a positive integer or None")

        self.source_customer_messages = deepcopy(self.source_customer_messages)
        self.facts = deepcopy(self.facts)
        self.unknowns = deepcopy(self.unknowns)
        self.conditions = deepcopy(self.conditions)
        self.confidence = float(self.confidence)


@dataclass
class ManualLearningJob:
    chat_id: str
    item_id: str
    course_key: Optional[str]
    customer_messages: List[str]
    seller_fragments: List[str]
    status: str = "collecting"
    attempts: int = 0
    last_error: Optional[str] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    id: Optional[int] = None

    def __post_init__(self) -> None:
        if type(self.customer_messages) is not list:
            raise ValueError("customer_messages must be a list")
        if type(self.seller_fragments) is not list:
            raise ValueError("seller_fragments must be a list")
        if type(self.attempts) is not int or self.attempts < 0:
            raise ValueError("attempts must be a non-negative integer")
        self.customer_messages = deepcopy(self.customer_messages)
        self.seller_fragments = deepcopy(self.seller_fragments)
