#!/usr/bin/env python3
import argparse
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path
from typing import Any, Dict, Iterable, List


PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from customer_service.message_guard import build_dedupe_key
from customer_service.models import ConversationState, ReplyDecision, ReplyRequest
from customer_service.orchestrator import CustomerServiceOrchestrator
from customer_service.repository import CustomerServiceRepository


STATE_FIELDS = {
    "chat_id",
    "item_id",
    "course_key",
    "slots",
    "resolved_questions",
    "unresolved_questions",
    "objection",
    "purchase_intent",
    "stage",
    "last_action",
    "last_cta_at",
}


def _as_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value]
    return [str(value)]


def evaluate_case(
    case: Dict[str, Any],
    orchestrator: CustomerServiceOrchestrator,
) -> Dict[str, Any]:
    state_payload = dict(case.get("state") or {})
    state_payload.setdefault("chat_id", "replay-chat")
    state_payload.setdefault("item_id", "replay-item")
    state = ConversationState.from_dict({
        key: value for key, value in state_payload.items() if key in STATE_FIELDS
    })
    orchestrator.repository.save_state(state)
    request = ReplyRequest(
        user_msg=str(case.get("message") or ""),
        item_desc=str(state_payload.get("item_desc") or "测试商品"),
        context=list(case.get("context") or []),
        after_sale=bool(state_payload.get("after_sale", False)),
        chat_id=state.chat_id,
        item_id=state.item_id,
        course_key=state.course_key,
    )
    decision = orchestrator.generate(request)
    reply = decision.customer_text()
    failures = []
    if decision.signal.value != case.get("expected_signal"):
        failures.append(
            "signal expected {!r}, got {!r}".format(
                case.get("expected_signal"),
                decision.signal.value,
            )
        )
    if decision.action.value != case.get("expected_action"):
        failures.append(
            "action expected {!r}, got {!r}".format(
                case.get("expected_action"),
                decision.action.value,
            )
        )
    for required in _as_list(case.get("required_text")):
        if required not in reply:
            failures.append("missing required text: {}".format(required))
    for forbidden in _as_list(case.get("forbidden_text")):
        if forbidden and forbidden in reply:
            failures.append("contains forbidden text: {}".format(forbidden))
    return {
        "name": case.get("name", "unnamed"),
        "message": request.user_msg,
        "signal": decision.signal.value,
        "stage": decision.stage.value,
        "action": decision.action.value,
        "reply": reply,
        "knowledge_ids": list(decision.knowledge_ids),
        "memory_ids": list(decision.memory_ids),
        "passed": not failures,
        "failures": failures,
    }


class EmptyEvidenceProvider:
    def search(self, request, state):
        return {
            "knowledge_text": "",
            "memory_text": "",
            "knowledge_ids": [],
            "memory_ids": [],
        }


class OfflinePlanner:
    def __init__(self) -> None:
        self.last_attempts = 0

    def plan(self, user_msg: str, **kwargs) -> ReplyDecision:
        del kwargs
        self.last_attempts = 1
        text = str(user_msg or "")
        if text == "浅奥":
            payload = (
                "provide_information", "matching", "answer",
                "浅奥收到，四年级这套可以继续了解课程内容。",
            )
        elif "解析" in text:
            payload = (
                "inquiry", "answering", "answer", "书里有详细解析。",
            )
        elif "考虑" in text:
            payload = (
                "hesitation", "considering", "ask_objection",
                "可以的，您主要顾虑难度、学习方式还是价格呢？",
            )
        elif "贵" in text:
            payload = (
                "hesitation", "considering", "ask_objection",
                "理解，您主要是预算方面有顾虑吗？我帮您具体看下。",
            )
        elif any(marker in text for marker in ("可以拍", "怎么买", "下单")):
            payload = (
                "purchase_intent", "ready_to_buy", "purchase_instruction",
                "可以，直接在当前商品页拍下即可。",
            )
        elif any(marker in text for marker in ("登不上", "登录")):
            payload = (
                "aftersale", "aftersale", "aftersale_help",
                "您把登录提示或截图发我下，我帮您看。",
            )
        elif "一对一" in text:
            payload = (
                "inquiry", "answering", "request_clarification",
                "课程资料暂未写明这项服务，我帮您确认下。",
            )
        else:
            payload = (
                "inquiry", "answering", "request_clarification",
                "您具体想了解课程哪方面呢？",
            )
        signal, stage, action, answer = payload
        return ReplyDecision.from_dict({
            "signal": signal,
            "stage": stage,
            "action": action,
            "answer": answer,
            "follow_up": "",
            "state_updates": {},
            "knowledge_ids": [],
            "memory_ids": [],
            "confidence": 1.0,
        })


