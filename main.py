import base64
import json
import asyncio
import time
import os
import re
import websockets
from loguru import logger
from dotenv import load_dotenv, set_key
from XianyuApis import XianyuApis
import sys
import random
from urllib.parse import urlparse, parse_qs


from utils.xianyu_utils import generate_mid, generate_uuid, trans_cookies, generate_device_id, decrypt
from XianyuAgent import XianyuReplyBot
from context_manager import ChatContextManager
from course_knowledge import CourseKnowledgeIndex
from customer_service.factory import AgentV2Config, create_customer_service_repository
from customer_service.message_guard import build_dedupe_key, extract_message_id


class XianyuLive:
    def __init__(self, cookies_str, agent_v2_config=None):
        self.xianyu = XianyuApis()
        self.base_url = 'wss://wss-goofish.dingtalk.com/'
        self.cookies_str = cookies_str
        self.cookies = trans_cookies(cookies_str)
        self.xianyu.session.cookies.update(self.cookies)  # 直接使用 session.cookies.update
        self.myid = self.cookies['unb']
        self.device_id = generate_device_id(self.myid)
        self.agent_v2_config = agent_v2_config or AgentV2Config.from_env()
        chat_db_path = self.agent_v2_config.chat_db_path
        self.context_manager = ChatContextManager(db_path=chat_db_path)
        self.customer_service_repository = create_customer_service_repository(
            chat_db_path,
            config=self.agent_v2_config,
        )
        
        # 心跳相关配置
        self.heartbeat_interval = int(os.getenv("HEARTBEAT_INTERVAL", "15"))  # 心跳间隔，默认15秒
        self.heartbeat_timeout = int(os.getenv("HEARTBEAT_TIMEOUT", "5"))     # 心跳超时，默认5秒
        self.last_heartbeat_time = 0
        self.last_heartbeat_response = 0
        self.heartbeat_task = None
        self.ws = None
        
        # Token刷新相关配置
        self.token_refresh_interval = int(os.getenv("TOKEN_REFRESH_INTERVAL", "3600"))  # Token刷新间隔，默认1小时
        self.token_retry_interval = int(os.getenv("TOKEN_RETRY_INTERVAL", "300"))       # Token重试间隔，默认5分钟
        self.last_token_refresh_time = 0
        self.current_token = None
        self.token_refresh_task = None
        self.memory_learning_task = None
        self.connection_restart_flag = False  # 连接重启标志
        
        # 人工接管相关配置
        self.manual_mode_conversations = set()  # 存储处于人工接管模式的会话ID
        self.manual_mode_timeout = int(os.getenv("MANUAL_MODE_TIMEOUT", "0"))  # 0 表示永久接管，直到手动恢复
        self.manual_mode_timestamps = {}  # 记录进入人工模式的时间
        self.persist_manual_mode = os.getenv("PERSIST_MANUAL_MODE", "True").lower() == "true"
        self.load_persisted_manual_modes()
        
        # 消息过期时间配置
        self.message_expire_time = int(os.getenv("MESSAGE_EXPIRE_TIME", "300000"))  # 消息过期时间，默认5分钟

        # 商品信息缓存时间。价格类问题会强制刷新，避免商品改价后仍回复旧价。
        self.item_info_cache_ttl_seconds = int(os.getenv("ITEM_INFO_CACHE_TTL_SECONDS", "300"))

        # 只在“我是卖家”的商品会话里自动回复。避免自己作为买家咨询别人时，也触发自动客服。
        self.reply_only_for_my_items = os.getenv("REPLY_ONLY_FOR_MY_ITEMS", "True").lower() == "true"
        
        # 人工接管关键词，从环境变量读取
        self.toggle_keywords = os.getenv("TOGGLE_KEYWORDS", "。")
        
        # 模拟人工输入配置
        self.simulate_human_typing = os.getenv("SIMULATE_HUMAN_TYPING", "False").lower() == "true"

        # 非文本/未知消息抓包配置，用于分析图片等消息格式
        self.capture_non_chat_messages = os.getenv("CAPTURE_NON_CHAT_MESSAGES", "True").lower() == "true"
        self.message_capture_dir = os.getenv("MESSAGE_CAPTURE_DIR", "data/message_captures")

        # 课程知识库 Markdown：卖家用普通文本维护，机器人回复前按关键词检索相关片段
        self.course_knowledge_path = os.getenv("COURSE_KNOWLEDGE_PATH", "data/course_knowledge.md")
        self.course_knowledge_db_path = os.getenv("COURSE_KNOWLEDGE_DB_PATH", "data/course_knowledge_index.db")
        self.course_knowledge_max_blocks = int(os.getenv("COURSE_KNOWLEDGE_MAX_BLOCKS", "5"))

        # 付款/交易成功后的固定售后引导：不要交给大模型判断，避免误发或漏发
        self.after_payment_followup_enabled = os.getenv("AFTER_PAYMENT_FOLLOWUP_ENABLED", "True").lower() == "true"
        self.after_payment_text = os.getenv("AFTER_PAYMENT_TEXT", "这个是售后➕下")
        self.after_payment_image_url = os.getenv(
            "AFTER_PAYMENT_IMAGE_URL",
            "https://img.alicdn.com/imgextra/i3/3920813553/O1CN01fJ7TBp1c7KNEZDgSo_!!3920813553-0-xy_chat.jpg"
        )
        self.after_payment_image_width = int(os.getenv("AFTER_PAYMENT_IMAGE_WIDTH", "1200"))
        self.after_payment_image_height = int(os.getenv("AFTER_PAYMENT_IMAGE_HEIGHT", "900"))
        self.sent_payment_followups = set()

    async def refresh_token(self):
        """刷新token"""
        try:
            logger.info("开始刷新token...")
            
            # 获取新token（如果Cookie失效，get_token会直接退出程序）
            token_result = self.xianyu.get_token(self.device_id)
            if 'data' in token_result and 'accessToken' in token_result['data']:
                new_token = token_result['data']['accessToken']
                self.current_token = new_token
                self.last_token_refresh_time = time.time()
                logger.info("Token刷新成功")
                return new_token
            else:
                logger.error(f"Token刷新失败: {token_result}")
                return None
                
        except Exception as e:
            logger.error(f"Token刷新异常: {str(e)}")
            return None

    async def token_refresh_loop(self):
        """Token刷新循环"""
        while True:
            try:
                current_time = time.time()
                
                # 检查是否需要刷新token
                if current_time - self.last_token_refresh_time >= self.token_refresh_interval:
                    logger.info("Token即将过期，准备刷新...")
                    
                    new_token = await self.refresh_token()
                    if new_token:
                        logger.info("Token刷新成功，准备重新建立连接...")
                        # 设置连接重启标志
                        self.connection_restart_flag = True
                        # 关闭当前WebSocket连接，触发重连
                        if self.ws:
                            await self.ws.close()
                        break
                    else:
                        logger.error("Token刷新失败，将在{}分钟后重试".format(self.token_retry_interval // 60))
                        await asyncio.sleep(self.token_retry_interval)  # 使用配置的重试间隔
                        continue
                
                # 每分钟检查一次
                await asyncio.sleep(60)
                
            except Exception as e:
                logger.error(f"Token刷新循环出错: {e}")
                await asyncio.sleep(60)

    def build_send_custom_message(self, cid, toid, custom_payload):
        """构建闲鱼自定义消息发送包，custom_payload 会被 base64 编码"""
        custom_base64 = str(
            base64.b64encode(json.dumps(custom_payload, ensure_ascii=False).encode("utf-8")),
            "utf-8"
        )
        return {
            "lwp": "/r/MessageSend/sendByReceiverScope",
            "headers": {
                "mid": generate_mid()
            },
            "body": [
                {
                    "uuid": generate_uuid(),
                    "cid": f"{cid}@goofish",
                    "conversationType": 1,
                    "content": {
                        "contentType": 101,
                        "custom": {
                            "type": 1,
                            "data": custom_base64
                        }
                    },
                    "redPointPolicy": 0,
                    "extension": {
                        "extJson": "{}"
                    },
                    "ctx": {
                        "appVersion": "1.0",
                        "platform": "web"
                    },
                    "mtags": {},
                    "msgReadStatusSetting": 1
                },
                {
                    "actualReceivers": [
                        f"{toid}@goofish",
                        f"{self.myid}@goofish"
                    ]
                }
            ]
        }

    async def send_msg(self, ws, cid, toid, text):
        text_payload = {
            "contentType": 1,
            "text": {
                "text": text
            }
        }
        msg = self.build_send_custom_message(cid, toid, text_payload)
        await ws.send(json.dumps(msg, ensure_ascii=False))

    async def send_image_url(self, ws, cid, toid, image_url, width, height, image_type=0):
        """发送已上传到公网/图床的图片 URL"""
        image_url = str(image_url).strip() if image_url else ""
        if not image_url:
            raise ValueError("image_url不能为空")

        image_payload = {
            "atUsers": [],
            "contentType": 2,
            "image": {
                "pics": [
                    {
                        "height": int(height),
                        "type": int(image_type),
                        "url": image_url,
                        "width": int(width)
                    }
                ]
            }
        }
        msg = self.build_send_custom_message(cid, toid, image_payload)
        await ws.send(json.dumps(msg, ensure_ascii=False))
        logger.info(f"已发送图片消息: cid={cid}, toid={toid}, url={image_url}")

    def is_paid_order_status(self, status):
        """判断订单状态是否是付款后、未收货前的售后引导触发阶段"""
        return status in ("买家已付款", "等待卖家发货")

    def is_after_sale_contact_request(self, message):
        """识别已购用户主动索要售后联系方式/客服的消息。"""
        if not message:
            return False
        text = str(message).strip()
        contact_keywords = (
            "售后", "客服", "售后群", "售后图", "加售后", "联系售后",
            "怎么加", "在哪里加", "在哪加", "联系方式"
        )
        return any(keyword in text for keyword in contact_keywords)

    def _strip_goofish_id(self, value):
        """把 123@goofish / 纯数字ID 统一转成纯ID字符串。"""
        if value is None:
            return None
        value = str(value).strip()
        if not value:
            return None
        return value.split("@", 1)[0]

    def extract_item_seller_ids(self, item_info):
        """从闲鱼商品详情里提取可能的卖家ID。"""
        seller_ids = set()

        def add_seller_id(value):
            normalized = self._strip_goofish_id(value)
            if normalized:
                seller_ids.add(normalized)

        if not isinstance(item_info, dict):
            return seller_ids

        for key in ("sellerId", "seller_id", "sellerUserId"):
            add_seller_id(item_info.get(key))

        track_params = item_info.get("trackParams")
        if isinstance(track_params, dict):
            for key in ("sellerId", "seller_id", "sellerUserId"):
                add_seller_id(track_params.get(key))

        for sku_list_key in ("skuList", "idleItemSkuList"):
            sku_list = item_info.get(sku_list_key)
            if not isinstance(sku_list, list):
                continue
            for sku in sku_list:
                if not isinstance(sku, dict):
                    continue
                for key in ("sellerId", "seller_id", "sellerUserId"):
                    add_seller_id(sku.get(key))

        return seller_ids

    def is_my_selling_item(self, item_info):
        """判断商品详情是否属于当前账号正在出售的商品。"""
        myid = self._strip_goofish_id(getattr(self, "myid", ""))
        if not myid:
            return False
        return myid in self.extract_item_seller_ids(item_info)

    def should_skip_not_my_item(self, item_info, item_id=None, chat_id=None):
        """开启只回复本人商品时，非本人出售商品直接跳过。"""
        if not getattr(self, "reply_only_for_my_items", True):
            return False

        if self.is_my_selling_item(item_info):
            return False

        seller_ids = sorted(self.extract_item_seller_ids(item_info))
        logger.info(
            f"检测到非本人出售商品会话，跳过自动处理: item_id={item_id}, chat_id={chat_id}, "
            f"myid={getattr(self, 'myid', '')}, seller_ids={seller_ids or 'missing'}"
        )
        return True

    def _parse_chat_url_params(self, url):
        """从 fleamarket://message_chat?... 链接里解析 itemId/sid。"""
        if not url:
            return {}
        try:
            return {
                key: values[0]
                for key, values in parse_qs(urlparse(str(url)).query).items()
                if values
            }
        except Exception:
            return {}

    def extract_order_info(self, message):
        """
        从不同形态的闲鱼订单推送里提取状态、买家ID、会话ID和商品ID。

        已见过两类结构：
        1. message["3"] 是 {"redReminder": "..."}，只带 chat_id。
        2. message["4"] 是订单卡片详情，redReminder/receiver/reminderUrl 都在里面。
        """
        if not isinstance(message, dict):
            return None

        payload = None
        if isinstance(message.get("4"), dict) and message["4"].get("redReminder"):
            payload = message["4"]
        elif isinstance(message.get("3"), dict) and message["3"].get("redReminder"):
            payload = message["3"]

        if not payload:
            return None

        status = payload.get("redReminder")
        if not status:
            return None

        url_params = self._parse_chat_url_params(payload.get("reminderUrl"))
        chat_id = url_params.get("sid")
        item_id = url_params.get("itemId")

        if not chat_id:
            for key in ("2", "1"):
                value = message.get(key)
                if isinstance(value, str) and "@goofish" in value:
                    chat_id = self._strip_goofish_id(value)
                    break

        myid = str(getattr(self, "myid", ""))
        sender_id = self._strip_goofish_id(payload.get("senderUserId"))
        receiver_id = self._strip_goofish_id(payload.get("receiver"))

        buyer_id = None
        if sender_id and sender_id != myid:
            buyer_id = sender_id
        elif receiver_id and receiver_id != myid:
            buyer_id = receiver_id

        return {
            "status": status,
            "buyer_id": buyer_id,
            "chat_id": chat_id,
            "item_id": item_id,
        }

    def record_paid_order_from_info(self, order_info):
        """
        根据订单推送信息保存已购记录；字段不完整时用历史会话补齐。
        """
        if not order_info or not self.is_paid_order_status(order_info.get("status")):
            return False

        buyer_id = order_info.get("buyer_id")
        chat_id = order_info.get("chat_id")
        item_id = order_info.get("item_id")
        status = order_info.get("status")

        if chat_id and (not buyer_id or not item_id):
            buyer = self.context_manager.get_latest_buyer_by_chat_id(chat_id)
            if buyer:
                buyer_id = buyer_id or buyer.get("buyer_id")
                item_id = item_id or buyer.get("item_id")

        if buyer_id and (not chat_id or not item_id):
            chat = self.context_manager.get_latest_chat_by_user_id(buyer_id)
            if chat:
                chat_id = chat_id or chat.get("chat_id")
                item_id = item_id or chat.get("item_id")

        if not buyer_id or not chat_id or not item_id:
            logger.warning(
                f"已购订单保存失败：字段不完整 buyer_id={buyer_id}, chat_id={chat_id}, item_id={item_id}, status={status}"
            )
            return False

        return self.context_manager.save_paid_order(buyer_id, chat_id, item_id, status)

    def has_paid_order(self, buyer_id, item_id):
        """判断当前买家是否已购买当前商品。"""
        if not hasattr(self.context_manager, "has_paid_order"):
            return False
        try:
            return self.context_manager.has_paid_order(buyer_id, item_id)
        except Exception as e:
            logger.error(f"检查已购订单时出错: {e}")
            return False

    async def send_after_payment_followup(self, websocket, buyer_id=None, chat_id=None, item_id=None, force=False):
        """
        付款后给买家发送固定售后文字和图片。

        订单消息字段不固定：有时给 buyer_id，有时只给 chat_id，有时都给。
        因此优先使用直接解析到的 chat_id/buyer_id，不足时再查历史消息补齐。
        """
        if not getattr(self, "after_payment_followup_enabled", True):
            return False

        buyer_id = str(buyer_id).strip() if buyer_id else ""
        chat_id = str(chat_id).strip() if chat_id else ""
        item_id = str(item_id).strip() if item_id else ""

        if buyer_id and not chat_id:
            chat = self.context_manager.get_latest_chat_by_user_id(buyer_id)
            if not chat:
                logger.warning(f"售后引导发送失败：未找到买家 {buyer_id} 的最近会话")
                return False
            chat_id = chat.get("chat_id")
            item_id = item_id or chat.get("item_id")

        if chat_id and not buyer_id:
            buyer = self.context_manager.get_latest_buyer_by_chat_id(chat_id)
            if not buyer:
                logger.warning(f"售后引导发送失败：未找到会话 {chat_id} 的最近买家")
                return False
            buyer_id = buyer.get("buyer_id")
            item_id = item_id or buyer.get("item_id")

        if not buyer_id:
            logger.warning("售后引导发送失败：buyer_id为空")
            return False
        if not chat_id:
            logger.warning(f"售后引导发送失败：买家 {buyer_id} 缺少chat_id")
            return False

        if not hasattr(self, "sent_payment_followups"):
            self.sent_payment_followups = set()

        dedupe_key = f"{buyer_id}:{chat_id}:{item_id}"
        if not force and dedupe_key in self.sent_payment_followups:
            logger.info(f"售后引导已发送过，跳过重复发送: {dedupe_key}")
            return False

        await self.send_msg(websocket, chat_id, buyer_id, getattr(self, "after_payment_text", "这个是售后➕下"))
        await asyncio.sleep(0.3)
        await self.send_image_url(
            websocket,
            chat_id,
            buyer_id,
            getattr(
                self,
                "after_payment_image_url",
                "https://img.alicdn.com/imgextra/i3/3920813553/O1CN01fJ7TBp1c7KNEZDgSo_!!3920813553-0-xy_chat.jpg"
            ),
            getattr(self, "after_payment_image_width", 1200),
            getattr(self, "after_payment_image_height", 900)
        )
        self.sent_payment_followups.add(dedupe_key)
        logger.info(f"已发送付款后售后引导: buyer_id={buyer_id}, chat_id={chat_id}, item_id={item_id}")
        return True

    async def init(self, ws):
        # 如果没有token或者token过期，获取新token
        if not self.current_token or (time.time() - self.last_token_refresh_time) >= self.token_refresh_interval:
            logger.info("获取初始token...")
            await self.refresh_token()
        
        if not self.current_token:
            logger.error("无法获取有效token，初始化失败")
            raise Exception("Token获取失败")
            
        msg = {
            "lwp": "/reg",
            "headers": {
                "cache-header": "app-key token ua wv",
                "app-key": "444e9908a51d1cb236a27862abc769c9",
                "token": self.current_token,
                "ua": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36 DingTalk(2.1.5) OS(Windows/10) Browser(Chrome/133.0.0.0) DingWeb/2.1.5 IMPaaS DingWeb/2.1.5",
                "dt": "j",
                "wv": "im:3,au:3,sy:6",
                "sync": "0,0;0;0;",
                "did": self.device_id,
                "mid": generate_mid()
            }
        }
        await ws.send(json.dumps(msg))
        # 等待一段时间，确保连接注册完成
        await asyncio.sleep(1)
        msg = {"lwp": "/r/SyncStatus/ackDiff", "headers": {"mid": "5701741704675979 0"}, "body": [
            {"pipeline": "sync", "tooLong2Tag": "PNM,1", "channel": "sync", "topic": "sync", "highPts": 0,
             "pts": int(time.time() * 1000) * 1000, "seq": 0, "timestamp": int(time.time() * 1000)}]}
        await ws.send(json.dumps(msg))
        logger.info('连接注册完成')

    def is_chat_message(self, message):
        """判断是否为用户聊天消息"""
        try:
            return (
                isinstance(message, dict) 
                and "1" in message 
                and isinstance(message["1"], dict)  # 确保是字典类型
                and "10" in message["1"]
                and isinstance(message["1"]["10"], dict)  # 确保是字典类型
                and "reminderContent" in message["1"]["10"]
            )
        except Exception:
            return False

    def is_sync_package(self, message_data):
        """判断是否为同步包消息"""
        try:
            return (
                isinstance(message_data, dict)
                and "body" in message_data
                and "syncPushPackage" in message_data["body"]
                and "data" in message_data["body"]["syncPushPackage"]
                and len(message_data["body"]["syncPushPackage"]["data"]) > 0
            )
        except Exception:
            return False

    def is_typing_status(self, message):
        """判断是否为用户正在输入状态消息"""
        try:
            return (
                isinstance(message, dict)
                and "1" in message
                and isinstance(message["1"], list)
                and len(message["1"]) > 0
                and isinstance(message["1"][0], dict)
                and "1" in message["1"][0]
                and isinstance(message["1"][0]["1"], str)
                and "@goofish" in message["1"][0]["1"]
            )
        except Exception:
            return False

    def is_system_message(self, message):
        """判断是否为系统消息"""
        try:
            return (
                isinstance(message, dict)
                and "3" in message
                and isinstance(message["3"], dict)
                and "needPush" in message["3"]
                and message["3"]["needPush"] == "false"
            )
        except Exception:
            return False
    
    def is_bracket_system_message(self, message):
        """检查是否为带中括号的系统消息"""
        try:
            if not message or not isinstance(message, str):
                return False
            
            clean_message = message.strip()
            # 检查是否以 [ 开头，以 ] 结尾
            if clean_message.startswith('[') and clean_message.endswith(']'):
                logger.debug(f"检测到系统消息: {clean_message}")
                return True
            return False
        except Exception as e:
            logger.error(f"检查系统消息失败: {e}")
            return False

    def is_image_placeholder_message(self, message):
        """判断聊天提醒是否为图片占位消息"""
        return isinstance(message, str) and message.strip() == "[图片]"

    def capture_image_chat_message_if_needed(self, raw_message, send_message):
        """如果聊天消息是图片占位，保存完整原始结构用于分析图片格式"""
        if not self.is_image_placeholder_message(send_message):
            return False

        self.save_message_capture(raw_message, "image_chat_message")
        return True

    def check_toggle_keywords(self, message):
        """检查消息是否包含切换关键词"""
        message_stripped = message.strip()
        return message_stripped in self.toggle_keywords

    def load_persisted_manual_modes(self):
        """启动时从数据库恢复人工接管会话。"""
        if not getattr(self, "persist_manual_mode", True):
            return 0
        if not hasattr(self.context_manager, "get_manual_modes"):
            return 0

        try:
            modes = self.context_manager.get_manual_modes()
            for mode in modes:
                chat_id = str(mode.get("chat_id", "")).strip()
                if not chat_id:
                    continue
                self.manual_mode_conversations.add(chat_id)
                self.manual_mode_timestamps[chat_id] = time.time()

            if modes:
                logger.info(f"已恢复 {len(modes)} 个持久化人工接管会话")
            return len(modes)
        except Exception as e:
            logger.error(f"恢复人工接管状态时出错: {e}")
            return 0

    def is_manual_mode(self, chat_id):
        """检查特定会话是否处于人工接管模式"""
        if chat_id not in self.manual_mode_conversations:
            return False
        
        # manual_mode_timeout <= 0 表示永久人工接管，直到手动恢复自动回复
        timeout = getattr(self, "manual_mode_timeout", 0)
        if timeout and timeout > 0:
            current_time = time.time()
            if chat_id in self.manual_mode_timestamps:
                if current_time - self.manual_mode_timestamps[chat_id] > timeout:
                    # 超时，自动退出人工模式
                    self.exit_manual_mode(chat_id)
                    return False
        
        return True

    def enter_manual_mode(self, chat_id, item_id=None):
        """进入人工接管模式"""
        chat_id = str(chat_id).strip() if chat_id else ""
        if not chat_id:
            return

        self.manual_mode_conversations.add(chat_id)
        self.manual_mode_timestamps[chat_id] = time.time()
        if getattr(self, "persist_manual_mode", True) and hasattr(self.context_manager, "save_manual_mode"):
            self.context_manager.save_manual_mode(chat_id, item_id)

    def exit_manual_mode(self, chat_id):
        """退出人工接管模式"""
        chat_id = str(chat_id).strip() if chat_id else ""
        if not chat_id:
            return

        self.manual_mode_conversations.discard(chat_id)
        if chat_id in self.manual_mode_timestamps:
            del self.manual_mode_timestamps[chat_id]
        if getattr(self, "persist_manual_mode", True) and hasattr(self.context_manager, "remove_manual_mode"):
            self.context_manager.remove_manual_mode(chat_id)

    def toggle_manual_mode(self, chat_id, item_id=None):
        """切换人工接管模式"""
        if self.is_manual_mode(chat_id):
            self.exit_manual_mode(chat_id)
            return "auto"
        else:
            self.enter_manual_mode(chat_id, item_id)
            return "manual"
    
    def format_price(self, price):
        """
        处理逻辑：标准化价格（分转元）
        """
        try:
            return round(float(price) / 100, 2)
        except (ValueError, TypeError):
            # 遇到 None 或脏数据，默认返回 0
            return 0.0
    
    def build_item_description(self, item_info):
        """构建商品描述"""
        
        # 处理 SKU 列表
        clean_skus = []
        raw_sku_list = item_info.get('skuList', [])
        
        for sku in raw_sku_list:
            # 提取规格文本
            specs = [p['valueText'] for p in sku.get('propertyList', []) if p.get('valueText')]
            spec_text = " ".join(specs) if specs else "默认规格"
            
            clean_skus.append({
                "spec": spec_text,
                "price": self.format_price(sku.get('price', 0)),
                "stock": sku.get('quantity', 0)
            })

        # 获取价格
        valid_prices = [s['price'] for s in clean_skus if s['price'] > 0]
        
        if valid_prices:
            min_price = min(valid_prices)
            max_price = max(valid_prices)
            if min_price == max_price:
                price_display = f"¥{min_price}"
            else:
                price_display = f"¥{min_price} - ¥{max_price}" # 价格区间
        else:
            # 如果没有SKU价格，回退使用商品主价格
            main_price = round(float(item_info.get('soldPrice', 0)), 2)
            price_display = f"¥{main_price}"

        summary = {
            "title": item_info.get('title', ''),
            "desc": item_info.get('desc', ''),
            "price_range": price_display,
            "total_stock": item_info.get('quantity', 0),
            "sku_details": clean_skus
        }

        return json.dumps(summary, ensure_ascii=False)

    def is_price_related_question(self, message):
        """判断是否价格/收费相关问题；这类问题需要优先刷新商品信息。"""
        text = str(message or "").lower()
        price_keywords = [
            "价格", "价钱", "多少钱", "多少", "收费", "怎么收", "标价",
            "拍哪个", "哪个链接", "拍这个", "便宜", "优惠", "小刀", "砍价",
            "贵", "元", "¥", "￥", "包邮"
        ]
        return any(keyword in text for keyword in price_keywords)

    def get_current_item_info(self, item_id, current_question):
        """
        获取当前商品信息。

        普通问题使用短缓存；价格/收费问题强制刷新，避免闲鱼商品改价后回复旧价。
        """
        cached_item = self.context_manager.get_item_info(item_id)
        should_refresh = cached_item is None or self.is_price_related_question(current_question)

        if not should_refresh and hasattr(self.context_manager, "is_item_info_stale"):
            should_refresh = self.context_manager.is_item_info_stale(
                item_id,
                getattr(self, "item_info_cache_ttl_seconds", 300)
            )

        if should_refresh:
            logger.info(f"从API刷新商品信息: {item_id}")
            api_result = self.xianyu.get_item_info(item_id)
            if 'data' in api_result and 'itemDO' in api_result['data']:
                item_info = api_result['data']['itemDO']
                self.context_manager.save_item_info(item_id, item_info)
                return item_info

            logger.warning(f"刷新商品信息失败: {api_result}")
            return cached_item

        return cached_item

    def format_item_reply_examples(self, examples):
        """将同商品历史人工回复样例格式化为可注入提示词的RAG参考文本"""
        if not examples:
            return ""

        lines = [
            "【该商品历史人工回答参考】",
            "以下是卖家过去对同一商品的人工回复经验。优先参考回答口径，但仍需结合当前商品信息和当前用户问题，不要机械照抄。"
        ]

        for index, example in enumerate(examples, start=1):
            question = str(example.get("user_question", "")).strip()
            answer = str(example.get("seller_answer", "")).strip()
            if not question or not answer:
                continue

            question = question[:80]
            answer = answer[:100]
            lines.append(f"{index}. 用户问：{question}")
            lines.append(f"   卖家答：{answer}")

        if len(lines) == 2:
            return ""

        lines.append("以上只是参考，最终回复要简短自然，符合当前对话。")
        return "\n".join(lines)

    def learn_from_manual_reply(self, chat_id, item_id, seller_answer):
        """把卖家人工回复保存为同商品RAG学习样例"""
        last_user_message = self.context_manager.get_last_user_message_by_chat(chat_id, item_id)
        if not last_user_message:
            logger.debug(f"会话 {chat_id} 商品 {item_id} 无最近用户消息，跳过人工回复学习")
            return False

        saved = self.context_manager.save_item_reply_example(
            item_id=item_id,
            chat_id=chat_id,
            user_question=last_user_message,
            seller_answer=seller_answer
        )
        if saved:
            logger.info(f"已学习商品 {item_id} 的人工回复样例")
        return saved

    def append_item_reply_examples_to_description(self, item_description, item_id, current_question):
        """检索同商品历史人工回复样例，并附加到商品描述中供模型参考"""
        examples = self.context_manager.get_item_reply_examples(
            item_id=item_id,
            current_question=current_question,
            limit=3
        )
        examples_text = self.format_item_reply_examples(examples)
        if not examples_text:
            return item_description
        return f"{item_description}\n{examples_text}"

    def format_context_for_course_knowledge(self, context):
        """把最近对话转成课程知识库检索用文本。"""
        if not context:
            return ""

        lines = []
        for msg in context[-8:]:
            role = msg.get("role")
            content = str(msg.get("content", "")).strip()
            if role in ("user", "assistant") and content:
                lines.append(f"{role}: {content}")
        return "\n".join(lines)

    def append_course_knowledge_to_description(self, item_description, current_question, context_text=""):
        """把 Markdown 课程知识库中匹配当前问题的片段附加进商品描述。"""
        snippets = self.get_course_knowledge_snippets(
            item_description=item_description,
            current_question=current_question,
            context_text=context_text
        )
        if not snippets:
            return item_description
        return f"{item_description}\n{snippets}"

    def get_course_knowledge_snippets(self, item_description, current_question, context_text=""):
        """从 Markdown 课程知识库的 SQLite FTS 索引中检索相关片段。"""
        md_path = getattr(self, "course_knowledge_path", "data/course_knowledge.md")
        db_path = getattr(
            self,
            "course_knowledge_db_path",
            os.path.splitext(md_path)[0] + "_index.db"
        )
        query = "\n".join([
            str(item_description or ""),
            str(current_question or ""),
            str(context_text or ""),
        ])
        index = CourseKnowledgeIndex(md_path=md_path, db_path=db_path)
        return index.search(query, limit=getattr(self, "course_knowledge_max_blocks", 5))

    def _read_course_knowledge_md(self):
        """读取课程知识库 Markdown；不存在则跳过。"""
        path = getattr(self, "course_knowledge_path", "data/course_knowledge.md")
        if not path or not os.path.exists(path):
            return ""

        try:
            with open(path, "r", encoding="utf-8") as f:
                return f.read()
        except Exception as e:
            logger.error(f"读取课程知识库失败: {e}")
            return ""

    def _split_course_knowledge_md(self, content):
        """拆分课程知识库：全局规则 + 课程块。"""
        lines = content.splitlines()
        global_lines = []
        blocks = []
        current_block = []
        in_global_rules = False

        for raw_line in lines:
            line = raw_line.strip()
            comparable_line = line.lstrip('"').strip()

            if comparable_line.startswith("## 全局规则") or comparable_line.startswith("## 报价规则"):
                in_global_rules = True
                continue

            if comparable_line.startswith("## ") and not comparable_line.startswith("## 全局规则") and not comparable_line.startswith("## 报价规则"):
                in_global_rules = False

            if in_global_rules:
                global_lines.append(raw_line)

            is_new_block = (
                comparable_line.startswith("### ")
                or comparable_line.startswith("- 原始名称：")
                or comparable_line.startswith("- 原始名称:")
            )
            if is_new_block:
                if current_block:
                    blocks.append("\n".join(current_block).strip())
                current_block = [raw_line]
            elif current_block:
                current_block.append(raw_line)

        if current_block:
            blocks.append("\n".join(current_block).strip())

        global_rules = "\n".join(line for line in global_lines if line.strip()).strip()
        return global_rules, [block for block in blocks if block.strip()]

    def _extract_course_query_terms(self, text):
        """提取课程库检索关键词。"""
        normalized = self._normalize_course_text(text)
        terms = set()

        keyword_groups = [
            ["拾伍", "15", "十五"],
            ["思维", "数学"],
            ["英语"],
            ["语文", "美育"],
            ["物理", "格物"],
            ["浅奥"],
            ["纯奥"],
            ["拔尖"],
            ["拔尖创新"],
            ["贯通"],
            ["培优"],
            ["京城名师"],
            ["录播"],
            ["直播"],
            ["定制班"],
            ["强基", "竞赛"],
            ["中考"],
            ["校内满分"],
            ["暑秋"],
            ["寒春"],
            ["试看", "试听", "视频", "感受"],
            ["书", "书本", "纸质书", "电子资料", "电子书"],
            ["A级", "A级", "A+", "A➕", "A＋"],
            ["S级", "s级", "S班", "s班"],
        ]

        for group in keyword_groups:
            if any(self._normalize_course_text(keyword) in normalized for keyword in group):
                terms.update(group)

        patterns = [
            r"\d+升\d+",
            r"\d+年级",
            r"[一二三四五六七八九]年级",
            r"初[一二三123]",
            r"\d+阶",
            r"\d+级",
            r"\d+讲",
            r"20\d{2}",
            r"2[56]暑秋",
            r"2[56]寒春",
        ]
        for pattern in patterns:
            for match in re.findall(pattern, str(text or ""), flags=re.IGNORECASE):
                terms.add(match)
                if match.endswith("年级") and match[:-2].isdigit():
                    terms.add(self._arabic_grade_to_chinese(match))

        return {self._normalize_course_text(term) for term in terms if str(term).strip()}

    def _score_course_knowledge_block(self, block, query_terms):
        """按关键词命中给课程块打分。"""
        normalized_block = self._normalize_course_text(block)
        score = 0
        for term in query_terms:
            if term and term in normalized_block:
                score += max(1, min(len(term), 6))

        if "推荐回复" in block and ("试看" in query_terms or "试听" in query_terms or "视频" in query_terms):
            score += 3
        return score

    def _normalize_course_text(self, text):
        """课程关键词统一化，方便匹配。"""
        normalized = str(text or "").lower()
        replacements = {
            "➕": "+",
            "＋": "+",
            "ａ": "a",
            "Ａ": "a",
            "ｓ": "s",
            "Ｓ": "s",
            "十五": "拾伍",
            "15": "拾伍",
            "一年级": "1年级",
            "二年级": "2年级",
            "三年级": "3年级",
            "四年级": "4年级",
            "五年级": "5年级",
            "六年级": "6年级",
            "七年级": "7年级",
            "八年级": "8年级",
            "九年级": "9年级",
            "初一": "7年级",
            "初二": "8年级",
            "初三": "9年级",
        }
        for old, new in replacements.items():
            normalized = normalized.replace(old.lower(), new.lower())
        return normalized

    def _arabic_grade_to_chinese(self, grade):
        """把 4年级 这类写法补充成中文年级关键词。"""
        mapping = {
            "1年级": "一年级",
            "2年级": "二年级",
            "3年级": "三年级",
            "4年级": "四年级",
            "5年级": "五年级",
            "6年级": "六年级",
            "7年级": "七年级",
            "8年级": "八年级",
            "9年级": "九年级",
        }
        return mapping.get(str(grade), str(grade))

    def save_message_capture(self, message, reason="message"):
        """保存未知/非文本消息原始结构，方便分析图片消息格式"""
        if not getattr(self, "capture_non_chat_messages", True):
            return ""

        capture_dir = getattr(self, "message_capture_dir", "data/message_captures")
        os.makedirs(capture_dir, exist_ok=True)

        safe_reason = "".join(
            ch if ch.isalnum() or ch in ("_", "-") else "_"
            for ch in str(reason)
        ).strip("_") or "message"
        timestamp = time.strftime("%Y%m%d_%H%M%S")
        suffix = int(time.time() * 1000) % 1000000
        file_path = os.path.join(capture_dir, f"{safe_reason}_{timestamp}_{suffix}.json")

        payload = {
            "reason": reason,
            "captured_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "message": message,
        }
        with open(file_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2, default=str)

        logger.info(f"已保存消息抓包: {file_path}")
        return file_path

    async def handle_message(self, message_data, websocket):
        """处理所有类型的消息"""
        try:

            try:
                message = message_data
                ack = {
                    "code": 200,
                    "headers": {
                        "mid": message["headers"]["mid"] if "mid" in message["headers"] else generate_mid(),
                        "sid": message["headers"]["sid"] if "sid" in message["headers"] else '',
                    }
                }
                if 'app-key' in message["headers"]:
                    ack["headers"]["app-key"] = message["headers"]["app-key"]
                if 'ua' in message["headers"]:
                    ack["headers"]["ua"] = message["headers"]["ua"]
                if 'dt' in message["headers"]:
                    ack["headers"]["dt"] = message["headers"]["dt"]
                await websocket.send(json.dumps(ack))
            except Exception as e:
                pass

            # 如果不是同步包消息，直接返回
            if not self.is_sync_package(message_data):
                return

            # 获取并解密数据
            sync_data = message_data["body"]["syncPushPackage"]["data"][0]
            
            # 检查是否有必要的字段
            if "data" not in sync_data:
                logger.debug("同步包中无data字段")
                return

            # 解密数据
            try:
                data = sync_data["data"]
                try:
                    data = base64.b64decode(data).decode("utf-8")
                    data = json.loads(data)
                    # logger.info(f"无需解密 message: {data}")
                    self.save_message_capture(data, "plain_sync_data")
                    return
                except Exception as e:
                    # logger.info(f'加密数据: {data}')
                    decrypted_data = decrypt(data)
                    message = json.loads(decrypted_data)
            except Exception as e:
                logger.error(f"消息解密失败: {e}")
                return

            # 判断是否为订单状态消息。付款后售后图走固定规则，不走大模型提示词。
            order_info = self.extract_order_info(message)
            order_status = order_info["status"] if order_info else None

            if order_info and (order_status in ("等待买家付款", "交易关闭") or self.is_paid_order_status(order_status)):
                buyer_id = order_info.get("buyer_id")
                chat_id = order_info.get("chat_id")
                item_id = order_info.get("item_id")
                user_label = buyer_id or f"chat:{chat_id}" or "unknown"
                user_url = f'https://www.goofish.com/personal?userId={user_label}'

                if order_status == '等待买家付款':
                    logger.info(f'等待买家 {user_url} 付款')
                    return
                if order_status == '交易关闭':
                    logger.info(f'买家 {user_url} 交易关闭')
                    return

                if item_id:
                    item_info = self.get_current_item_info(item_id, order_status)
                    if not item_info:
                        logger.warning(f"订单状态处理跳过：无法获取商品信息 item_id={item_id}, status={order_status}")
                        return
                    if self.should_skip_not_my_item(item_info, item_id=item_id, chat_id=chat_id):
                        return
                elif getattr(self, "reply_only_for_my_items", True):
                    logger.info(f"订单状态处理跳过：缺少item_id，无法确认是否本人出售商品 status={order_status}, chat_id={chat_id}")
                    return

                logger.info(f'买家 {user_url} 订单状态: {order_status}，准备发送付款后售后引导')
                self.record_paid_order_from_info(order_info)
                await self.send_after_payment_followup(
                    websocket,
                    buyer_id=buyer_id,
                    chat_id=chat_id,
                    item_id=item_id
                )
                return

            # 判断消息类型
            if self.is_typing_status(message):
                logger.debug("用户正在输入")
                return
            elif not self.is_chat_message(message):
                logger.debug("其他非聊天消息")
                logger.debug(f"原始消息: {message}")
                self.save_message_capture(message, "non_chat_message")
                return

            # 处理聊天消息
            create_time = int(message["1"]["5"])
            send_user_name = message["1"]["10"]["reminderTitle"]
            send_user_id = message["1"]["10"]["senderUserId"]
            send_message = message["1"]["10"]["reminderContent"]
            
            # 时效性验证（过滤5分钟前消息）
            if (time.time() * 1000 - create_time) > self.message_expire_time:
                logger.debug("过期消息丢弃")
                return
                
            # 获取商品ID和会话ID
            url_info = message["1"]["10"]["reminderUrl"]
            item_id = url_info.split("itemId=")[1].split("&")[0] if "itemId=" in url_info else None
            chat_id = message["1"]["2"].split('@')[0]
            
            if not item_id:
                logger.warning("无法获取商品ID")
                return

            # 先确认这个商品是不是当前账号自己出售的。自己作为买家咨询别人商品时，
            # 对方卖家发来的消息 senderUserId != self.myid，不能当成“我的买家”自动回复。
            item_info = self.get_current_item_info(item_id, send_message)
            if not item_info:
                logger.warning(f"获取商品信息失败: {item_id}")
                return
            if self.should_skip_not_my_item(item_info, item_id=item_id, chat_id=chat_id):
                return

            if self.capture_image_chat_message_if_needed(message, send_message):
                logger.info("检测到图片聊天消息，已保存原始结构用于分析")
                return

            # 检查是否为卖家（自己）发送的控制命令
            if send_user_id == self.myid:
                logger.debug("检测到卖家消息，检查是否为控制命令")
                
                # 检查切换命令
                if self.check_toggle_keywords(send_message):
                    mode = self.toggle_manual_mode(chat_id, item_id)
                    if mode == "manual":
                        logger.info(f"🔴 已接管会话 {chat_id} (商品: {item_id})")
                    else:
                        logger.info(f"🟢 已恢复会话 {chat_id} 的自动回复 (商品: {item_id})")
                    return
                
                # 记录卖家人工回复
                manual_context = self.context_manager.get_context_by_chat(chat_id)
                self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", send_message)
                self.learn_from_manual_reply(chat_id, item_id, send_message)
                if getattr(bot, "agent_v2_enabled", False):
                    bot.capture_manual_reply(
                        chat_id=chat_id,
                        item_id=item_id,
                        context=manual_context,
                        seller_reply=send_message,
                    )
                logger.info(f"卖家人工回复 (会话: {chat_id}, 商品: {item_id}): {send_message}")
                return
            
            logger.info(f"用户: {send_user_name} (ID: {send_user_id}), 商品: {item_id}, 会话: {chat_id}, 消息: {send_message}")
            
            
            # 如果当前会话处于人工接管模式，不进行自动回复
            if self.is_manual_mode(chat_id):
                logger.info(f"🔴 会话 {chat_id} 处于人工接管模式，跳过自动回复")
                # 添加用户消息到上下文
                self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                return
            # 检查是否为带中括号的系统消息
            if self.is_bracket_system_message(send_message):
                logger.info(f"检测到系统消息：'{send_message}'，跳过自动回复")
                return
            if self.is_system_message(message):
                logger.debug("系统消息，跳过处理")
                return

            ext_json = message["1"]["10"].get("extJson", "")
            message_id = extract_message_id(url_info, ext_json)
            dedupe_key = build_dedupe_key(
                message_id,
                chat_id,
                send_user_id,
                item_id,
                create_time,
                send_message,
            )
            if not self.customer_service_repository.claim_message(dedupe_key, chat_id):
                logger.info(f"跳过重复聊天消息: {dedupe_key}")
                return

            is_paid_customer = self.has_paid_order(send_user_id, item_id)
            if is_paid_customer:
                logger.info(f"检测到已购用户售后咨询: user_id={send_user_id}, item_id={item_id}, chat_id={chat_id}")

            if is_paid_customer and self.is_after_sale_contact_request(send_message):
                self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                sent = await self.send_after_payment_followup(
                    websocket,
                    buyer_id=send_user_id,
                    chat_id=chat_id,
                    item_id=item_id,
                    force=True
                )
                if sent:
                    self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", self.after_payment_text)
                return

            # 获取完整的对话上下文；课程知识库检索也会用最近上下文判断“浅奥/拔尖”等承接含义
            context = self.context_manager.get_context_by_chat(chat_id)

            item_description=f"当前商品的信息如下：{self.build_item_description(item_info)}"
            if not getattr(bot, "agent_v2_enabled", False):
                context_text = self.format_context_for_course_knowledge(context)
                item_description = self.append_course_knowledge_to_description(
                    item_description,
                    send_message,
                    context_text=context_text
                )
                item_description = self.append_item_reply_examples_to_description(
                    item_description,
                    item_id,
                    send_message
                )

            # 生成回复
            bot_reply = bot.generate_reply(
                send_message,
                item_description,
                context=context,
                after_sale=is_paid_customer,
                chat_id=chat_id,
                item_id=item_id,
            )
            
            # 检查是否需要回复
            if bot_reply == "-":
                logger.info(f"[无需回复] 用户 {send_user_name} 的消息被识别为无需回复类型")
                return
            
            # 添加用户消息到上下文
            self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
            
            # 检查是否为价格意图，如果是则增加议价次数
            if bot.last_intent == "price":
                self.context_manager.increment_bargain_count_by_chat(chat_id)
                bargain_count = self.context_manager.get_bargain_count_by_chat(chat_id)
                logger.info(f"用户 {send_user_name} 对商品 {item_id} 的议价次数: {bargain_count}")
            
            # 添加机器人回复到上下文
            self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", bot_reply)
            
            logger.info(f"机器人回复: {bot_reply}")
            
            # 模拟人工输入延迟
            if self.simulate_human_typing:
                # 基础延迟 0-1秒 + 每字 0.1-0.3秒
                base_delay = random.uniform(0, 1)
                typing_delay = len(bot_reply) * random.uniform(0.1, 0.3)
                total_delay = base_delay + typing_delay
                # 设置最大延迟上限，防止过长回复等待太久
                total_delay = min(total_delay, 10.0)
                
                logger.info(f"模拟人工输入，延迟发送 {total_delay:.2f} 秒...")
                await asyncio.sleep(total_delay)
                
            await self.send_msg(websocket, chat_id, send_user_id, bot_reply)
            
        except Exception as e:
            logger.error(f"处理消息时发生错误: {str(e)}")
            logger.debug(f"原始消息: {message_data}")

    async def send_heartbeat(self, ws):
        """发送心跳包并等待响应"""
        try:
            heartbeat_mid = generate_mid()
            heartbeat_msg = {
                "lwp": "/!",
                "headers": {
                    "mid": heartbeat_mid
                }
            }
            await ws.send(json.dumps(heartbeat_msg))
            self.last_heartbeat_time = time.time()
            logger.debug("心跳包已发送")
            return heartbeat_mid
        except Exception as e:
            logger.error(f"发送心跳包失败: {e}")
            raise

    async def heartbeat_loop(self, ws):
        """心跳维护循环"""
        while True:
            try:
                current_time = time.time()
                
                # 检查是否需要发送心跳
                if current_time - self.last_heartbeat_time >= self.heartbeat_interval:
                    await self.send_heartbeat(ws)
                
                # 检查上次心跳响应时间，如果超时则认为连接已断开
                if (current_time - self.last_heartbeat_response) > (self.heartbeat_interval + self.heartbeat_timeout):
                    logger.warning("心跳响应超时，可能连接已断开")
                    break
                
                await asyncio.sleep(1)
            except Exception as e:
                logger.error(f"心跳循环出错: {e}")
                break

    async def handle_heartbeat_response(self, message_data):
        """处理心跳响应"""
        try:
            if (
                isinstance(message_data, dict)
                and "headers" in message_data
                and "mid" in message_data["headers"]
                and "code" in message_data
                and message_data["code"] == 200
            ):
                self.last_heartbeat_response = time.time()
                logger.debug("收到心跳响应")
                return True
        except Exception as e:
            logger.error(f"处理心跳响应出错: {e}")
        return False

    async def process_memory_learning_once(self):
        if not getattr(bot, "agent_v2_enabled", False):
            return 0
        return await asyncio.to_thread(bot.process_pending_memories, 5)

    async def memory_learning_loop(self):
        while True:
            try:
                processed = await self.process_memory_learning_once()
                await asyncio.sleep(2 if processed else 5)
            except asyncio.CancelledError:
                raise
            except Exception as error:
                logger.error(f"人工记忆学习循环失败: {error}")
                await asyncio.sleep(5)

    def start_memory_learning_task(self):
        if not getattr(bot, "agent_v2_enabled", False):
            return None
        current_task = getattr(self, "memory_learning_task", None)
        if current_task is not None and not current_task.done():
            return current_task
        self.memory_learning_task = asyncio.create_task(
            self.memory_learning_loop()
        )
        return self.memory_learning_task

    async def main(self):
        while True:
            try:
                # 重置连接重启标志
                self.connection_restart_flag = False
                
                headers = {
                    "Cookie": self.cookies_str,
                    "Host": "wss-goofish.dingtalk.com",
                    "Connection": "Upgrade",
                    "Pragma": "no-cache",
                    "Cache-Control": "no-cache",
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/133.0.0.0 Safari/537.36",
                    "Origin": "https://www.goofish.com",
                    "Accept-Encoding": "gzip, deflate, br, zstd",
                    "Accept-Language": "zh-CN,zh;q=0.9",
                }

                async with websockets.connect(self.base_url, extra_headers=headers) as websocket:
                    self.ws = websocket
                    await self.init(websocket)
                    
                    # 初始化心跳时间
                    self.last_heartbeat_time = time.time()
                    self.last_heartbeat_response = time.time()
                    
                    # 启动心跳任务
                    self.heartbeat_task = asyncio.create_task(self.heartbeat_loop(websocket))
                    
                    # 启动token刷新任务
                    self.token_refresh_task = asyncio.create_task(self.token_refresh_loop())

                    # V2 开启时启动持久化人工记忆学习任务
                    self.start_memory_learning_task()
                    
                    async for message in websocket:
                        try:
                            # 检查是否需要重启连接
                            if self.connection_restart_flag:
                                logger.info("检测到连接重启标志，准备重新建立连接...")
                                break
                                
                            message_data = json.loads(message)
                            
                            # 处理心跳响应
                            if await self.handle_heartbeat_response(message_data):
                                continue
                            
                            # 发送通用ACK响应
                            if "headers" in message_data and "mid" in message_data["headers"]:
                                ack = {
                                    "code": 200,
                                    "headers": {
                                        "mid": message_data["headers"]["mid"],
                                        "sid": message_data["headers"].get("sid", "")
                                    }
                                }
                                # 复制其他可能的header字段
                                for key in ["app-key", "ua", "dt"]:
                                    if key in message_data["headers"]:
                                        ack["headers"][key] = message_data["headers"][key]
                                await websocket.send(json.dumps(ack))
                            
                            # 处理其他消息
                            await self.handle_message(message_data, websocket)
                                
                        except json.JSONDecodeError:
                            logger.error("消息解析失败")
                        except Exception as e:
                            logger.error(f"处理消息时发生错误: {str(e)}")
                            logger.debug(f"原始消息: {message}")

            except websockets.exceptions.ConnectionClosed:
                logger.warning("WebSocket连接已关闭")
                
            except Exception as e:
                logger.error(f"连接发生错误: {e}")
                
            finally:
                # 清理任务
                if self.heartbeat_task:
                    self.heartbeat_task.cancel()
                    try:
                        await self.heartbeat_task
                    except asyncio.CancelledError:
                        pass
                        
                if self.token_refresh_task:
                    self.token_refresh_task.cancel()
                    try:
                        await self.token_refresh_task
                    except asyncio.CancelledError:
                        pass

                if self.memory_learning_task:
                    self.memory_learning_task.cancel()
                    try:
                        await self.memory_learning_task
                    except asyncio.CancelledError:
                        pass
                    self.memory_learning_task = None
                
                # 如果是主动重启，立即重连；否则等待5秒
                if self.connection_restart_flag:
                    logger.info("主动重启连接，立即重连...")
                else:
                    logger.info("等待5秒后重连...")
                    await asyncio.sleep(5)



def check_and_complete_env():
    """检查并补全关键环境变量"""
    # 定义关键变量及其默认无效值（占位符）
    critical_vars = {
        "API_KEY": "默认使用通义千问,apikey通过百炼模型平台获取",
        "COOKIES_STR": "your_cookies_here"
    }
    
    env_path = ".env"
    updated = False
    
    for key, placeholder in critical_vars.items():
        curr_val = os.getenv(key)
        
        # 如果变量未设置，或者值等于占位符
        if not curr_val or curr_val == placeholder:
            logger.warning(f"配置项 [{key}] 未设置或为默认值，请输入")
            while True:
                val = input(f"请输入 {key}: ").strip()
                if val:
                    # 更新当前环境
                    os.environ[key] = val
                    
                    # 尝试持久化到 .env
                    try:
                        # 如果没有.env文件，先创建
                        if not os.path.exists(env_path):
                            with open(env_path, 'w', encoding='utf-8') as f:
                                pass # Create empty file
                        
                        set_key(env_path, key, val)
                        updated = True
                    except Exception as e:
                        logger.warning(f"无法自动写入.env文件，请手动保存: {e}")
                    break
                else:
                    print(f"{key} 不能为空，请重新输入")
    
    if updated:
        logger.info("新的配置已保存/更新至 .env 文件中")


if __name__ == '__main__':
    # 加载环境变量
    if os.path.exists(".env"):
        load_dotenv()
        logger.info("已加载 .env 配置")
    
    if os.path.exists(".env.example"):
        load_dotenv(".env.example")  # 不会覆盖已存在的变量
        logger.info("已加载 .env.example 默认配置")
    
    # 配置日志级别
    log_level = os.getenv("LOG_LEVEL", "DEBUG").upper()
    logger.remove()  # 移除默认handler
    logger.add(
        sys.stderr,
        level=log_level,
        format="<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <8}</level> | <cyan>{name}</cyan>:<cyan>{function}</cyan>:<cyan>{line}</cyan> - <level>{message}</level>"
    )
    logger.info(f"日志级别设置为: {log_level}")
    
    # 交互式检查并补全配置
    check_and_complete_env()
    
    cookies_str = os.getenv("COOKIES_STR")
    agent_v2_config = AgentV2Config.from_env()
    bot = XianyuReplyBot(agent_v2_config=agent_v2_config)
    xianyuLive = XianyuLive(
        cookies_str,
        agent_v2_config=agent_v2_config,
    )
    # 常驻进程
    asyncio.run(xianyuLive.main())
