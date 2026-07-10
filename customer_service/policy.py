import re
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional

from .models import (
    ConversationSignal,
    ConversationState,
    ReplyAction,
    ReplyDecision,
    SalesStage,
)


ACKNOWLEDGEMENTS = {
    "好",
    "好的",
    "好呢",
    "好哒",
    "嗯",
    "嗯嗯",
    "知道了",
    "明白了",
    "行",
    "可以",
    "谢谢",
}
HESITATION_MARKERS = (
    "考虑",
    "再看看",
    "有点贵",
    "太贵",
    "怕不适合",
    "担心",
    "犹豫",
)
PURCHASE_MARKERS = (
    "怎么买",
    "怎么拍",
    "可以拍",
    "能拍",
    "我要",
    "就要这个",
    "下单",
)


def normalize_message(message: str) -> str:
    return re.sub(r"[\s，。！？,.!?～~]+", "", str(message or "")).lower()


def detect_local_signal(
    message: str,
    after_sale: bool = False,
) -> Optional[ConversationSignal]:
    normalized = normalize_message(message)
    if normalized in ACKNOWLEDGEMENTS:
        return ConversationSignal.ACKNOWLEDGEMENT
    if any(marker in normalized for marker in HESITATION_MARKERS):
        return ConversationSignal.HESITATION
    if any(marker in normalized for marker in PURCHASE_MARKERS):
        return ConversationSignal.PURCHASE_INTENT
    if after_sale:
        return ConversationSignal.AFTERSALE
    return None


def build_fast_decision(
    signal: Optional[ConversationSignal],
    state: ConversationState,
) -> Optional[ReplyDecision]:
    del state
    if signal != ConversationSignal.ACKNOWLEDGEMENT:
        return None
    return ReplyDecision(
        signal=signal,
        stage=SalesStage.CLOSED,
        action=ReplyAction.CLOSE_CONVERSATION,
        answer="好的，有需要随时联系哦。",
        state_updates={"stage": SalesStage.CLOSED.value},
        confidence=1.0,
    )


def fallback_decision(
    signal: Optional[ConversationSignal],
    state: ConversationState,
) -> ReplyDecision:
    if signal == ConversationSignal.ACKNOWLEDGEMENT:
        decision = build_fast_decision(signal, state)
        if decision is not None:
            return decision
    if signal == ConversationSignal.HESITATION:
        return ReplyDecision(
            signal=signal,
            stage=SalesStage.CONSIDERING,
            action=ReplyAction.ASK_OBJECTION,
            answer="可以的，您主要顾虑哪方面呢？我帮您具体看下。",
            state_updates={"stage": SalesStage.CONSIDERING.value},
            confidence=1.0,
        )
    if signal == ConversationSignal.PURCHASE_INTENT:
        missing = []
        if not state.slots.get("grade"):
            missing.append("年级")
        if not state.slots.get("class_type"):
            missing.append("班型")
        if not missing:
            return ReplyDecision(
                signal=signal,
                stage=SalesStage.READY_TO_BUY,
                action=ReplyAction.PURCHASE_INSTRUCTION,
                answer="可以的，直接在当前商品页拍下即可。",
                state_updates={"stage": SalesStage.READY_TO_BUY.value},
                confidence=1.0,
            )
        missing_text = "和".join(missing)
        return ReplyDecision(
            signal=signal,
            stage=SalesStage.READY_TO_BUY,
            action=ReplyAction.ASK_MISSING_INFORMATION,
            answer="可以的，您把需要的{}发我下。".format(missing_text),
            state_updates={"stage": SalesStage.READY_TO_BUY.value},
            confidence=1.0,
        )
    if signal == ConversationSignal.AFTERSALE:
        return ReplyDecision(
            signal=signal,
            stage=SalesStage.AFTERSALE,
            action=ReplyAction.AFTERSALE_HELP,
            answer="您把具体提示或截图发我下，我帮您看。",
            state_updates={"stage": SalesStage.AFTERSALE.value},
            confidence=1.0,
        )
    return ReplyDecision(
        signal=ConversationSignal.INQUIRY,
        stage=SalesStage.ANSWERING,
        action=ReplyAction.REQUEST_CLARIFICATION,
        answer="您具体想了解课程哪方面呢？",
        state_updates={"stage": SalesStage.ANSWERING.value},
        confidence=1.0,
    )


def cta_allowed(
    state: ConversationState,
    now: Optional[datetime] = None,
    cooldown_seconds: int = 300,
) -> bool:
    if not state.last_cta_at:
        return True
    try:
        last_cta = datetime.fromisoformat(state.last_cta_at)
    except (TypeError, ValueError):
        return True
    current = now or datetime.now(tz=last_cta.tzinfo)
    return current.timestamp() - last_cta.timestamp() >= cooldown_seconds


def is_repeated_reply(
    candidate: str,
    context: List[Dict[str, Any]],
    similarity_threshold: float = 0.88,
) -> bool:
    normalized_candidate = normalize_message(candidate)
    if not normalized_candidate:
        return False

    for message in reversed(context):
        if message.get("role") != "assistant":
            continue
        previous = normalize_message(str(message.get("content", "")))
        if not previous:
            return False
        if previous == normalized_candidate:
            return True
        return SequenceMatcher(None, previous, normalized_candidate).ratio() >= similarity_threshold
    return False
