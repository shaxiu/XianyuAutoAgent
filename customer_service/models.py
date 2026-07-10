from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional


class ConversationSignal(str, Enum):
    GREETING = "greeting"
    ACKNOWLEDGEMENT = "acknowledgement"
    PROVIDE_INFORMATION = "provide_information"
    INQUIRY = "inquiry"
    HESITATION = "hesitation"
    PURCHASE_INTENT = "purchase_intent"
    AFTERSALE = "aftersale"
    UNRELATED = "unrelated"


class SalesStage(str, Enum):
    DISCOVERY = "discovery"
    MATCHING = "matching"
    ANSWERING = "answering"
    CONSIDERING = "considering"
    READY_TO_BUY = "ready_to_buy"
    AFTERSALE = "aftersale"
    CLOSED = "closed"


class ReplyAction(str, Enum):
    CLOSE_CONVERSATION = "close_conversation"
    ANSWER = "answer"
    ASK_MISSING_INFORMATION = "ask_missing_information"
    ASK_OBJECTION = "ask_objection"
    SOFT_CALL_TO_ACTION = "soft_call_to_action"
    PURCHASE_INSTRUCTION = "purchase_instruction"
    AFTERSALE_HELP = "aftersale_help"
    REQUEST_CLARIFICATION = "request_clarification"


@dataclass
class ReplyRequest:
    user_msg: str
    item_desc: str
    context: List[Dict[str, Any]]
    after_sale: bool = False
    chat_id: str = ""
    item_id: str = ""
    course_key: Optional[str] = None


@dataclass
class ConversationState:
    chat_id: str
    item_id: str
    course_key: Optional[str] = None
    slots: Dict[str, Any] = field(default_factory=dict)
    resolved_questions: List[str] = field(default_factory=list)
    unresolved_questions: List[str] = field(default_factory=list)
    objection: Optional[str] = None
    purchase_intent: int = 0
    stage: SalesStage = SalesStage.DISCOVERY
    last_action: Optional[ReplyAction] = None
    last_cta_at: Optional[str] = None

    def __post_init__(self) -> None:
        if not isinstance(self.stage, SalesStage):
            self.stage = SalesStage(self.stage)
        if self.last_action is not None and not isinstance(self.last_action, ReplyAction):
            self.last_action = ReplyAction(self.last_action)
        self._validate_purchase_intent(self.purchase_intent)

    @staticmethod
    def _validate_purchase_intent(value: int) -> None:
        if not 0 <= value <= 100:
            raise ValueError("purchase_intent must be between 0 and 100")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "chat_id": self.chat_id,
            "item_id": self.item_id,
            "course_key": self.course_key,
            "slots": dict(self.slots),
            "resolved_questions": list(self.resolved_questions),
            "unresolved_questions": list(self.unresolved_questions),
            "objection": self.objection,
            "purchase_intent": self.purchase_intent,
            "stage": self.stage.value,
            "last_action": self.last_action.value if self.last_action else None,
            "last_cta_at": self.last_cta_at,
        }

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ConversationState":
        return cls(
            chat_id=data.get("chat_id", ""),
            item_id=data.get("item_id", ""),
            course_key=data.get("course_key"),
            slots=dict(data.get("slots") or {}),
            resolved_questions=list(data.get("resolved_questions") or []),
            unresolved_questions=list(data.get("unresolved_questions") or []),
            objection=data.get("objection"),
            purchase_intent=data.get("purchase_intent", 0),
            stage=data.get("stage", SalesStage.DISCOVERY.value),
            last_action=data.get("last_action"),
            last_cta_at=data.get("last_cta_at"),
        )

    def apply_updates(self, updates: Dict[str, Any]) -> None:
        if "slots" in updates:
            self.slots.update(dict(updates["slots"] or {}))
        if "course_key" in updates:
            self.course_key = updates["course_key"]
        if "resolved_questions" in updates:
            self.resolved_questions = list(updates["resolved_questions"] or [])
        if "unresolved_questions" in updates:
            self.unresolved_questions = list(updates["unresolved_questions"] or [])
        if "objection" in updates:
            self.objection = updates["objection"]
        if "purchase_intent" in updates:
            purchase_intent = updates["purchase_intent"]
            self._validate_purchase_intent(purchase_intent)
            self.purchase_intent = purchase_intent
        if "stage" in updates:
            self.stage = SalesStage(updates["stage"])
        if "last_action" in updates:
            last_action = updates["last_action"]
            self.last_action = ReplyAction(last_action) if last_action else None
        if "last_cta_at" in updates:
            self.last_cta_at = updates["last_cta_at"]


@dataclass
class ReplyDecision:
    signal: ConversationSignal
    stage: SalesStage
    action: ReplyAction
    answer: str = ""
    follow_up: str = ""
    state_updates: Dict[str, Any] = field(default_factory=dict)
    knowledge_ids: List[str] = field(default_factory=list)
    memory_ids: List[int] = field(default_factory=list)
    confidence: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.signal, ConversationSignal):
            self.signal = ConversationSignal(self.signal)
        if not isinstance(self.stage, SalesStage):
            self.stage = SalesStage(self.stage)
        if not isinstance(self.action, ReplyAction):
            self.action = ReplyAction(self.action)
        if not 0 <= self.confidence <= 1:
            raise ValueError("confidence must be between 0 and 1")
        if not self.answer.strip() and not self.follow_up.strip():
            raise ValueError("answer and follow_up cannot both be empty")

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ReplyDecision":
        return cls(
            signal=ConversationSignal(data["signal"]),
            stage=SalesStage(data["stage"]),
            action=ReplyAction(data["action"]),
            answer=str(data.get("answer") or ""),
            follow_up=str(data.get("follow_up") or ""),
            state_updates=dict(data.get("state_updates") or {}),
            knowledge_ids=list(data.get("knowledge_ids") or []),
            memory_ids=list(data.get("memory_ids") or []),
            confidence=float(data.get("confidence", 0.0)),
        )

    def customer_text(self) -> str:
        return "\n".join(part for part in (self.answer, self.follow_up) if part)
