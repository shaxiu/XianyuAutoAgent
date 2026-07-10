import os
from pathlib import Path
from typing import Any, Dict

from customer_service.llm_json import JSONChatClient
from customer_service.orchestrator import CustomerServiceOrchestrator
from customer_service.planner import ReplyPlanner
from customer_service.repository import CustomerServiceRepository


class EmptyEvidenceProvider:
    def search(self, request: Any, state: Any) -> Dict[str, Any]:
        del request, state
        return {
            "knowledge_text": "",
            "memory_text": "",
            "knowledge_ids": [],
            "memory_ids": [],
        }


def create_customer_service_repository(db_path: str = None) -> CustomerServiceRepository:
    resolved_path = db_path or os.getenv("CHAT_DB_PATH", "data/chat_history.db")
    return CustomerServiceRepository(resolved_path)


def create_customer_service_orchestrator(
    client: Any,
    repository: CustomerServiceRepository = None,
) -> CustomerServiceOrchestrator:
    resolved_repository = repository or create_customer_service_repository()
    json_client = JSONChatClient(
        client=client,
        model=os.getenv("MODEL_NAME", "qwen-max"),
        timeout_seconds=int(os.getenv("MODEL_TIMEOUT_SECONDS", "20")),
        max_retries=int(os.getenv("MODEL_MAX_RETRIES", "2")),
    )
    planner = ReplyPlanner(
        json_client,
        prompt_path=str(Path(__file__).with_name("prompt.txt")),
    )
    return CustomerServiceOrchestrator(
        repository=resolved_repository,
        planner=planner,
        evidence_provider=EmptyEvidenceProvider(),
    )
