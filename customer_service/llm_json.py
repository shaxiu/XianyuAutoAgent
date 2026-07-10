import json
import time
from typing import Any, Callable, Dict, List


class ModelCallError(RuntimeError):
    pass


class JSONChatClient:
    ERROR_MARKERS = (
        "your request was blocked",
        "invalid url",
        "unauthorized",
        "forbidden",
        "rate limit",
        "request timed out",
        "timeout",
        "api error",
    )

    def __init__(
        self,
        client: Any,
        model: str,
        timeout_seconds: int = 20,
        max_retries: int = 2,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.client = client
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.sleep = sleep
        self.last_attempts = 0
        self.last_repair_attempted = False

    def complete_json(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.2,
    ) -> Dict[str, Any]:
        self.last_attempts = 0
        self.last_repair_attempted = False
        content = self._request_content(messages, temperature, self.max_retries)
        try:
            return self._extract_json_object(content)
        except (TypeError, ValueError, json.JSONDecodeError) as parse_error:
            self.last_repair_attempted = True
            repair_messages = list(messages) + [
                {
                    "role": "user",
                    "content": (
                        "上一条返回无法解析。只返回一个合法 JSON 对象，"
                        "不要代码块和解释。"
                    ),
                }
            ]
            try:
                repaired = self._request_content(repair_messages, temperature, 0)
                return self._extract_json_object(repaired)
            except Exception as repair_error:
                raise ModelCallError(
                    "模型 JSON 修复失败: {}: {}; 原始解析错误: {}".format(
                        type(repair_error).__name__,
                        repair_error,
                        parse_error,
                    )
                ) from repair_error

    def _request_content(
        self,
        messages: List[Dict[str, str]],
        temperature: float,
        max_retries: int,
    ) -> str:
        last_error = None
        for attempt in range(max_retries + 1):
            try:
                self.last_attempts += 1
                response = self.client.chat.completions.create(
                    model=self.model,
                    messages=messages,
                    temperature=temperature,
                    max_tokens=700,
                    top_p=0.8,
                    timeout=self.timeout_seconds,
                )
                return self._extract_content(response)
            except Exception as error:
                last_error = error
                if attempt < max_retries:
                    self.sleep(min(2 ** attempt, 4))
        raise ModelCallError(
            "模型调用失败: {}: {}".format(
                type(last_error).__name__,
                last_error,
            )
        ) from last_error

    def _extract_content(self, response: Any) -> str:
        if isinstance(response, str):
            return self._validate_content(response)

        if isinstance(response, dict):
            choices = response.get("choices")
            if choices:
                content = self._content_from_choice(choices[0])
                if content:
                    return self._validate_content(content)
            for key in ("content", "text", "output_text"):
                value = response.get(key)
                if value is not None:
                    return self._validate_content(str(value))
            raise ValueError("模型返回 dict 缺少回复内容")

        choices = getattr(response, "choices", None)
        if choices:
            content = self._content_from_choice(choices[0])
            if content:
                return self._validate_content(content)
        raise ValueError("未知模型返回格式: {}".format(type(response).__name__))

    def _content_from_choice(self, choice: Any) -> str:
        if isinstance(choice, dict):
            message = choice.get("message") or {}
            if isinstance(message, dict):
                content = message.get("content")
            else:
                content = getattr(message, "content", None)
        else:
            message = getattr(choice, "message", None)
            content = getattr(message, "content", None)
        return str(content).strip() if content is not None else ""

    def _validate_content(self, content: str) -> str:
        cleaned = str(content).strip()
        if not cleaned:
            raise ValueError("模型返回空字符串")
        lowered = cleaned.lower()
        if any(marker in lowered for marker in self.ERROR_MARKERS):
            raise ValueError("模型返回供应商错误字符串: {}".format(cleaned[:120]))
        return cleaned

    def _extract_json_object(self, content: str) -> Dict[str, Any]:
        decoder = json.JSONDecoder()
        for index, character in enumerate(str(content)):
            if character != "{":
                continue
            try:
                parsed, _ = decoder.raw_decode(str(content)[index:])
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict):
                return parsed
        raise ValueError("模型返回中没有合法 JSON 对象")
