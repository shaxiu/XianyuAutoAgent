import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict

from course_knowledge import CourseKnowledgeIndex
from customer_service.course_library import CourseLibrary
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
    def __init__(
        self,
        memory_retriever: MemoryRetriever,
        course_library: CourseLibrary = None,
    ) -> None:
        self.memory_retriever = memory_retriever
        self.course_library = course_library

    def search(self, request: Any, state: Any) -> Dict[str, Any]:
        if self.course_library is not None:
            knowledge = self.course_library.retrieve(
                item_id=request.item_id or state.item_id,
                item_desc=request.item_desc,
                query=request.user_msg,
            )
            course_key = knowledge.course_key or state.course_key or request.course_key
        else:
            knowledge = None
            course_key = state.course_key or request.course_key
        result = self.memory_retriever.retrieve(
            item_id=request.item_id or state.item_id,
            course_key=course_key,
            query=request.user_msg,
        )
        return {
            "knowledge_text": knowledge.text if knowledge is not None else "",
            "memory_text": result.text,
            "knowledge_ids": (
                knowledge.knowledge_ids if knowledge is not None else []
            ),
            "memory_ids": result.memory_ids,
            "course_key": course_key,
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
    knowledge_dir = os.getenv("COURSE_KNOWLEDGE_DIR", "data/knowledge")
    fallback_index = CourseKnowledgeIndex(
        md_path=os.getenv("COURSE_KNOWLEDGE_PATH", "data/course_knowledge.md"),
        db_path=os.getenv(
            "COURSE_KNOWLEDGE_DB_PATH",
            "data/course_knowledge_index.db",
        ),
    )
    course_library = CourseLibrary(
        knowledge_dir=knowledge_dir,
        db_path=resolved_repository.db_path,
        fallback_index=fallback_index,
    )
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
            MemoryRetriever(memory_repository),
            course_library=course_library,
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
