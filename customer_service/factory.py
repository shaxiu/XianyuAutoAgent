import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict

from customer_service.llm_json import JSONChatClient
from customer_service.manual_learning import ManualLearningQueue, MemoryDistiller
from customer_service.memory_repository import MemoryRepository
from customer_service.memory_retriever import MemoryRetriever
from customer_service.orchestrator import CustomerServiceOrchestrator
from customer_service.planner import ReplyPlanner
from customer_service.repository import CustomerServiceRepository


@dataclass(frozen=True)
class AgentV2Components:
    orchestrator: CustomerServiceOrchestrator
    manual_learning_queue: ManualLearningQueue
    memory_distiller: MemoryDistiller


class CombinedEvidenceProvider:
    def __init__(self, memory_retriever: MemoryRetriever) -> None:
        self.memory_retriever = memory_retriever

    def search(self, request: Any, state: Any) -> Dict[str, Any]:
        result = self.memory_retriever.retrieve(
            item_id=request.item_id or state.item_id,
            course_key=state.course_key or request.course_key,
            query=request.user_msg,
        )
        return {
            "knowledge_text": "",
            "memory_text": result.text,
            "knowledge_ids": [],
            "memory_ids": result.memory_ids,
        }


def create_customer_service_repository(db_path: str = None) -> CustomerServiceRepository:
    resolved_path = db_path or os.getenv("CHAT_DB_PATH", "data/chat_history.db")
    return CustomerServiceRepository(resolved_path)


def create_customer_service_orchestrator(
    client: Any,
    repository: CustomerServiceRepository = None,
) -> CustomerServiceOrchestrator:
    return create_agent_v2_components(client, repository).orchestrator


def create_agent_v2_components(
    client: Any,
    repository: CustomerServiceRepository = None,
) -> AgentV2Components:
    resolved_repository = repository or create_customer_service_repository()
    memory_repository = MemoryRepository(resolved_repository.db_path)
    planner_client = JSONChatClient(
        client=client,
        model=os.getenv("MODEL_NAME", "qwen-max"),
        timeout_seconds=int(os.getenv("MODEL_TIMEOUT_SECONDS", "20")),
        max_retries=int(os.getenv("MODEL_MAX_RETRIES", "2")),
    )
    planner = ReplyPlanner(
        planner_client,
        prompt_path=str(Path(__file__).with_name("prompt.txt")),
    )
    orchestrator = CustomerServiceOrchestrator(
        repository=resolved_repository,
        planner=planner,
        evidence_provider=CombinedEvidenceProvider(
            MemoryRetriever(memory_repository)
        ),
        memory_repository=memory_repository,
    )
    quiet_seconds = int(os.getenv("MEMORY_LEARNING_QUIET_SECONDS", "5"))
    manual_learning_queue = ManualLearningQueue(
        memory_repository,
        quiet_seconds=quiet_seconds,
    )
    distillation_client = JSONChatClient(
        client=client,
        model=os.getenv("MODEL_NAME", "qwen-max"),
        timeout_seconds=int(os.getenv("MODEL_TIMEOUT_SECONDS", "20")),
        max_retries=int(os.getenv("MODEL_MAX_RETRIES", "2")),
    )
    memory_distiller = MemoryDistiller(
        memory_repository,
        distillation_client,
        auto_activate_confidence=float(
            os.getenv("MEMORY_AUTO_ACTIVATE_CONFIDENCE", "0.85")
        ),
        quiet_seconds=quiet_seconds,
    )
    return AgentV2Components(
        orchestrator=orchestrator,
        manual_learning_queue=manual_learning_queue,
        memory_distiller=memory_distiller,
    )
