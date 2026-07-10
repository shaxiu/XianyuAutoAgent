import json
import re
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional

from customer_service.database import DatabasePath, connect_database
from customer_service.memory_models import AgentMemory, ManualLearningJob


class MemoryRepository:
    VALID_SCOPES = {"item", "course", "global"}
    VALID_STATUSES = {"active", "pending", "disabled"}
    VALID_VOLATILITIES = {"stable", "time_sensitive"}
    VALID_MEMORY_KINDS = {"fact", "strategy", "reference_reply", "style"}

    UPDATE_COLUMNS = {
        "course_key": "course_key",
        "item_id": "item_id",
        "source_chat_id": "source_chat_id",
        "source_customer_messages": "source_customer_messages_json",
        "source_seller_reply": "source_seller_reply",
        "question_type": "question_type",
        "memory_kind": "memory_kind",
        "facts": "facts_json",
        "unknowns": "unknowns_json",
        "conditions": "conditions_json",
        "strategy": "strategy",
        "reference_reply": "reference_reply",
        "scope": "scope",
        "volatility": "volatility",
        "status": "status",
        "confidence": "confidence",
        "expires_at": "expires_at",
    }
    JSON_FIELDS = {
        "source_customer_messages",
        "facts",
        "unknowns",
        "conditions",
    }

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
            CREATE TABLE IF NOT EXISTS agent_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                course_key TEXT,
                item_id TEXT NOT NULL,
                source_chat_id TEXT NOT NULL,
                source_customer_messages_json TEXT NOT NULL,
                source_seller_reply TEXT NOT NULL,
                question_type TEXT NOT NULL,
                memory_kind TEXT NOT NULL,
                facts_json TEXT NOT NULL,
                unknowns_json TEXT NOT NULL,
                conditions_json TEXT NOT NULL,
                strategy TEXT NOT NULL,
                reference_reply TEXT NOT NULL,
                scope TEXT NOT NULL,
                volatility TEXT NOT NULL,
                status TEXT NOT NULL,
                confidence REAL NOT NULL,
                expires_at DATETIME,
                usage_count INTEGER NOT NULL DEFAULT 0,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                last_used_at DATETIME
            )
            """,
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS agent_memories_fts USING fts5(
                memory_id UNINDEXED,
                searchable_text,
                tokenize='unicode61'
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS manual_learning_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id TEXT NOT NULL,
                item_id TEXT NOT NULL,
                course_key TEXT,
                customer_messages_json TEXT NOT NULL,
                seller_fragments_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'collecting',
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS memory_usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                memory_id INTEGER NOT NULL,
                chat_id TEXT NOT NULL,
                reply_audit_id INTEGER,
                used_at DATETIME DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(memory_id) REFERENCES agent_memories(id)
            )
            """,
        )
        with self._connection() as connection:
            with connection:
                for statement in statements:
                    connection.execute(statement)

    def insert_memory(self, memory: AgentMemory) -> int:
        self._validate_memory(memory)
        with self._connection() as connection:
            with connection:
                cursor = connection.execute(
                    """
                    INSERT INTO agent_memories (
                        course_key,
                        item_id,
                        source_chat_id,
                        source_customer_messages_json,
                        source_seller_reply,
                        question_type,
                        memory_kind,
                        facts_json,
                        unknowns_json,
                        conditions_json,
                        strategy,
                        reference_reply,
                        scope,
                        volatility,
                        status,
                        confidence,
                        expires_at,
                        usage_count,
                        last_used_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    self._memory_values(memory),
                )
                memory_id = int(cursor.lastrowid)
                self._replace_fts(connection, memory_id, memory)
        return memory_id

    def get_memory(self, memory_id: int) -> Optional[AgentMemory]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM agent_memories WHERE id = ?",
                (memory_id,),
            ).fetchone()
        return self._row_to_memory(row) if row is not None else None

    def list_memories(
        self,
        query: str = "",
        status: str = None,
        course_key: str = None,
        item_id: str = None,
        question_type: str = None,
        scope: str = None,
        volatility: str = None,
        limit: int = 100,
        offset: int = 0,
    ) -> List[AgentMemory]:
        conditions = []
        parameters: List[Any] = []
        join = ""
        if query:
            join = (
                " JOIN agent_memories_fts fts"
                " ON CAST(fts.memory_id AS INTEGER) = memories.id"
            )
            conditions.append("fts.searchable_text LIKE ?")
            parameters.append("%{}%".format(query))
        for column, value in (
            ("status", status),
            ("course_key", course_key),
            ("item_id", item_id),
            ("question_type", question_type),
            ("scope", scope),
            ("volatility", volatility),
        ):
            if value is not None:
                conditions.append("memories.{} = ?".format(column))
                parameters.append(value)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        parameters.extend((int(limit), int(offset)))
        sql = (
            "SELECT memories.* FROM agent_memories memories"
            + join
            + where
            + " ORDER BY memories.updated_at DESC, memories.id DESC LIMIT ? OFFSET ?"
        )
        with self._connection() as connection:
            rows = connection.execute(sql, parameters).fetchall()
        return [self._row_to_memory(row) for row in rows]

    def count_memories(
        self,
        query: str = "",
        status: str = None,
        course_key: str = None,
        item_id: str = None,
        question_type: str = None,
        scope: str = None,
        volatility: str = None,
    ) -> int:
        conditions = []
        parameters: List[Any] = []
        join = ""
        if query:
            join = (
                " JOIN agent_memories_fts fts"
                " ON CAST(fts.memory_id AS INTEGER) = memories.id"
            )
            conditions.append("fts.searchable_text LIKE ?")
            parameters.append("%{}%".format(query))
        for column, value in (
            ("status", status),
            ("course_key", course_key),
            ("item_id", item_id),
            ("question_type", question_type),
            ("scope", scope),
            ("volatility", volatility),
        ):
            if value is not None:
                conditions.append("memories.{} = ?".format(column))
                parameters.append(value)
        where = " WHERE " + " AND ".join(conditions) if conditions else ""
        with self._connection() as connection:
            row = connection.execute(
                "SELECT COUNT(DISTINCT memories.id) "
                "FROM agent_memories memories" + join + where,
                parameters,
            ).fetchone()
        return int(row[0])

    def update_memory(self, memory_id: int, **updates: Any) -> bool:
        if not updates:
            return False
        unknown_fields = set(updates) - set(self.UPDATE_COLUMNS)
        if unknown_fields:
            raise ValueError("unsupported memory fields: {}".format(sorted(unknown_fields)))
        current = self.get_memory(memory_id)
        if current is None:
            return False
        candidate = replace(current, **updates)
        self._validate_memory(candidate)

        assignments = []
        values = []
        for field_name, value in updates.items():
            assignments.append("{} = ?".format(self.UPDATE_COLUMNS[field_name]))
            if field_name in self.JSON_FIELDS:
                value = json.dumps(value, ensure_ascii=False)
            values.append(value)
        assignments.append("updated_at = CURRENT_TIMESTAMP")
        values.append(memory_id)

        with self._connection() as connection:
            with connection:
                cursor = connection.execute(
                    "UPDATE agent_memories SET {} WHERE id = ?".format(
                        ", ".join(assignments)
                    ),
                    values,
                )
                if cursor.rowcount != 1:
                    return False
                self._replace_fts(connection, memory_id, candidate)
        return True

    def set_status(self, memory_id: int, status: str) -> bool:
        self._validate_choice("status", status, self.VALID_STATUSES)
        return self.update_memory(memory_id, status=status)

    def delete_memory(self, memory_id: int) -> bool:
        with self._connection() as connection:
            with connection:
                connection.execute(
                    "DELETE FROM memory_usage WHERE memory_id = ?",
                    (memory_id,),
                )
                connection.execute(
                    "DELETE FROM agent_memories_fts WHERE memory_id = ?",
                    (str(memory_id),),
                )
                cursor = connection.execute(
                    "DELETE FROM agent_memories WHERE id = ?",
                    (memory_id,),
                )
                return cursor.rowcount == 1

    def merge_memories(self, source_id: int, target_id: int) -> int:
        if int(source_id) == int(target_id):
            raise ValueError("source and target memory must be different")
        with self._connection() as connection:
            with connection:
                source_row = connection.execute(
                    "SELECT * FROM agent_memories WHERE id = ?",
                    (source_id,),
                ).fetchone()
                target_row = connection.execute(
                    "SELECT * FROM agent_memories WHERE id = ?",
                    (target_id,),
                ).fetchone()
                if source_row is None or target_row is None:
                    raise KeyError("memory not found")
                if (
                    source_row["course_key"] != target_row["course_key"]
                    or source_row["question_type"] != target_row["question_type"]
                ):
                    raise ValueError(
                        "memories must share course_key and question_type"
                    )

                target_messages = json.loads(
                    target_row["source_customer_messages_json"]
                )
                source_messages = json.loads(
                    source_row["source_customer_messages_json"]
                )
                merged_messages = list(dict.fromkeys(
                    target_messages + source_messages
                ))
                replies = [
                    str(target_row["source_seller_reply"] or "").strip(),
                    str(source_row["source_seller_reply"] or "").strip(),
                ]
                merged_reply = "\n\n".join(
                    dict.fromkeys(reply for reply in replies if reply)
                )
                used_times = [
                    value for value in (
                        target_row["last_used_at"],
                        source_row["last_used_at"],
                    )
                    if value
                ]
                last_used_at = max(used_times) if used_times else None

                connection.execute(
                    """
                    UPDATE agent_memories
                    SET source_customer_messages_json = ?,
                        source_seller_reply = ?,
                        usage_count = ?,
                        last_used_at = ?,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                    """,
                    (
                        json.dumps(merged_messages, ensure_ascii=False),
                        merged_reply,
                        int(target_row["usage_count"])
                        + int(source_row["usage_count"]),
                        last_used_at,
                        target_id,
                    ),
                )
                connection.execute(
                    "UPDATE memory_usage SET memory_id = ? WHERE memory_id = ?",
                    (target_id, source_id),
                )
                connection.execute(
                    "DELETE FROM agent_memories_fts WHERE memory_id = ?",
                    (str(source_id),),
                )
                connection.execute(
                    "DELETE FROM agent_memories WHERE id = ?",
                    (source_id,),
                )
                merged_row = connection.execute(
                    "SELECT * FROM agent_memories WHERE id = ?",
                    (target_id,),
                ).fetchone()
                self._replace_fts(
                    connection,
                    int(target_id),
                    self._row_to_memory(merged_row),
                )
        return int(target_id)

    def list_memory_usage(self, memory_id: int) -> List[Dict[str, Any]]:
        with self._connection() as connection:
            try:
                rows = connection.execute(
                    """
                    SELECT
                        usage.id,
                        usage.memory_id,
                        usage.chat_id,
                        usage.reply_audit_id,
                        usage.used_at,
                        audits.action AS audit_action
                    FROM memory_usage usage
                    LEFT JOIN reply_audits audits
                      ON audits.id = usage.reply_audit_id
                    WHERE usage.memory_id = ?
                    ORDER BY usage.used_at ASC, usage.id ASC
                    """,
                    (memory_id,),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = connection.execute(
                    """
                    SELECT
                        id,
                        memory_id,
                        chat_id,
                        reply_audit_id,
                        used_at,
                        NULL AS audit_action
                    FROM memory_usage
                    WHERE memory_id = ?
                    ORDER BY used_at ASC, id ASC
                    """,
                    (memory_id,),
                ).fetchall()
        return [dict(row) for row in rows]

    def find_active_conflicts(
        self,
        course_key: Optional[str],
        question_type: str,
        facts: Dict[str, Any],
    ) -> List[AgentMemory]:
        if not facts:
            return []
        if course_key is None:
            course_condition = "course_key IS NULL"
            parameters = [question_type]
        else:
            course_condition = "course_key = ?"
            parameters = [course_key, question_type]
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT *
                FROM agent_memories
                WHERE {}
                  AND question_type = ?
                  AND status = 'active'
                ORDER BY updated_at DESC, id DESC
                """.format(course_condition),
                parameters,
            ).fetchall()

        conflicts = []
        for row in rows:
            memory = self._row_to_memory(row)
            if any(
                key in memory.facts and memory.facts[key] != value
                for key, value in facts.items()
            ):
                conflicts.append(memory)
        return conflicts

    def append_or_create_learning_job(
        self,
        chat_id: str,
        item_id: str,
        course_key: Optional[str],
        customer_messages: List[str],
        seller_fragment: str,
        now: datetime,
        quiet_seconds: int,
    ) -> int:
        customer_messages_json = json.dumps(customer_messages, ensure_ascii=False)
        now_text = self._datetime_text(now)
        with self._connection() as connection:
            with connection:
                row = connection.execute(
                    """
                    SELECT *
                    FROM manual_learning_jobs
                    WHERE chat_id = ?
                      AND item_id = ?
                      AND status = 'collecting'
                      AND customer_messages_json = ?
                    ORDER BY updated_at DESC, id DESC
                    LIMIT 1
                    """,
                    (chat_id, item_id, customer_messages_json),
                ).fetchone()

                if row is not None:
                    updated_at = datetime.fromisoformat(row["updated_at"])
                    elapsed = self._database_datetime(now) - updated_at
                    if 0 <= elapsed.total_seconds() <= quiet_seconds:
                        fragments = json.loads(row["seller_fragments_json"])
                        fragments.append(seller_fragment)
                        connection.execute(
                            """
                            UPDATE manual_learning_jobs
                            SET course_key = COALESCE(course_key, ?),
                                seller_fragments_json = ?,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                course_key,
                                json.dumps(fragments, ensure_ascii=False),
                                now_text,
                                row["id"],
                            ),
                        )
                        return int(row["id"])

                cursor = connection.execute(
                    """
                    INSERT INTO manual_learning_jobs (
                        chat_id,
                        item_id,
                        course_key,
                        customer_messages_json,
                        seller_fragments_json,
                        status,
                        updated_at
                    ) VALUES (?, ?, ?, ?, ?, 'collecting', ?)
                    """,
                    (
                        chat_id,
                        item_id,
                        course_key,
                        customer_messages_json,
                        json.dumps([seller_fragment], ensure_ascii=False),
                        now_text,
                    ),
                )
                return int(cursor.lastrowid)

    def get_learning_job(self, job_id: int) -> Optional[ManualLearningJob]:
        with self._connection() as connection:
            row = connection.execute(
                "SELECT * FROM manual_learning_jobs WHERE id = ?",
                (job_id,),
            ).fetchone()
        if row is None:
            return None
        return self._row_to_learning_job(row)

    def append_learning_job_fragment(
        self,
        chat_id: str,
        item_id: str,
        course_key: Optional[str],
        seller_fragment: str,
        now: datetime,
        quiet_seconds: int,
    ) -> Optional[int]:
        now_value = self._database_datetime(now)
        now_text = self._datetime_text(now_value)
        with self._connection() as connection:
            with connection:
                row = connection.execute(
                    """
                    SELECT *
                    FROM manual_learning_jobs
                    WHERE chat_id = ?
                      AND item_id = ?
                      AND status = 'collecting'
                    ORDER BY updated_at DESC, id DESC
                    LIMIT 1
                    """,
                    (chat_id, item_id),
                ).fetchone()
                if row is None:
                    return None
                updated_at = datetime.fromisoformat(row["updated_at"])
                elapsed = now_value - updated_at
                if not 0 <= elapsed.total_seconds() <= int(quiet_seconds):
                    return None
                fragments = json.loads(row["seller_fragments_json"])
                fragments.append(seller_fragment)
                connection.execute(
                    """
                    UPDATE manual_learning_jobs
                    SET course_key = COALESCE(course_key, ?),
                        seller_fragments_json = ?,
                        updated_at = ?
                    WHERE id = ? AND status = 'collecting'
                    """,
                    (
                        course_key,
                        json.dumps(fragments, ensure_ascii=False),
                        now_text,
                        row["id"],
                    ),
                )
                return int(row["id"])

    def claim_ready_learning_jobs(
        self,
        now: datetime,
        quiet_seconds: int,
        limit: int,
    ) -> List[ManualLearningJob]:
        now_value = self._database_datetime(now)
        threshold = now_value - timedelta(seconds=int(quiet_seconds))
        now_text = self._datetime_text(now_value)
        threshold_text = self._datetime_text(threshold)
        with self._connection() as connection:
            try:
                connection.execute("BEGIN IMMEDIATE")
                rows = connection.execute(
                    """
                    SELECT *
                    FROM manual_learning_jobs
                    WHERE status = 'collecting'
                      AND updated_at <= ?
                    ORDER BY updated_at ASC, id ASC
                    LIMIT ?
                    """,
                    (threshold_text, int(limit)),
                ).fetchall()
                job_ids = [int(row["id"]) for row in rows]
                if job_ids:
                    placeholders = ",".join("?" for _ in job_ids)
                    connection.execute(
                        """
                        UPDATE manual_learning_jobs
                        SET status = 'processing',
                            updated_at = ?
                        WHERE status = 'collecting'
                          AND id IN ({})
                        """.format(placeholders),
                        [now_text] + job_ids,
                    )
                    claimed_rows = connection.execute(
                        "SELECT * FROM manual_learning_jobs "
                        "WHERE id IN ({}) ORDER BY id ASC".format(placeholders),
                        job_ids,
                    ).fetchall()
                else:
                    claimed_rows = []
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return [self._row_to_learning_job(row) for row in claimed_rows]

    def complete_learning_job(
        self,
        job_id: int,
        now: datetime = None,
    ) -> bool:
        updated_at = self._datetime_text(now or datetime.utcnow())
        with self._connection() as connection:
            with connection:
                cursor = connection.execute(
                    """
                    UPDATE manual_learning_jobs
                    SET status = 'completed',
                        last_error = NULL,
                        updated_at = ?
                    WHERE id = ? AND status = 'processing'
                    """,
                    (updated_at, job_id),
                )
                return cursor.rowcount == 1

    def fail_learning_job(
        self,
        job_id: int,
        error: str,
        now: datetime = None,
    ) -> bool:
        updated_at = self._datetime_text(now or datetime.utcnow())
        with self._connection() as connection:
            with connection:
                row = connection.execute(
                    """
                    SELECT attempts
                    FROM manual_learning_jobs
                    WHERE id = ? AND status = 'processing'
                    """,
                    (job_id,),
                ).fetchone()
                if row is None:
                    return False
                attempts = int(row["attempts"]) + 1
                status = "failed" if attempts >= 3 else "collecting"
                connection.execute(
                    """
                    UPDATE manual_learning_jobs
                    SET status = ?,
                        attempts = ?,
                        last_error = ?,
                        updated_at = ?
                    WHERE id = ? AND status = 'processing'
                    """,
                    (status, attempts, str(error)[:2000], updated_at, job_id),
                )
                return True

    def search_active_memories(
        self,
        item_id: str,
        course_key: Optional[str],
        query: str,
        question_type: Optional[str] = None,
        limit: int = 20,
        now: datetime = None,
    ) -> List[AgentMemory]:
        with self._connection() as connection:
            rows = connection.execute(
                """
                SELECT memories.*, fts.searchable_text
                FROM agent_memories memories
                LEFT JOIN agent_memories_fts fts
                  ON CAST(fts.memory_id AS INTEGER) = memories.id
                WHERE memories.status = 'active'
                  AND (
                    memories.expires_at IS NULL
                    OR memories.expires_at > CURRENT_TIMESTAMP
                  )
                  AND (
                    (memories.scope = 'item' AND memories.item_id = ?)
                    OR (
                        memories.scope = 'course'
                        AND memories.course_key = ?
                    )
                    OR memories.scope = 'global'
                  )
                """,
                (item_id, course_key),
            ).fetchall()

        terms = self._search_terms(query)
        current = self._database_datetime(now or datetime.utcnow())
        scored = []
        for row in rows:
            memory = self._row_to_memory(row)
            if memory.scope == "item":
                score = 30
            elif memory.scope == "course":
                score = 20
            else:
                score = 10
            if question_type and memory.question_type == question_type:
                score += 20
            searchable = str(row["searchable_text"] or "").lower()
            score += sum(5 for term in terms if term in searchable)
            try:
                updated_at = datetime.fromisoformat(memory.updated_at)
            except (TypeError, ValueError):
                updated_at = None
            if updated_at is not None:
                age = current - self._database_datetime(updated_at)
                if timedelta(0) <= age <= timedelta(days=90):
                    score += 3
            scored.append((score, memory.updated_at or "", memory.id or 0, memory))

        scored.sort(key=lambda entry: entry[:3], reverse=True)
        return [entry[3] for entry in scored[: int(limit)]]

    def record_usage(
        self,
        memory_ids: List[int],
        chat_id: str,
        reply_audit_id: Optional[int],
    ) -> int:
        unique_ids = list(dict.fromkeys(int(memory_id) for memory_id in memory_ids))
        if not unique_ids:
            return 0
        with self._connection() as connection:
            with connection:
                for memory_id in unique_ids:
                    cursor = connection.execute(
                        """
                        UPDATE agent_memories
                        SET usage_count = usage_count + 1,
                            last_used_at = CURRENT_TIMESTAMP
                        WHERE id = ?
                        """,
                        (memory_id,),
                    )
                    if cursor.rowcount != 1:
                        raise ValueError("unknown memory ID: {}".format(memory_id))
                    connection.execute(
                        """
                        INSERT INTO memory_usage (
                            memory_id,
                            chat_id,
                            reply_audit_id
                        ) VALUES (?, ?, ?)
                        """,
                        (memory_id, chat_id, reply_audit_id),
                    )
        return len(unique_ids)

    def _validate_memory(self, memory: AgentMemory) -> None:
        if not isinstance(memory, AgentMemory):
            raise ValueError("memory must be an AgentMemory")
        self._validate_choice("scope", memory.scope, self.VALID_SCOPES)
        self._validate_choice("status", memory.status, self.VALID_STATUSES)
        self._validate_choice(
            "volatility",
            memory.volatility,
            self.VALID_VOLATILITIES,
        )
        self._validate_choice(
            "memory_kind",
            memory.memory_kind,
            self.VALID_MEMORY_KINDS,
        )
        if memory.scope == "course" and not str(memory.course_key or "").strip():
            raise ValueError("course-scoped memory requires course_key")

    @staticmethod
    def _validate_choice(field_name: str, value: str, allowed: set) -> None:
        if value not in allowed:
            raise ValueError(
                "invalid {}: {!r}; allowed: {}".format(
                    field_name,
                    value,
                    sorted(allowed),
                )
            )

    def _memory_values(self, memory: AgentMemory) -> tuple:
        return (
            memory.course_key,
            memory.item_id,
            memory.source_chat_id,
            json.dumps(memory.source_customer_messages, ensure_ascii=False),
            memory.source_seller_reply,
            memory.question_type,
            memory.memory_kind,
            json.dumps(memory.facts, ensure_ascii=False),
            json.dumps(memory.unknowns, ensure_ascii=False),
            json.dumps(memory.conditions, ensure_ascii=False),
            memory.strategy,
            memory.reference_reply,
            memory.scope,
            memory.volatility,
            memory.status,
            memory.confidence,
            memory.expires_at,
            memory.usage_count,
            memory.last_used_at,
        )

    def _replace_fts(
        self,
        connection: sqlite3.Connection,
        memory_id: int,
        memory: AgentMemory,
    ) -> None:
        connection.execute(
            "DELETE FROM agent_memories_fts WHERE memory_id = ?",
            (str(memory_id),),
        )
        searchable_text = "\n".join([
            memory.question_type,
            " ".join(memory.source_customer_messages),
            json.dumps(memory.facts, ensure_ascii=False),
            json.dumps(memory.unknowns, ensure_ascii=False),
            json.dumps(memory.conditions, ensure_ascii=False),
            memory.strategy,
            memory.reference_reply,
        ])
        connection.execute(
            """
            INSERT INTO agent_memories_fts (memory_id, searchable_text)
            VALUES (?, ?)
            """,
            (str(memory_id), searchable_text),
        )

    @staticmethod
    def _database_datetime(value: datetime) -> datetime:
        if value.tzinfo is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    @classmethod
    def _datetime_text(cls, value: datetime) -> str:
        return cls._database_datetime(value).isoformat(
            sep=" ",
            timespec="microseconds",
        )

    @staticmethod
    def _search_terms(query: str) -> List[str]:
        raw = str(query or "").lower()
        terms = set(re.findall(r"[a-z0-9_]{2,}", raw))
        stop_terms = {
            "这个",
            "那个",
            "这套",
            "可以",
            "怎么",
            "什么",
            "有没有",
        }
        for sequence in re.findall(r"[\u4e00-\u9fff]{2,}", raw):
            if sequence not in stop_terms:
                terms.add(sequence)
            for size in range(2, min(4, len(sequence)) + 1):
                for index in range(len(sequence) - size + 1):
                    term = sequence[index:index + size]
                    if term not in stop_terms:
                        terms.add(term)
        return sorted(terms, key=lambda term: (-len(term), term))[:30]

    @staticmethod
    def _row_to_memory(row: sqlite3.Row) -> AgentMemory:
        return AgentMemory(
            id=int(row["id"]),
            course_key=row["course_key"],
            item_id=row["item_id"],
            source_chat_id=row["source_chat_id"],
            source_customer_messages=json.loads(row["source_customer_messages_json"]),
            source_seller_reply=row["source_seller_reply"],
            question_type=row["question_type"],
            memory_kind=row["memory_kind"],
            facts=json.loads(row["facts_json"]),
            unknowns=json.loads(row["unknowns_json"]),
            conditions=json.loads(row["conditions_json"]),
            strategy=row["strategy"],
            reference_reply=row["reference_reply"],
            scope=row["scope"],
            volatility=row["volatility"],
            status=row["status"],
            confidence=float(row["confidence"]),
            expires_at=row["expires_at"],
            usage_count=int(row["usage_count"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            last_used_at=row["last_used_at"],
        )

    @staticmethod
    def _row_to_learning_job(row: sqlite3.Row) -> ManualLearningJob:
        return ManualLearningJob(
            id=int(row["id"]),
            chat_id=row["chat_id"],
            item_id=row["item_id"],
            course_key=row["course_key"],
            customer_messages=json.loads(row["customer_messages_json"]),
            seller_fragments=json.loads(row["seller_fragments_json"]),
            status=row["status"],
            attempts=int(row["attempts"]),
            last_error=row["last_error"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
