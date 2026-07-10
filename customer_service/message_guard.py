import hashlib
import json
from urllib.parse import parse_qs, urlparse


def extract_message_id(reminder_url: str, ext_json: str) -> str:
    query = parse_qs(urlparse(str(reminder_url or "")).query)
    message_ids = query.get("messageId")
    if message_ids:
        return str(message_ids[0])

    try:
        parsed = json.loads(ext_json or "{}")
    except (TypeError, json.JSONDecodeError):
        parsed = {}
    if not isinstance(parsed, dict):
        return ""
    return str(parsed.get("messageId") or "")


def build_dedupe_key(
    message_id: str,
    chat_id: str,
    sender_id: str,
    item_id: str,
    create_time: int,
    content: str,
) -> str:
    if message_id:
        return "xianyu:" + str(message_id)

    normalized_content = " ".join(str(content or "").split())
    source = "|".join(
        (
            str(chat_id),
            str(sender_id),
            str(item_id),
            str(create_time),
            normalized_content,
        )
    )
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    return "fallback:" + digest
