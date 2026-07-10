import os
import tempfile
import unittest
from copy import deepcopy
from datetime import datetime, timedelta

from customer_service.manual_learning import ManualLearningQueue, MemoryDistiller
from customer_service.memory_models import AgentMemory
from customer_service.memory_repository import MemoryRepository


DISTILLED_MEMORY = {
    "question_type": "teacher_group",
    "memory_kind": "fact",
    "facts": {"self_study": True, "book_has_explanations": True},
    "unknowns": ["teacher_group"],
    "conditions": {},
    "strategy": "先说明已知事实，不承诺未知服务",
    "reference_reply": "这套主要是自己学习，书里有详细解析。",
    "scope": "course",
    "volatility": "stable",
    "expires_at": None,
    "confidence": 0.94,
}


class FakeJSONClient:
    def __init__(self, *results):
        self.results = list(results) or [deepcopy(DISTILLED_MEMORY)]
        self.messages = []

    def complete_json(self, messages, temperature=0.1):
        self.messages.append((messages, temperature))
        result = self.results.pop(0)
        if isinstance(result, Exception):
            raise result
        return deepcopy(result)


def existing_memory(**overrides):
    payload = {
        "course_key": "course-a",
        "item_id": "item-old",
        "source_chat_id": "chat-old",
        "source_customer_messages": ["有解析吗"],
        "source_seller_reply": "没有解析",
        "question_type": "teacher_group",
        "memory_kind": "fact",
        "facts": {"self_study": False},
        "strategy": "直接说明",
        "reference_reply": "不是自己学习。",
        "scope": "course",
        "volatility": "stable",
        "status": "active",
        "confidence": 0.9,
    }
    payload.update(overrides)
    return AgentMemory(**payload)


class MemoryDistillationTest(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.repository = MemoryRepository(os.path.join(self.tmpdir.name, "chat.db"))
        self.queue = ManualLearningQueue(self.repository, quiet_seconds=5)
        self.now = datetime(2026, 7, 10, 12, 0, 0)

    def tearDown(self):
        self.tmpdir.cleanup()

    def capture_job(self, course_key="course-a", seller_fragments=None, at=None):
        fragments = seller_fragments or [
            "主要是自己学，书里有解析",
            "群和老师暂时没写明",
        ]
        job_id = None
        for index, fragment in enumerate(fragments):
            job_id = self.queue.capture(
                "chat1",
                "item1",
                course_key,
                ["这套有群和老师带吗"],
                fragment,
                (at or self.now) + timedelta(seconds=index),
            )
        return job_id

    def process(self, client, now=None):
        distiller = MemoryDistiller(
            self.repository,
            client,
            auto_activate_confidence=0.85,
            quiet_seconds=5,
        )
        return distiller.process_ready_jobs(
            limit=5,
            now=now or self.now + timedelta(seconds=7),
        )

    def test_high_confidence_non_conflicting_memory_becomes_active(self):
        job_id = self.capture_job()
        client = FakeJSONClient(deepcopy(DISTILLED_MEMORY))

        processed = self.process(client)

        self.assertEqual(processed, 1)
        memories = self.repository.list_memories()
        self.assertEqual(len(memories), 1)
        memory = memories[0]
        self.assertEqual(
            memory.facts,
            {"self_study": True, "book_has_explanations": True},
        )
        self.assertEqual(memory.unknowns, ["teacher_group"])
        self.assertEqual(memory.scope, "course")
        self.assertEqual(memory.status, "active")
        self.assertEqual(
            memory.source_seller_reply,
            "主要是自己学，书里有解析\n群和老师暂时没写明",
        )
        self.assertEqual(self.repository.get_learning_job(job_id).status, "completed")
        prompt_text = client.messages[0][0][1]["content"]
        self.assertIn("seller_fragments", prompt_text)

    def test_opposite_active_fact_keeps_new_memory_pending(self):
        self.repository.insert_memory(existing_memory())
        self.capture_job()
        client = FakeJSONClient(deepcopy(DISTILLED_MEMORY))

        self.process(client)

        new_memory = self.repository.list_memories()[0]
        self.assertEqual(new_memory.facts["self_study"], True)
        self.assertEqual(new_memory.status, "pending")

    def test_phone_url_and_sensitive_contact_details_are_not_auto_activated(self):
        result = deepcopy(DISTILLED_MEMORY)
        result["reference_reply"] = (
            "加微信13812345678，详情看 https://example.com/course"
        )
        self.capture_job(seller_fragments=["可以加微信13812345678沟通"])

        self.process(FakeJSONClient(result))

        memory = self.repository.list_memories()[0]
        self.assertNotIn("13812345678", memory.reference_reply)
        self.assertNotIn("https://", memory.reference_reply)
        self.assertIn("13812345678", memory.source_seller_reply)
        self.assertEqual(memory.status, "pending")

    def test_low_confidence_memory_stays_pending(self):
        result = deepcopy(DISTILLED_MEMORY)
        result["confidence"] = 0.8
        self.capture_job()

        self.process(FakeJSONClient(result))

        self.assertEqual(self.repository.list_memories()[0].status, "pending")

    def test_claim_ready_jobs_waits_for_quiet_window(self):
        job_id = self.capture_job(seller_fragments=["主要自己学"])

        early = self.repository.claim_ready_learning_jobs(
            self.now + timedelta(seconds=4),
            quiet_seconds=5,
            limit=5,
        )
        ready = self.repository.claim_ready_learning_jobs(
            self.now + timedelta(seconds=5),
            quiet_seconds=5,
            limit=5,
        )

        self.assertEqual(early, [])
        self.assertEqual([job.id for job in ready], [job_id])
        self.assertEqual(self.repository.get_learning_job(job_id).status, "processing")

    def test_failed_job_retries_three_times_then_stops(self):
        job_id = self.capture_job(seller_fragments=["主要自己学"])
        current = self.now + timedelta(seconds=5)

        for attempt in range(1, 4):
            jobs = self.repository.claim_ready_learning_jobs(
                current,
                quiet_seconds=5,
                limit=1,
            )
            self.assertEqual([job.id for job in jobs], [job_id])
            self.repository.fail_learning_job(job_id, "boom", now=current)
            job = self.repository.get_learning_job(job_id)
            self.assertEqual(job.attempts, attempt)
            self.assertEqual(
                job.status,
                "failed" if attempt == 3 else "collecting",
            )
            current += timedelta(seconds=5)

    def test_one_failed_job_does_not_stop_remaining_jobs(self):
        first_id = self.capture_job(
            course_key="course-a",
            seller_fragments=["第一条"],
        )
        second_id = self.queue.capture(
            "chat2",
            "item2",
            "course-b",
            ["有解析吗"],
            "有解析",
            self.now,
        )
        client = FakeJSONClient(RuntimeError("bad output"), deepcopy(DISTILLED_MEMORY))

        processed = self.process(client, now=self.now + timedelta(seconds=5))

        self.assertEqual(processed, 1)
        self.assertEqual(self.repository.get_learning_job(first_id).status, "collecting")
        self.assertEqual(self.repository.get_learning_job(first_id).attempts, 1)
        self.assertEqual(self.repository.get_learning_job(second_id).status, "completed")


if __name__ == "__main__":
    unittest.main()
