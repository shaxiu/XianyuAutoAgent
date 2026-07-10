import re
import json
from typing import Any, Optional
import os
from openai import OpenAI
from loguru import logger

from customer_service.factory import AgentV2Config, create_agent_v2_components
from customer_service.manual_learning import ManualLearningQueue, extract_open_customer_turn
from customer_service.memory_repository import MemoryRepository
from customer_service.models import ReplyRequest


class XianyuReplyBot:
    def __init__(self, agent_v2_config: Optional[AgentV2Config] = None):
        self.client = OpenAI(
            api_key=os.getenv("API_KEY"),
            base_url=os.getenv("MODEL_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        )
        self.last_intent = None
        self.last_decision = None
        self.agent_v2_config = agent_v2_config or AgentV2Config.from_env()
        self.agent_v2_enabled = self.agent_v2_config.enabled
        self.agents = {}
        self.router = None
        self.classify_prompt = ""
        self.price_prompt = ""
        self.tech_prompt = ""
        self.default_prompt = ""
        self.aftersale_prompt = ""
        self.customer_service_orchestrator = None
        self.manual_learning_queue = None
        self.memory_distiller = None
        if self.agent_v2_enabled:
            components = create_agent_v2_components(
                self.client,
                config=self.agent_v2_config,
            )
            self.customer_service_orchestrator = components.orchestrator
            self.manual_learning_queue = components.manual_learning_queue
            self.memory_distiller = components.memory_distiller
        else:
            self._init_system_prompts()
            self._init_agents()
            self.router = IntentRouter(self.agents['classify'])


    def _init_agents(self):
        """初始化各领域Agent"""
        self.agents = {
            'classify':ClassifyAgent(self.client, self.classify_prompt, self._safe_filter),
            'price': PriceAgent(self.client, self.price_prompt, self._safe_filter),
            'tech': TechAgent(self.client, self.tech_prompt, self._safe_filter),
            'default': DefaultAgent(self.client, self.default_prompt, self._safe_filter),
            'aftersale': AfterSaleAgent(self.client, self.aftersale_prompt, self._safe_filter),
        }

    def _init_system_prompts(self):
        """初始化各Agent专用提示词，优先加载用户自定义文件，否则使用Example默认文件"""
        prompt_dir = "prompts"
        
        def load_prompt_content(name: str) -> str:
            """尝试加载提示词文件"""
            # 优先尝试加载 target.txt
            target_path = os.path.join(prompt_dir, f"{name}.txt")
            if os.path.exists(target_path):
                file_path = target_path
            else:
                # 尝试默认提示词 target_example.txt
                file_path = os.path.join(prompt_dir, f"{name}_example.txt")

            with open(file_path, "r", encoding="utf-8") as f:
                content = f.read()
                logger.debug(f"已加载 {name} 提示词，路径: {file_path}, 长度: {len(content)} 字符")
                return content

        try:
            # 加载分类提示词
            self.classify_prompt = load_prompt_content("classify_prompt")
            # 加载价格提示词
            self.price_prompt = load_prompt_content("price_prompt")
            # 加载技术提示词
            self.tech_prompt = load_prompt_content("tech_prompt")
            # 加载默认提示词
            self.default_prompt = load_prompt_content("default_prompt")
            # 加载售后提示词
            self.aftersale_prompt = load_prompt_content("aftersale_prompt")
                
            logger.info("成功加载所有提示词")
        except Exception as e:
            logger.error(f"加载提示词时出错: {e}")
            raise

    def _safe_filter(self, text: str) -> str:
        """安全过滤模块"""
        blocked_phrases = ["微信", "QQ", "支付宝", "银行卡", "线下"]
        return "[安全提醒]请通过平台沟通" if any(p in text for p in blocked_phrases) else text

    def format_history(self, context: list[dict[str, Any]]) -> str:
        """格式化对话历史，返回完整的对话记录"""
        # 过滤掉系统消息，只保留用户和助手的对话
        user_assistant_msgs = [msg for msg in context if msg['role'] in ['user', 'assistant']]
        return "\n".join([f"{msg['role']}: {msg['content']}" for msg in user_assistant_msgs])

    def generate_reply(
        self,
        user_msg: str,
        item_desc: str,
        context: list[dict[str, Any]],
        after_sale: bool = False,
        chat_id: str = "",
        item_id: str = "",
        course_key: Optional[str] = None,
    ) -> str:
        """生成回复主流程"""
        if getattr(self, "agent_v2_enabled", False):
            request = ReplyRequest(
                user_msg=user_msg,
                item_desc=item_desc,
                context=context,
                after_sale=after_sale,
                chat_id=chat_id,
                item_id=item_id,
                course_key=course_key,
            )
            orchestrator = self.customer_service_orchestrator
            if orchestrator is None:
                raise RuntimeError("Agent V2 orchestrator is not initialized")
            decision = orchestrator.generate(request)
            self.last_intent = decision.signal.value
            self.last_decision = decision
            return self._safe_filter(decision.customer_text())

        # 记录用户消息
        # logger.debug(f'用户所发消息: {user_msg}')
        
        formatted_context = self.format_history(context)
        # logger.debug(f'对话历史: {formatted_context}')
        
        # 1. 路由决策
        router = self.router
        if router is None:
            raise RuntimeError("legacy intent router is not initialized")
        detected_intent = router.detect(user_msg, item_desc, formatted_context)



        # 2. 获取对应Agent

        internal_intents = {'classify'}  # 定义不对外开放的Agent

        if detected_intent == 'no_reply':
            # 无需回复的情况
            logger.info(f'意图识别完成: no_reply - 无需回复')
            self.last_intent = 'no_reply'
            return "-"  # 返回特殊标记，表示无需回复
        elif after_sale:
            agent = self.agents['aftersale']
            logger.info(f'意图识别完成: aftersale')
            self.last_intent = 'aftersale'
        elif detected_intent in self.agents and detected_intent not in internal_intents:
            agent = self.agents[detected_intent]
            logger.info(f'意图识别完成: {detected_intent}')
            self.last_intent = detected_intent  # 保存当前意图
        else:
            agent = self.agents['default']
            logger.info(f'意图识别完成: default')
            self.last_intent = 'default'  # 保存当前意图
        
        # 3. 获取议价次数
        bargain_count = self._extract_bargain_count(context)
        logger.info(f'议价次数: {bargain_count}')

        # 4. 生成回复
        return agent.generate(
            user_msg=user_msg,
            item_desc=item_desc,
            context=formatted_context,
            bargain_count=bargain_count
        )
    
    def _extract_bargain_count(self, context: list[dict[str, Any]]) -> int:
        """
        从上下文中提取议价次数信息
        
        Args:
            context: 对话历史
            
        Returns:
            int: 议价次数，如果没有找到则返回0
        """
        # 查找系统消息中的议价次数信息
        for msg in context:
            if msg['role'] == 'system' and '议价次数' in msg['content']:
                try:
                    # 提取议价次数
                    match = re.search(r'议价次数[:：]\s*(\d+)', msg['content'])
                    if match:
                        return int(match.group(1))
                except Exception:
                    pass
        return 0

    def reload_prompts(self):
        """重新加载所有提示词"""
        logger.info("正在重新加载提示词...")
        self._init_system_prompts()
        self._init_agents()
        logger.info("提示词重新加载完成")

    def capture_manual_reply(
        self,
        chat_id: str,
        item_id: str,
        context: list[dict[str, Any]],
        seller_reply: str,
    ):
        customer_messages = extract_open_customer_turn(context)
        if not customer_messages:
            queue = getattr(self, "manual_learning_queue", None)
            if queue is not None and hasattr(queue, "capture_continuation"):
                return queue.capture_continuation(
                    chat_id,
                    item_id,
                    None,
                    seller_reply,
                )
            return None
        queue = getattr(self, "manual_learning_queue", None)
        if queue is None:
            config = getattr(self, "agent_v2_config", None) or AgentV2Config.from_env()
            repository = MemoryRepository(
                config.chat_db_path
            )
            queue = ManualLearningQueue(
                repository,
                quiet_seconds=config.memory_learning_quiet_seconds,
            )
            self.manual_learning_queue = queue
        return queue.capture(
            chat_id,
            item_id,
            None,
            customer_messages,
            seller_reply,
        )

    def process_pending_memories(self, limit: int = 5):
        distiller = self.memory_distiller
        if distiller is None:
            raise RuntimeError("Agent V2 memory distiller is not initialized")
        return distiller.process_ready_jobs(limit=limit)


class IntentRouter:
    """意图路由决策器"""

    def __init__(self, classify_agent):
        self.rules = {
            'tech': {  # 技术类优先判定
                'keywords': ['参数', '规格', '型号', '连接', '对比'],
                'patterns': [
                    r'和.+比'             
                ]
            },
            'price': {
                'keywords': ['便宜', '价', '砍价', '少点'],
                'patterns': [r'\d+元', r'能少\d+']
            }
        }
        self.classify_agent = classify_agent

    def detect(self, user_msg: str, item_desc, context) -> str:
        """三级路由策略（技术优先）"""
        text_clean = re.sub(r'[^\w\u4e00-\u9fa5]', '', user_msg)
        
        # 1. 技术类关键词优先检查
        if any(kw in text_clean for kw in self.rules['tech']['keywords']):
            # logger.debug(f"技术类关键词匹配: {[kw for kw in self.rules['tech']['keywords'] if kw in text_clean]}")
            return 'tech'
            
        # 2. 技术类正则优先检查
        for pattern in self.rules['tech']['patterns']:
            if re.search(pattern, text_clean):
                # logger.debug(f"技术类正则匹配: {pattern}")
                return 'tech'

        # 3. 价格类检查
        for intent in ['price']:
            if any(kw in text_clean for kw in self.rules[intent]['keywords']):
                # logger.debug(f"价格类关键词匹配: {[kw for kw in self.rules[intent]['keywords'] if kw in text_clean]}")
                return intent
            
            for pattern in self.rules[intent]['patterns']:
                if re.search(pattern, text_clean):
                    # logger.debug(f"价格类正则匹配: {pattern}")
                    return intent
        
        # 4. 大模型兜底
        # logger.debug("使用大模型进行意图分类")
        return self.classify_agent.generate(
            user_msg=user_msg,
            item_desc=item_desc,
            context=context
        )


class BaseAgent:
    """Agent基类"""

    fallback_response = "我看下，稍后回复你"

    def __init__(self, client, system_prompt, safety_filter):
        self.client = client
        self.system_prompt = system_prompt
        self.safety_filter = safety_filter

    def generate(self, user_msg: str, item_desc: str, context: str, bargain_count: int = 0) -> str:
        """生成回复模板方法"""
        messages = self._build_messages(user_msg, item_desc, context)
        response = self._call_llm(messages)
        return self._polish_response(self.safety_filter(response))

    def _build_messages(
        self,
        user_msg: str,
        item_desc: str,
        context: str,
    ) -> list[dict[str, Any]]:
        """构建消息链"""
        return [
            {"role": "system", "content": f"【商品信息】{item_desc}\n【你与客户对话历史】{context}\n{self.system_prompt}"},
            {"role": "user", "content": user_msg}
        ]

    def _call_llm(
        self,
        messages: list[dict[str, Any]],
        temperature: float = 0.4,
    ) -> str:
        """调用大模型"""
        return self._create_chat_completion(messages, temperature=temperature)

    def _create_chat_completion(
        self,
        messages: list[dict[str, Any]],
        temperature: float = 0.4,
        extra_body=None,
    ) -> str:
        """调用大模型并兼容不同中转接口的返回格式"""
        try:
            request_kwargs = {
                "model": os.getenv("MODEL_NAME", "qwen-max"),
                "messages": messages,
                "temperature": temperature,
                "max_tokens": 500,
                "top_p": 0.8,
            }
            if extra_body is not None:
                request_kwargs["extra_body"] = extra_body

            response = self.client.chat.completions.create(**request_kwargs)
            return self._extract_response_content(response)
        except Exception as e:
            logger.error(f"大模型调用失败: {type(e).__name__}: {e}")
            return self.fallback_response

    def _extract_response_content(self, response) -> str:
        """从 OpenAI 标准对象、dict 或部分中转返回的纯字符串中提取回复文本"""
        if isinstance(response, str):
            content = response.strip()
            if not content:
                raise ValueError("模型返回空字符串")

            embedded_content = self._extract_embedded_response_content(content)
            if embedded_content:
                return embedded_content

            if self._looks_like_provider_error(content):
                raise ValueError(f"模型返回错误字符串: {content[:120]}")

            return content

        if isinstance(response, dict):
            choices = response.get("choices")
            if choices:
                content = self._extract_content_from_choice(choices[0])
                if content:
                    return content

            for key in ("content", "text", "output_text"):
                content = response.get(key)
                if content:
                    return str(content).strip()

            raise ValueError(f"模型返回dict缺少回复内容: {list(response.keys())}")

        if hasattr(response, "choices"):
            choices = response.choices
            if choices:
                content = self._extract_content_from_choice(choices[0])
                if content:
                    return content

        raise ValueError(f"未知模型返回格式: {type(response)}")

    def _extract_embedded_response_content(self, content: str) -> str:
        """兼容中转服务把 PING/SSE 文本和完整 JSON 拼在同一个字符串里返回"""
        decoder = json.JSONDecoder()

        for index, char in enumerate(content):
            if char not in ("{", "["):
                continue

            try:
                parsed, _ = decoder.raw_decode(content[index:])
            except json.JSONDecodeError:
                continue

            try:
                return self._extract_response_content(parsed)
            except ValueError:
                continue

        return ""

    def _extract_content_from_choice(self, choice) -> str:
        """兼容 choice 为对象或 dict 的两种情况"""
        if isinstance(choice, dict):
            message = choice.get("message", {})
            if isinstance(message, dict):
                content = message.get("content")
            else:
                content = getattr(message, "content", None)
        else:
            message = getattr(choice, "message", None)
            content = getattr(message, "content", None)

        return str(content).strip() if content else ""

    def _looks_like_provider_error(self, content: str) -> bool:
        """识别中转服务偶发返回的错误字符串，避免把错误信息发给买家"""
        lowered = content.lower()
        error_markers = (
            "your request was blocked",
            "invalid url",
            "unauthorized",
            "forbidden",
            "rate limit",
            "request timed out",
            "timeout",
            "api error",
        )
        return any(marker in lowered for marker in error_markers)

    def _polish_response(self, text: str) -> str:
        """清理模型偶发的别扭客服话术。"""
        polished = text.strip()
        replacements = {
            "哦您": "哦",
            "呀您": "呀",
            "呢您": "呢",
            "吧您": "吧",
            "哈您": "哈",
            "啦您": "啦",
            "是的您，": "是的，",
            "是的您": "是的",
            "对的您，": "对的，",
            "对的您": "对的",
            "好的您，": "好的，",
            "好的您": "好的",
            "可以的您，": "可以的，",
            "可以的您": "可以的",
        }
        for old, new in replacements.items():
            polished = polished.replace(old, new)

        return polished


class PriceAgent(BaseAgent):
    """议价处理Agent"""

    def generate(self, user_msg: str, item_desc: str, context: str, bargain_count: int=0) -> str:
        """重写生成逻辑"""
        dynamic_temp = self._calc_temperature(bargain_count)
        messages = self._build_messages(user_msg, item_desc, context)
        messages[0]['content'] += f"\n▲当前议价轮次：{bargain_count}"

        response = self._create_chat_completion(messages, temperature=dynamic_temp)
        return self._polish_response(self.safety_filter(response))

    def _calc_temperature(self, bargain_count: int) -> float:
        """动态温度策略"""
        return min(0.3 + bargain_count * 0.15, 0.9)


class TechAgent(BaseAgent):
    """技术咨询Agent"""
    def generate(self, user_msg: str, item_desc: str, context: str, bargain_count: int=0) -> str:
        """重写生成逻辑"""
        messages = self._build_messages(user_msg, item_desc, context)
        # messages[0]['content'] += "\n▲知识库：\n" + self._fetch_tech_specs()

        response = self._create_chat_completion(
            messages,
            temperature=0.4,
            extra_body={
                "enable_search": True,
            }
        )

        return self._polish_response(self.safety_filter(response))


    # def _fetch_tech_specs(self) -> str:
    #     """模拟获取技术参数（可连接数据库）"""
    #     return "功率：200W@8Ω\n接口：XLR+RCA\n频响：20Hz-20kHz"


class AfterSaleAgent(BaseAgent):
    """已购用户售后处理Agent"""


class ClassifyAgent(BaseAgent):
    """意图识别Agent"""


class DefaultAgent(BaseAgent):
    """默认处理Agent"""

    def _call_llm(
        self,
        messages: list[dict[str, Any]],
        temperature: float = 0.4,
    ) -> str:
        """限制默认回复长度"""
        del temperature
        return super()._call_llm(messages, temperature=0.7)
