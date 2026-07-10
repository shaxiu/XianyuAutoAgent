import json
import sqlite3
from contextlib import closing, contextmanager
from typing import Iterator, Optional, Sequence, Tuple

from .database import DatabasePath, connect_database
from .models import ConversationState


class CustomerServiceRepository:
    def __init__(self, db_path: DatabasePath = "data/chat_history.db") -> None:
        self.db_path = db_path
        self._initialize_tables()

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        with closing(connect_database(self.db_path)) as connection:
            yield connection

    def _initialize_tables(self) -> None:
        statements = (
            """
            CREATE TABLE IF NOT EXISTS processed_messages (
                dedupe_key TEXT PRIMARY KEY,
                chat_id TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS conversation_states (
                chat_id TEXT PRIMARY KEY,
                item_id TEXT NOT NULL,
                course_key TEXT,
                state_json TEXT NOT NULL,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS reply_audits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                prompt_version TEXT NOT NULL,
                signal TEXT NOT NULL,
                stage TEXT NOT NULL,
                action TEXT NOT NULL,
                knowledge_ids_json TEXT NOT NULL,
                memory_ids_json TEXT NOT NULL,
                model_attempts INTEGER NOT NULL DEFAULT 0,
                fallback_reason TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS agent_metrics (
                name TEXT PRIMARY KEY,
                value INTEGER NOT NULL DEFAULT 0,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """,
        )
        with self._connection() as connection:
            with connection:
                for statement in statements:
                    connection.execute(statement)

    def claim_message(self, dedupe_key: str, chat_id: str) -> bool:
        with self._connection() as connection:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT OR IGNORE INTO processed_messages (dedupe_key, chat_id)
                    VALUES (?, ?)
                    """,
                    (dedupe_key, chat_id),
                )
                claimed = cursor.rowcount == 1
                if not claimed:
                    connection.execute(
                        """
                        INSERT INTO agent_metrics (name, value)
                        VALUES ('duplicate_skipped_count', 1)
                        ON CONFLICT(name) DO UPDATE SET
                            value = value + 1,
                            updated_at = CURRENT_TIMESTAMP
                        """
                    )
        return claimed

    def load_state(self, chat_id: str, item_id: str) -> ConversationState:
        with self._connection() as connection:
            row = connection.execute(
                """
                SELECT state_json
                FROM conversation_states
                WHERE chat_id = ?
                """,
                (chat_id,),
            ).fetchone()

        if row is None:
            return ConversationState(chat_id=chat_id, item_id=item_id)
        return ConversationState.from_dict(json.loads(row["state_json"]))

    def save_state(self, state: ConversationState) -> None:
        state_json = json.dumps(state.to_dict(), ensure_ascii=False)
        with self._connection() as connection:
            with connection:
                connection.execute(
                    """
                    INSERT INTO conversation_states (
                        chat_id,
                        item_id,
                        course_key,
                        state_json
                    ) VALUES (?, ?, ?, ?)
                    ON CONFLICT(chat_id) DO UPDATE SET
                        item_id = excluded.item_id,
                        course_key = excluded.course_key,
                        state_json = excluded.state_json,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    (
                        state.chat_id,
                        state.item_id,
                        state.course_key,
                        state_json,
                    ),
                )

    def record_audit(
        self,
        chat_id: str,
        item_id: str,
        prompt_version: str,
        signal: str,
        stage: str,
        action: str,
        knowledge_ids: Sequence[str],
        memory_ids: Sequence[int],
        model_attempts: int = 0,
        fallback_reason: Optional[str] = None,
    ) -> int:
        knowledge_ids_json = json.dumps(list(knowledge_ids), ensure_ascii=False)
        memory_ids_json = json.dumps(list(memory_ids), ensure_ascii=False)
        with self._connection() as connection:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT INTO reply_audits (
                        chat_id,
                        item_id,
                        prompt_version,
                        signal,
                        stage,
                        action,
                        knowledge_ids_json,
                        memory_ids_json,
                        model_attempts,
                        fallback_reason
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        chat_id,
                        item_id,
                        prompt_version,
                        signal,
                        stage,
                        action,
                        knowledge_ids_json,
                        memory_ids_json,
                        model_attempts,
                        fallback_reason,
                    ),
                )
                row_id = cursor.lastrowid
        return int(row_id)

    def cleanup_processed_messages(self, retention_days: int = 7) -> int:
        modifier = "-{} days".format(retention_days)
        with self._connection() as connection:
            with connection:
                cursor = connection.execute(
                    """
                    DELETE FROM processed_messages
                    WHERE created_at < datetime('now', ?)
                    """,
                    (modifier,),
                )
                deleted_count = cursor.rowcount
        return deleted_count

    def get_reply_audit(self, audit_id: int):
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM reply_audits WHERE id = ?",
                (audit_id,),
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["knowledge_ids"] = json.loads(
            result.pop("knowledge_ids_json")
        )
        result["memory_ids"] = json.loads(result.pop("memory_ids_json"))
        return result

    def get_operational_metrics(self, since_hours: int = 24):
        hours = int(since_hours)
        if hours <= 0:
            raise ValueError("since_hours must be positive")
        modifier = "-{} hours".format(hours)
        with self._connection() as connection:
            audit_counts = connection.execute(
                """
                SELECT
                    COUNT(*) AS reply_count,
                    SUM(CASE
                        WHEN fallback_reason IS NOT NULL
                         AND TRIM(fallback_reason) <> ''
                        THEN 1 ELSE 0 END
                    ) AS fallback_count,
                    SUM(CASE WHEN model_attempts = 0 THEN 1 ELSE 0 END)
                        AS zero_model_call_count,
                    SUM(CASE WHEN memory_ids_json <> '[]' THEN 1 ELSE 0 END)
                        AS memory_assisted_count
                FROM reply_audits
                WHERE created_at >= datetime('now', ?)
                """,
                (modifier,),
            ).fetchone()
            duplicate_row = connection.execute(
                """
                SELECT value
                FROM agent_metrics
                WHERE name = 'duplicate_skipped_count'
                  AND updated_at >= datetime('now', ?)
                """,
                (modifier,),
            ).fetchone()
        return {
            "reply_count": int(audit_counts["reply_count"] or 0),
            "fallback_count": int(audit_counts["fallback_count"] or 0),
            "zero_model_call_count": int(
                audit_counts["zero_model_call_count"] or 0
            ),
            "memory_assisted_count": int(
                audit_counts["memory_assisted_count"] or 0
            ),
            "duplicate_skipped_count": int(duplicate_row["value"])
            if duplicate_row is not None else 0,
        }

    def database_settings(self) -> Tuple[str, int]:
        with self._connection() as connection:
            journal_mode = connection.execute(
                "PRAGMA journal_mode"
            ).fetchone()[0]
            busy_timeout = connection.execute(
                "PRAGMA busy_timeout"
            ).fetchone()[0]
        return str(journal_mode), int(busy_timeout)
