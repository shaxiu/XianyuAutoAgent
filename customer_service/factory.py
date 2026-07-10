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
class AgentV2Config:
    enabled: bool = False
    chat_db_path: str = "data/chat_history.db"
    model_name: str = "qwen-max"
    model_timeout_seconds: int = 20
    model_max_retries: int = 2
    memory_auto_activate_confidence: float = 0.85
    memory_learning_quiet_seconds: int = 5
    memory_admin_host: str = "127.0.0.1"
    memory_admin_port: int = 8765
    memory_admin_token: str = ""
    course_knowledge_dir: str = "data/knowledge"
    legacy_course_knowledge_path: str = "data/course_knowledge.md"
    legacy_course_knowledge_db_path: str = "data/course_knowledge_index.db"

    @classmethod
    def from_env(cls, environ: Dict[str, str] = None) -> "AgentV2Config":
        source = os.environ if environ is None else environ

        def value(name: str, default: str) -> str:
            raw = source.get(name, default)
            return str(raw).strip()

        config = cls(
            enabled=value("AGENT_V2_ENABLED", "False").lower()
            in {"1", "true", "yes", "on"},
            chat_db_path=value("CHAT_DB_PATH", "data/chat_history.db"),
            model_name=value("MODEL_NAME", "qwen-max"),
            model_timeout_seconds=int(value("MODEL_TIMEOUT_SECONDS", "20")),
            model_max_retries=int(value("MODEL_MAX_RETRIES", "2")),
            memory_auto_activate_confidence=float(
                value("MEMORY_AUTO_ACTIVATE_CONFIDENCE", "0.85")
            ),
            memory_learning_quiet_seconds=int(
                value("MEMORY_LEARNING_QUIET_SECONDS", "5")
            ),
            memory_admin_host=value("MEMORY_ADMIN_HOST", "127.0.0.1"),
            memory_admin_port=int(value("MEMORY_ADMIN_PORT", "8765")),
            memory_admin_token=value("MEMORY_ADMIN_TOKEN", ""),
            course_knowledge_dir=value(
                "COURSE_KNOWLEDGE_DIR", "data/knowledge"
            ),
            legacy_course_knowledge_path=value(
                "COURSE_KNOWLEDGE_PATH", "data/course_knowledge.md"
            ),
            legacy_course_knowledge_db_path=value(
                "COURSE_KNOWLEDGE_DB_PATH",
                "data/course_knowledge_index.db",
            ),
        )
        if config.model_timeout_seconds <= 0:
            raise ValueError("MODEL_TIMEOUT_SECONDS must be positive")
        if config.model_max_retries < 0:
            raise ValueError("MODEL_MAX_RETRIES cannot be negative")
        if not 0 <= config.memory_auto_activate_confidence <= 1:
            raise ValueError(
                "MEMORY_AUTO_ACTIVATE_CONFIDENCE must be between 0 and 1"
            )
        if config.memory_learning_quiet_seconds < 0:
            raise ValueError("MEMORY_LEARNING_QUIET_SECONDS cannot be negative")
        if not 1 <= config.memory_admin_port <= 65535:
            raise ValueError("MEMORY_ADMIN_PORT must be between 1 and 65535")
        return config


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


def create_customer_service_repository(
    db_path: str = None,
    config: AgentV2Config = None,
) -> CustomerServiceRepository:
    resolved_config = config or AgentV2Config.from_env()
    resolved_path = db_path or resolved_config.chat_db_path
    return CustomerServiceRepository(resolved_path)


def create_customer_service_orchestrator(
    client: Any,
    repository: CustomerServiceRepository = None,
    config: AgentV2Config = None,
) -> CustomerServiceOrchestrator:
    return create_agent_v2_components(
        client,
        repository,
        config=config,
    ).orchestrator


def create_agent_v2_components(
    client: Any,
    repository: CustomerServiceRepository = None,
    config: AgentV2Config = None,
) -> AgentV2Components:
    resolved_config = config or AgentV2Config.from_env()
    resolved_repository = repository or create_customer_service_repository(
        config=resolved_config
    )
    memory_repository = MemoryRepository(resolved_repository.db_path)
    fallback_index = CourseKnowledgeIndex(
        md_path=resolved_config.legacy_course_knowledge_path,
        db_path=resolved_config.legacy_course_knowledge_db_path,
    )
    course_library = CourseLibrary(
        knowledge_dir=resolved_config.course_knowledge_dir,
        db_path=resolved_repository.db_path,
        fallback_index=fallback_index,
    )
    planner_client = JSONChatClient(
        client=client,
        model=resolved_config.model_name,
        timeout_seconds=resolved_config.model_timeout_seconds,
        max_retries=resolved_config.model_max_retries,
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
    quiet_seconds = resolved_config.memory_learning_quiet_seconds
    manual_learning_queue = ManualLearningQueue(
        memory_repository,
        quiet_seconds=quiet_seconds,
    )
    distillation_client = JSONChatClient(
        client=client,
        model=resolved_config.model_name,
        timeout_seconds=resolved_config.model_timeout_seconds,
        max_retries=resolved_config.model_max_retries,
    )
    memory_distiller = MemoryDistiller(
        memory_repository,
        distillation_client,
        auto_activate_confidence=(
            resolved_config.memory_auto_activate_confidence
        ),
        quiet_seconds=quiet_seconds,
    )
    return AgentV2Components(
        orchestrator=orchestrator,
        manual_learning_queue=manual_learning_queue,
        memory_distiller=memory_distiller,
    )
