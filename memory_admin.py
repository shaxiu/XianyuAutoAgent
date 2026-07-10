from dotenv import load_dotenv

from customer_service.admin import create_memory_admin_app, validate_admin_bind
from customer_service.factory import AgentV2Config
from customer_service.memory_repository import MemoryRepository


def load_runtime_config(env_path=".env"):
    load_dotenv(dotenv_path=env_path, override=False)
    return AgentV2Config.from_env()


def create_app_from_env(config=None):
    resolved_config = config or load_runtime_config()
    validate_admin_bind(
        resolved_config.memory_admin_host,
        resolved_config.memory_admin_token,
    )
    repository = MemoryRepository(resolved_config.chat_db_path)
    return create_memory_admin_app(
        repository,
        token=resolved_config.memory_admin_token,
    )


if __name__ == "__main__":
    admin_config = load_runtime_config()
    validate_admin_bind(
        admin_config.memory_admin_host,
        admin_config.memory_admin_token,
    )
    app = create_app_from_env(admin_config)
    app.run(
        host=admin_config.memory_admin_host,
        port=admin_config.memory_admin_port,
        debug=False,
    )
