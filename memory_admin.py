import os

from customer_service.admin import create_memory_admin_app, validate_admin_bind
from customer_service.memory_repository import MemoryRepository


def create_app_from_env():
    host = os.getenv("MEMORY_ADMIN_HOST", "127.0.0.1")
    token = os.getenv("MEMORY_ADMIN_TOKEN", "")
    validate_admin_bind(host, token)
    repository = MemoryRepository(
        os.getenv("CHAT_DB_PATH", "data/chat_history.db")
    )
    return create_memory_admin_app(repository, token=token)


if __name__ == "__main__":
    admin_host = os.getenv("MEMORY_ADMIN_HOST", "127.0.0.1")
    admin_port = int(os.getenv("MEMORY_ADMIN_PORT", "8765"))
    admin_token = os.getenv("MEMORY_ADMIN_TOKEN", "")
    validate_admin_bind(admin_host, admin_token)
    app = create_app_from_env()
    app.run(host=admin_host, port=admin_port, debug=False)
