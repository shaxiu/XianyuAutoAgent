import re
from typing import List, Dict
import os
from openai import OpenAI
from loguru import logger


class XianyuReplyBot:
    FIRST_REPLY_NOTICE = "这是给瓶子说和叔叔不约用的浏览器脚本，带售后"

    def __init__(self):
        # 初始化OpenAI客户端
        self.client = OpenAI(
            api_key=os.getenv("API_KEY"),
            base_url=os.getenv("MODEL_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        )
        self._init_system_prompts()
        self._init_agents()
        self.router = IntentRouter(self.agents['classify'])
        self.last_intent = None  # 记录最后一次意图


    def _init_agents(self):
        """初始化各领域Agent"""
        self.agents = {
            'classify':ClassifyAgent(self.client, self.classify_prompt, self._safe_filter),
            'price': PriceAgent(self.client, self.price_prompt, self._safe_filter),
            'tech': TechAgent(self.client, self.tech_prompt, self._safe_filter),
            'default': DefaultAgent(self.client, self.default_prompt, self._safe_filter),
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
                
            logger.info("成功加载所有提示词")
        except Exception as e:
            logger.error(f"加载提示词时出错: {e}")
            raise

    def _safe_filter(self, text: str) -> str:
        """安全过滤模块：修正容易误导买家的固定旧话术。"""
        text = str(text or "")
        replacements = {
            "本商品是正版脚本，带有完整售后功能，": "",
            "本商品是正版脚本，带有完整售后功能": self.FIRST_REPLY_NOTICE,
            "这是正版网页脚本，支持瓶子说和叔叔不约，带完整售后": self.FIRST_REPLY_NOTICE,
            "正版饮茶网页脚本": "给瓶子说和叔叔不约用的浏览器脚本",
            "正版饮茶脚本": "给瓶子说和叔叔不约用的浏览器脚本",
            "饮茶网页脚本": "给瓶子说和叔叔不约用的浏览器脚本",
            "饮茶网站": "瓶子说页面",
            "完整售后功能": "售后",
            "完整售后": "售后",
        }
        for old, new in replacements.items():
            text = text.replace(old, new)
        return text

    def format_history(self, context: List[Dict]) -> str:
        """格式化对话历史，返回完整的对话记录。保留系统边界，供 AI 判断交易状态。"""
        useful_msgs = [msg for msg in context if msg.get('role') in ['user', 'assistant', 'system']]
        return "\n".join([f"{msg['role']}: {msg['content']}" for msg in useful_msgs])

    def generate_reply(self, user_msg: str, item_desc: str, context: List[Dict]) -> str:
        """生成回复主流程"""
        # 记录用户消息
        # logger.debug(f'用户所发消息: {user_msg}')
        
        formatted_context = self.format_history(context)
        # logger.debug(f'对话历史: {formatted_context}')
        
        # 1. 路由决策
        detected_intent = self.router.detect(user_msg, item_desc, formatted_context)



        # 2. 获取对应Agent

        internal_intents = {'classify'}  # 定义不对外开放的Agent

        if detected_intent == 'no_reply':
            # 无需回复的情况
            logger.info(f'意图识别完成: no_reply - 无需回复')
            self.last_intent = 'no_reply'
            return "-"  # 返回特殊标记，表示无需回复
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
        reply = agent.generate(
            user_msg=user_msg,
            item_desc=item_desc,
            context=formatted_context,
            bargain_count=bargain_count
        )
        if not isinstance(reply, str):
            reply = "" if reply is None else str(reply)
        reply = reply.strip()
        if not reply:
            fallback_reply = self._local_fallback_reply(user_msg, detected_intent)
            logger.warning(f"模型返回空回复，使用本地兜底: intent={detected_intent}, fallback={fallback_reply}")
            return self._with_first_reply_notice(fallback_reply, context)
        return self._with_first_reply_notice(reply, context)

    def _with_first_reply_notice(self, reply: str, context: List[Dict]) -> str:
        """客户首次收到 AI 回复时，强制加上正版和售后说明。"""
        if not self._is_first_assistant_reply(context):
            return reply
        if reply.strip() == "-":
            return reply
        if self.FIRST_REPLY_NOTICE in reply:
            return reply
        return f"{self.FIRST_REPLY_NOTICE}，{reply}"

    def _is_first_assistant_reply(self, context: List[Dict]) -> bool:
        return not any(msg.get('role') == 'assistant' for msg in context or [])

    def _local_fallback_reply(self, user_msg: str, detected_intent: str) -> str:
        """模型返回空内容时使用极简兜底，避免给买家发送空消息。"""
        if detected_intent == 'tech':
            return "发截图或运行日志给我，我帮你看"
        if detected_intent == 'price':
            return "按商品页拍下，付款后按提示确认再发"
        return "可以的，你具体想了解哪块"
    
    def _extract_bargain_count(self, context: List[Dict]) -> int:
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


class IntentRouter:
    """意图路由决策器"""

    def __init__(self, classify_agent):
        self.classify_agent = classify_agent

    def detect(self, user_msg: str, item_desc, context) -> str:
        """AI 优先意图分类。代码不再用业务关键词抢路由。"""
        if not str(user_msg or "").strip():
            return 'no_reply'

        detected = self.classify_agent.generate(
            user_msg=user_msg,
            item_desc=item_desc,
            context=context
        )
        detected = str(detected or "").strip()
        if detected in {'price', 'tech', 'default', 'no_reply'}:
            return detected
        logger.warning(f"意图分类返回异常: {detected}，回退 default")
        return 'default'


class BaseAgent:
    """Agent基类"""

    def __init__(self, client, system_prompt, safety_filter):
        self.client = client
        self.system_prompt = system_prompt
        self.safety_filter = safety_filter

    def _chat_completion_create(self, messages: List[Dict], temperature: float = 0.4, **kwargs):
        request = {
            "model": os.getenv("MODEL_NAME", "qwen-max"),
            "messages": messages,
            "temperature": temperature,
            "max_tokens": int(os.getenv("MODEL_MAX_TOKENS", "500")),
            "top_p": float(os.getenv("MODEL_TOP_P", "0.8")),
        }
        reasoning_effort = os.getenv("REASONING_EFFORT") or os.getenv("OPENAI_REASONING_EFFORT")
        if reasoning_effort:
            request["reasoning_effort"] = reasoning_effort
        request.update(kwargs)
        return self.client.chat.completions.create(**request)

    def generate(self, user_msg: str, item_desc: str, context: str, bargain_count: int = 0) -> str:
        """生成回复模板方法"""
        messages = self._build_messages(user_msg, item_desc, context)
        response = self._call_llm(messages)
        return self.safety_filter(response)

    def _build_messages(self, user_msg: str, item_desc: str, context: str) -> List[Dict]:
        """构建消息链"""
        return [
            {"role": "system", "content": f"【商品信息】{item_desc}\n【你与客户对话历史】{context}\n{self.system_prompt}"},
            {"role": "user", "content": user_msg}
        ]

    def _call_llm(self, messages: List[Dict], temperature: float = 0.4) -> str:
        """调用大模型"""
        response = self._chat_completion_create(messages, temperature=temperature)
        return response.choices[0].message.content

    def _fallback_empty_reply(self, user_msg: str) -> str:
        """模型只返回推理内容或空内容时的确定性兜底。"""
        return "我这边可以处理，你把具体问题发我"


class PriceAgent(BaseAgent):
    """议价处理Agent"""

    def generate(self, user_msg: str, item_desc: str, context: str, bargain_count: int=0) -> str:
        """重写生成逻辑"""
        dynamic_temp = self._calc_temperature(bargain_count)
        messages = self._build_messages(user_msg, item_desc, context)
        messages[0]['content'] += f"\n▲当前议价轮次：{bargain_count}"

        response = self._chat_completion_create(messages, temperature=dynamic_temp)
        content = response.choices[0].message.content or ""
        if not content.strip():
            logger.warning("价格 Agent 模型返回空回复，使用本地兜底")
            content = self._fallback_empty_reply(user_msg)
        return self.safety_filter(content)

    def _calc_temperature(self, bargain_count: int) -> float:
        """动态温度策略"""
        return min(0.3 + bargain_count * 0.15, 0.9)


class TechAgent(BaseAgent):
    """技术咨询Agent"""
    def generate(self, user_msg: str, item_desc: str, context: str, bargain_count: int=0) -> str:
        """重写生成逻辑"""
        messages = self._build_messages(user_msg, item_desc, context)
        # messages[0]['content'] += "\n▲知识库：\n" + self._fetch_tech_specs()

        response = self._chat_completion_create(
            messages,
            temperature=0.4,
            extra_body={"enable_search": True},
        )

        content = response.choices[0].message.content or ""
        if not content.strip():
            logger.warning("技术 Agent 模型返回空回复，使用本地兜底")
            content = self._fallback_empty_reply(user_msg)
        return self.safety_filter(content)

    def _fallback_empty_reply(self, user_msg: str) -> str:
        text_clean = re.sub(r'[^\w\u4e00-\u9fa5]', '', user_msg or '').lower()
        if any(keyword in text_clean for keyword in ['苹果', 'iphone', 'ios', 'appstore']):
            return "可以用，苹果去App Store下载Via浏览器，再用Via打开链接装插件"
        if any(keyword in text_clean for keyword in ['安装', '浏览器', 'via', '插件', '脚本', '下载']):
            return "用Via浏览器打开安装链接装插件，装好回瓶子说页面会看到助手"
        return "发截图或高级功能里的运行日志给我，我帮你看"


    # def _fetch_tech_specs(self) -> str:
    #     """模拟获取技术参数（可连接数据库）"""
    #     return "功率：200W@8Ω\n接口：XLR+RCA\n频响：20Hz-20kHz"


class ClassifyAgent(BaseAgent):
    """意图识别Agent"""

    def generate(self, **args) -> str:
        response = super().generate(**args)
        return response


class DefaultAgent(BaseAgent):
    """默认处理Agent"""

    def _call_llm(self, messages: List[Dict], *args) -> str:
        """限制默认回复长度"""
        response = super()._call_llm(messages, temperature=0.7)
        return response