def _build_offline_orchestrator(db_path: str) -> CustomerServiceOrchestrator:
    return CustomerServiceOrchestrator(
        CustomerServiceRepository(db_path),
        OfflinePlanner(),
        EmptyEvidenceProvider(),
    )


def _print_result(result: Dict[str, Any]) -> None:
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


def replay_fixture(path: str) -> int:
    cases = json.loads(Path(path).read_text(encoding="utf-8"))
    all_passed = True
    with tempfile.TemporaryDirectory() as tmpdir:
        orchestrator = _build_offline_orchestrator(
            os.path.join(tmpdir, "fixture-replay.db")
        )
        for case in cases:
            state = case.get("state") or {}
            message_id = state.get("message_id")
            if message_id:
                dedupe_key = build_dedupe_key(
                    message_id,
                    state.get("chat_id", ""),
                    "masked-buyer",
                    state.get("item_id", ""),
                    0,
                    case.get("message", ""),
                )
                decisions = []
                for _ in range(2):
                    if orchestrator.repository.claim_message(
                        dedupe_key,
                        state.get("chat_id", ""),
                    ):
                        decisions.append(evaluate_case(case, orchestrator))
                result = decisions[0]
                if len(decisions) != 1:
                    result["passed"] = False
                    result["failures"].append(
                        "duplicate event produced {} decisions".format(len(decisions))
                    )
            else:
                result = evaluate_case(case, orchestrator)
            _print_result(result)
            all_passed = all_passed and result["passed"]
    return 0 if all_passed else 1


def _mask_identifier(value: Any) -> str:
    text = str(value or "")
    if len(text) <= 6:
        return "***" if text else "—"
    return "{}…{}".format(text[:3], text[-3:])


def _read_messages_read_only(db_path: str, limit: int) -> Iterable[sqlite3.Row]:
    uri = "file:{}?mode=ro".format(Path(db_path).resolve())
    connection = sqlite3.connect(uri, uri=True)
    connection.row_factory = sqlite3.Row
    try:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='messages'"
        ).fetchone()
        if table is None:
            return []
        rows = connection.execute(
            """
            SELECT id, user_id, item_id, role, content, timestamp, chat_id
            FROM messages
            ORDER BY id DESC
            LIMIT ?
            """,
            (max(int(limit) * 10, int(limit)),),
        ).fetchall()
        return list(reversed(rows))
    finally:
        connection.close()


def replay_database(db_path: str, limit: int) -> int:
    if not Path(db_path).exists():
        _print_result({
            "mode": "database",
            "database": str(db_path),
            "message": "数据库不存在，跳过回放",
            "passed": True,
        })
        return 0
    rows = _read_messages_read_only(db_path, limit)
    with tempfile.TemporaryDirectory() as tmpdir:
        orchestrator = _build_offline_orchestrator(
            os.path.join(tmpdir, "database-replay.db")
        )
        contexts: Dict[str, List[Dict[str, str]]] = {}
        emitted = 0
        for row in rows:
            chat_id = str(row["chat_id"] or row["user_id"] or "unknown")
            context = contexts.setdefault(chat_id, [])
            role = str(row["role"] or "")
            content = str(row["content"] or "")
            if role != "user":
                if role in ("assistant", "user"):
                    context.append({"role": role, "content": content})
                continue
            request = ReplyRequest(
                user_msg=content,
                item_desc="",
                context=list(context[-8:]),
                after_sale=False,
                chat_id="replay-{}".format(emitted),
                item_id=str(row["item_id"] or "unknown"),
            )
            decision = orchestrator.generate(request)
            _print_result({
                "message": content,
                "chat": _mask_identifier(chat_id),
                "user": _mask_identifier(row["user_id"]),
                "signal": decision.signal.value,
                "stage": decision.stage.value,
                "action": decision.action.value,
                "reply": decision.customer_text(),
                "knowledge_ids": decision.knowledge_ids,
                "memory_ids": decision.memory_ids,
            })
            context.append({"role": "user", "content": content})
            context.append({
                "role": "assistant",
                "content": decision.customer_text(),
            })
            emitted += 1
            if emitted >= int(limit):
                break
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="离线回放客服对话，不连接闲鱼也不发送消息。"
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--fixture", help="黄金对话 JSON 文件")
    mode.add_argument("--db", help="现有聊天 SQLite 数据库")
    parser.add_argument("--limit", type=int, default=50)
    args = parser.parse_args()
    if args.fixture:
        return replay_fixture(args.fixture)
    return replay_database(args.db, max(1, args.limit))


if __name__ == "__main__":
    raise SystemExit(main())
