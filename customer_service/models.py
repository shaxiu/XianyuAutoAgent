import math
from copy import deepcopy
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


def _copy_dict(value: Any, field_name: str) -> Dict[str, Any]:
    if type(value) is not dict:
        raise ValueError("{} must be a dict".format(field_name))
    return deepcopy(value)


def _copy_list(value: Any, field_name: str) -> List[Any]:
    if type(value) is not list:
        raise ValueError("{} must be a list".format(field_name))
    return deepcopy(value)


def _optional_string(value: Any, field_name: str) -> Optional[str]:
    if value is not None and not isinstance(value, str):
        raise ValueError("{} must be a string or None".format(field_name))
    return value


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
        stage = self._parse_stage(self.stage)
        last_action = self._parse_last_action(self.last_action)
        self._validate_purchase_intent(self.purchase_intent)
        course_key = _optional_string(self.course_key, "course_key")
        objection = _optional_string(self.objection, "objection")
        last_cta_at = _optional_string(self.last_cta_at, "last_cta_at")
        slots = _copy_dict(self.slots, "slots")
        resolved_questions = _copy_list(self.resolved_questions, "resolved_questions")
        unresolved_questions = _copy_list(self.unresolved_questions, "unresolved_questions")

        self.stage = stage
        self.last_action = last_action
        self.course_key = course_key
        self.objection = objection
        self.last_cta_at = last_cta_at
        self.slots = slots
        self.resolved_questions = resolved_questions
        self.unresolved_questions = unresolved_questions

    @staticmethod
    def _validate_purchase_intent(value: Any) -> None:
        if type(value) is not int or not 0 <= value <= 100:
            raise ValueError("purchase_intent must be an integer between 0 and 100")

    @staticmethod
    def _parse_stage(value: Any) -> SalesStage:
        try:
            return value if isinstance(value, SalesStage) else SalesStage(value)
        except (TypeError, ValueError):
            raise ValueError("invalid sales stage: {!r}".format(value)) from None

    @staticmethod
    def _parse_last_action(value: Any) -> Optional[ReplyAction]:
        if value is None:
            return None
        try:
            return value if isinstance(value, ReplyAction) else ReplyAction(value)
        except (TypeError, ValueError):
            raise ValueError("invalid reply action: {!r}".format(value)) from None

    def to_dict(self) -> Dict[str, Any]:
        return deepcopy({
            "chat_id": self.chat_id,
            "item_id": self.item_id,
            "course_key": self.course_key,
            "slots": self.slots,
            "resolved_questions": self.resolved_questions,
            "unresolved_questions": self.unresolved_questions,
            "objection": self.objection,
            "purchase_intent": self.purchase_intent,
            "stage": self.stage.value,
            "last_action": self.last_action.value if self.last_action else None,
            "last_cta_at": self.last_cta_at,
        })

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ConversationState":
        if type(data) is not dict:
            raise ValueError("conversation state data must be a dict")
        payload = deepcopy(data)
        return cls(
            chat_id=payload.get("chat_id", ""),
            item_id=payload.get("item_id", ""),
            course_key=payload.get("course_key"),
            slots=payload.get("slots", {}),
            resolved_questions=payload.get("resolved_questions", []),
            unresolved_questions=payload.get("unresolved_questions", []),
            objection=payload.get("objection"),
            purchase_intent=payload.get("purchase_intent", 0),
            stage=payload.get("stage", SalesStage.DISCOVERY.value),
            last_action=payload.get("last_action"),
            last_cta_at=payload.get("last_cta_at"),
        )

    def apply_updates(self, updates: Dict[str, Any]) -> None:
        if type(updates) is not dict:
            raise ValueError("state updates must be a dict")

        slots = deepcopy(self.slots)
        course_key = self.course_key
        resolved_questions = deepcopy(self.resolved_questions)
        unresolved_questions = deepcopy(self.unresolved_questions)
        objection = self.objection
        purchase_intent = self.purchase_intent
        stage = self.stage
        last_action = self.last_action
        last_cta_at = self.last_cta_at

        if "slots" in updates:
            slots.update(_copy_dict(updates["slots"], "slots"))
        if "course_key" in updates:
            course_key = _optional_string(updates["course_key"], "course_key")
        if "resolved_questions" in updates:
            resolved_questions = _copy_list(updates["resolved_questions"], "resolved_questions")
        if "unresolved_questions" in updates:
            unresolved_questions = _copy_list(updates["unresolved_questions"], "unresolved_questions")
        if "objection" in updates:
            objection = _optional_string(updates["objection"], "objection")
        if "purchase_intent" in updates:
            purchase_intent = updates["purchase_intent"]
            self._validate_purchase_intent(purchase_intent)
        if "stage" in updates:
            stage = self._parse_stage(updates["stage"])
        if "last_action" in updates:
            last_action = self._parse_last_action(updates["last_action"])
        if "last_cta_at" in updates:
            last_cta_at = _optional_string(updates["last_cta_at"], "last_cta_at")

        (
            self.slots,
            self.course_key,
            self.resolved_questions,
            self.unresolved_questions,
            self.objection,
            self.purchase_intent,
            self.stage,
            self.last_action,
            self.last_cta_at,
        ) = (
            slots,
            course_key,
            resolved_questions,
            unresolved_questions,
            objection,
            purchase_intent,
            stage,
            last_action,
            last_cta_at,
        )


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
        self.confidence = self._validate_confidence(self.confidence)
        self.state_updates = _copy_dict(self.state_updates, "state_updates")
        self.knowledge_ids = _copy_list(self.knowledge_ids, "knowledge_ids")
        self.memory_ids = _copy_list(self.memory_ids, "memory_ids")
        if not isinstance(self.answer, str) or not isinstance(self.follow_up, str):
            raise ValueError("answer and follow_up must be strings")
        if not self.answer.strip() and not self.follow_up.strip():
            raise ValueError("answer and follow_up cannot both be empty")

    @staticmethod
    def _validate_confidence(value: Any) -> float:
        if type(value) not in (int, float):
            raise ValueError("confidence must be a finite number between 0 and 1")
        if not 0 <= value <= 1 or not math.isfinite(value):
            raise ValueError("confidence must be a finite number between 0 and 1")
        return float(value)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "ReplyDecision":
        if type(data) is not dict:
            raise ValueError("reply decision data must be a dict")
        payload = deepcopy(data)
        return cls(
            signal=ConversationSignal(payload["signal"]),
            stage=SalesStage(payload["stage"]),
            action=ReplyAction(payload["action"]),
            answer=str(payload.get("answer") or ""),
            follow_up=str(payload.get("follow_up") or ""),
            state_updates=payload.get("state_updates", {}),
            knowledge_ids=payload.get("knowledge_ids", []),
            memory_ids=payload.get("memory_ids", []),
            confidence=payload.get("confidence", 0.0),
        )

    def customer_text(self) -> str:
        parts = (self.answer.strip(), self.follow_up.strip())
        return "\n".join(part for part in parts if part)
