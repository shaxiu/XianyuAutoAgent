from datetime import datetime, timezone
from typing import Any, Dict

from customer_service.models import (
    ConversationSignal,
    ConversationState,
    ReplyAction,
    ReplyDecision,
    ReplyRequest,
    SalesStage,
)
from customer_service.policy import (
    build_fast_decision,
    cta_allowed,
    detect_local_signal,
    fallback_decision,
    is_repeated_reply,
)


PROMPT_VERSION = "agent-v2-2026-07-10"


class CustomerServiceOrchestrator:
    def __init__(
        self,
        repository: Any,
        planner: Any,
        evidence_provider: Any,
        memory_repository: Any = None,
    ) -> None:
        self.repository = repository
        self.planner = planner
        self.evidence_provider = evidence_provider
        self.memory_repository = memory_repository

    def generate(self, request: ReplyRequest) -> ReplyDecision:
        state = self.repository.load_state(request.chat_id, request.item_id)
        if request.item_id:
            state.item_id = request.item_id
        if request.course_key is not None:
            state.course_key = request.course_key
        if request.after_sale:
            state.stage = SalesStage.AFTERSALE

        local_signal = detect_local_signal(request.user_msg, request.after_sale)
        fast_decision = build_fast_decision(local_signal, state)
        if fast_decision is not None:
            return self._commit_decision(
                request,
                state,
                fast_decision,
                model_attempts=0,
            )

        try:
            evidence = self.evidence_provider.search(request, state)
            if not isinstance(evidence, dict):
                raise ValueError("evidence provider must return a dict")
            resolved_course_key = evidence.get("course_key")
            if resolved_course_key:
                state.course_key = str(resolved_course_key)
            decision = self.planner.plan(
                user_msg=request.user_msg,
                item_desc=request.item_desc,
                recent_context=request.context,
                state=state,
                knowledge_text=str(evidence.get("knowledge_text") or ""),
                memory_text=str(evidence.get("memory_text") or ""),
            )
            decision = self._validate_decision(decision, request, state, evidence)
        except Exception as error:
            decision = fallback_decision(local_signal, state)
            return self._commit_decision(
                request,
                state,
                decision,
                model_attempts=self._planner_attempts(),
                fallback_reason="{}: {}".format(type(error).__name__, error),
            )

        return self._commit_decision(
            request,
            state,
            decision,
            model_attempts=self._planner_attempts(),
        )

    def _validate_decision(
        self,
        decision: ReplyDecision,
        request: ReplyRequest,
        state: ConversationState,
        evidence: Dict[str, Any],
    ) -> ReplyDecision:
        customer_text = decision.customer_text().strip()
        if not customer_text:
            raise ValueError("customer text cannot be empty")
        if len(customer_text) > 120:
            raise ValueError("customer text cannot exceed 120 characters")

        allowed_knowledge_ids = set(evidence.get("knowledge_ids") or [])
        unknown_knowledge_ids = set(decision.knowledge_ids) - allowed_knowledge_ids
        if unknown_knowledge_ids:
            raise ValueError(
                "unknown knowledge IDs: {}".format(sorted(unknown_knowledge_ids))
            )

        allowed_memory_ids = set(evidence.get("memory_ids") or [])
        unknown_memory_ids = set(decision.memory_ids) - allowed_memory_ids
        if unknown_memory_ids:
            raise ValueError(
                "unknown memory IDs: {}".format(sorted(unknown_memory_ids))
            )

        protected_state_fields = {"course_key", "last_action", "last_cta_at"}
        if protected_state_fields.intersection(decision.state_updates):
            safe_updates = {
                key: value
                for key, value in decision.state_updates.items()
                if key not in protected_state_fields
            }
            decision = ReplyDecision(
                signal=decision.signal,
                stage=decision.stage,
                action=decision.action,
                answer=decision.answer,
                follow_up=decision.follow_up,
                state_updates=safe_updates,
                knowledge_ids=decision.knowledge_ids,
                memory_ids=decision.memory_ids,
                confidence=decision.confidence,
            )

        if decision.action == ReplyAction.PURCHASE_INSTRUCTION:
            if (
                decision.signal != ConversationSignal.PURCHASE_INTENT
                and decision.stage != SalesStage.READY_TO_BUY
            ):
                raise ValueError(
                    "purchase instruction requires purchase intent or ready-to-buy stage"
                )

        if request.after_sale and decision.action in (
            ReplyAction.SOFT_CALL_TO_ACTION,
            ReplyAction.PURCHASE_INSTRUCTION,
        ):
            raise ValueError("after-sale request cannot use a purchase promotion action")

        if is_repeated_reply(customer_text, request.context):
            return ReplyDecision(
                signal=decision.signal,
                stage=decision.stage,
                action=ReplyAction.REQUEST_CLARIFICATION,
                answer="这点前面已经说明过了，您还想具体确认哪部分呢？",
                state_updates=decision.state_updates,
                knowledge_ids=decision.knowledge_ids,
                memory_ids=decision.memory_ids,
                confidence=decision.confidence,
            )

        if (
            decision.action == ReplyAction.SOFT_CALL_TO_ACTION
            and not cta_allowed(state)
        ):
            follow_up = decision.follow_up
            if any(marker in follow_up for marker in ("拍下", "下单", "购买")):
                follow_up = ""
            return ReplyDecision(
                signal=decision.signal,
                stage=decision.stage,
                action=ReplyAction.ANSWER,
                answer=decision.answer,
                follow_up=follow_up,
                state_updates=decision.state_updates,
                knowledge_ids=decision.knowledge_ids,
                memory_ids=decision.memory_ids,
                confidence=decision.confidence,
            )

        return decision

    def _commit_decision(
        self,
        request: ReplyRequest,
        state: ConversationState,
        decision: ReplyDecision,
        model_attempts: int,
        fallback_reason: str = None,
    ) -> ReplyDecision:
        state.apply_updates(decision.state_updates)
        state.stage = decision.stage
        state.last_action = decision.action
        if decision.action in (
            ReplyAction.SOFT_CALL_TO_ACTION,
            ReplyAction.PURCHASE_INSTRUCTION,
        ):
            state.last_cta_at = datetime.now(timezone.utc).isoformat()

        self.repository.save_state(state)
        audit_id = self.repository.record_audit(
            chat_id=request.chat_id,
            item_id=request.item_id,
            prompt_version=PROMPT_VERSION,
            signal=decision.signal.value,
            stage=decision.stage.value,
            action=decision.action.value,
            knowledge_ids=decision.knowledge_ids,
            memory_ids=decision.memory_ids,
            model_attempts=model_attempts,
            fallback_reason=fallback_reason,
        )
        if self.memory_repository is not None and decision.memory_ids:
            self.memory_repository.record_usage(
                decision.memory_ids,
                request.chat_id,
                audit_id,
            )
        return decision

    def _planner_attempts(self) -> int:
        return max(0, int(getattr(self.planner, "last_attempts", 0)))
