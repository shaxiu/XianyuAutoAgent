import base64
import json
import asyncio
import time
import os
import websockets
from loguru import logger
from dotenv import load_dotenv, set_key
from XianyuApis import XianyuApis
import sys
import random
from datetime import datetime
from pathlib import Path
import math


from utils.xianyu_utils import generate_mid, generate_uuid, trans_cookies, generate_device_id, decrypt
from XianyuAgent import XianyuReplyBot
from context_manager import ChatContextManager
from xianyu_telegram_bridge import TelegramBridge
from xianyu_state import UnifiedState


class XianyuLive:
    def __init__(self, cookies_str):
        self.xianyu = XianyuApis()
        self.base_url = 'wss://wss-goofish.dingtalk.com/'
        self.cookies_str = cookies_str
        self.cookies = trans_cookies(cookies_str)
        self.xianyu.session.cookies.update(self.cookies)  # 直接使用 session.cookies.update
        self.myid = self.cookies['unb']
        self.device_id = generate_device_id(self.myid)
        self.context_manager = ChatContextManager(
            db_path=os.getenv("XIANYU_STATE_DB", "data/xianyu_agent.db")
        )
        self.tg_bridge = TelegramBridge.from_env(
            account_name=os.getenv("TG_BRIDGE_ACCOUNT_NAME") or self.cookies.get("tracknick") or self.myid,
            service_name=os.getenv("TG_BRIDGE_SERVICE_NAME", "xianyuautoagent"),
            account_path=os.getcwd(),
        )
        if self.tg_bridge.enabled:
            logger.info("Telegram bridge 已启用")
        self.project_notify_timestamps = {}
        self.last_token_error = None
        self.connection_alert_active = False
        self.risk_pause_until = 0
        self.risk_control_backoff_seconds = int(os.getenv("RISK_CONTROL_BACKOFF_SECONDS", "1800"))

        # 心跳相关配置
        self.heartbeat_interval = int(os.getenv("HEARTBEAT_INTERVAL", "15"))  # 心跳间隔，默认15秒
        self.heartbeat_timeout = int(os.getenv("HEARTBEAT_TIMEOUT", "20"))    # 心跳超时，默认20秒，避免模型回复期间误重连
        self.last_heartbeat_time = 0
        self.last_heartbeat_response = 0
        self.heartbeat_task = None
        self.ws = None

        # Token刷新相关配置
        self.token_refresh_interval = int(os.getenv("TOKEN_REFRESH_INTERVAL", "14400"))  # Token刷新间隔，默认4小时，减少主动刷新频率
        self.token_retry_interval = int(os.getenv("TOKEN_RETRY_INTERVAL", "900"))       # Token重试间隔，默认15分钟
        self.last_token_refresh_time = 0
        self.current_token = None
        self.token_refresh_task = None
        self.tg_bridge_task = None
        self.tg_outbox_task = None
        self.panel_direct_send_task = None
        self.connection_restart_flag = False  # 连接重启标志

        # 人工接管相关配置
        self.manual_mode_conversations = set()  # 存储处于人工接管模式的会话ID
        self.manual_mode_timeout = int(os.getenv("MANUAL_MODE_TIMEOUT", "1800"))  # 人工接管超时时间，默认30分钟
        self.manual_mode_timestamps = {}  # 记录进入人工模式的时间

        # 消息过期时间配置
        self.message_expire_time = int(os.getenv("MESSAGE_EXPIRE_TIME", "300000"))  # 消息过期时间，默认5分钟

        # 人工接管关键词，从环境变量读取
        self.toggle_keywords = os.getenv("TOGGLE_KEYWORDS", "。")

        # 模拟人工输入配置
        self.simulate_human_typing = os.getenv("SIMULATE_HUMAN_TYPING", "False").lower() == "true"
        self.status_panel_interval = int(os.getenv("TG_STATUS_PANEL_INTERVAL_SECONDS", "300"))
        self.tg_update_long_poll_timeout = max(0, int(os.getenv("TG_UPDATE_LONG_POLL_TIMEOUT_SECONDS", "20")))
        self.tg_update_error_sleep = max(0.5, float(os.getenv("TG_UPDATE_ERROR_SLEEP_SECONDS", "2")))
        self.tg_outbox_poll_interval = max(0.05, float(os.getenv("TG_OUTBOX_POLL_INTERVAL_SECONDS", "0.2")))
        self.panel_direct_send_poll_interval = max(0.05, float(os.getenv("PANEL_DIRECT_SEND_POLL_INTERVAL_SECONDS", "0.2")))
        self.last_status_panel_update = 0
        self.unified_state = UnifiedState(os.getenv("XIANYU_STATE_DB", "data/xianyu_agent.db"))
        self.recent_order_updates = {}
        self.payment_uncertain_grace_seconds = int(os.getenv("PAYMENT_UNCERTAIN_GRACE_SECONDS", "30"))
        self.pending_payment_uncertain_alerts = {}
        self.pending_ws_rpcs = {}
        self.last_heartbeat_mid = ""
        self.ws_rpc_timeout = float(os.getenv("XIANYU_WS_RPC_TIMEOUT_SECONDS", "20"))
        self.recent_media_message_refs = {}
        self.pending_customer_media_placeholders = {}
        self.used_media_message_refs = {}
        self.pending_customer_media_resolve_tasks = set()
        self.pending_customer_media_reschedule_tasks = set()
        self.last_too_long_sync_at = 0

    def update_status_panel(self, status="在线", detail="运行正常", last_error="无"):
        bridge = getattr(self, "tg_bridge", None)
        if not bridge or not getattr(bridge, "enabled", False):
            return
        try:
            bridge.update_status_panel(
                status=status,
                detail=detail,
                last_connected_at=bridge.get_state("last_connected_at", ""),
                last_heartbeat_at=bridge.get_state("last_heartbeat_at", ""),
                queue_count=bridge.count_outbox_by_status("pending"),
                last_error=last_error,
            )
            self.last_status_panel_update = time.time()
        except Exception as e:
            logger.error(f"Telegram状态面板更新失败: {e}")

    def maybe_update_status_panel(self, status="在线", detail="运行正常", last_error="无"):
        if time.time() - getattr(self, "last_status_panel_update", 0) < getattr(self, "status_panel_interval", 300):
            return
        self.update_status_panel(status, detail, last_error)

    def mark_account_recovered(self, detail="Token 已刷新成功，WebSocket 已重新连接，心跳正常"):
        bridge = getattr(self, "tg_bridge", None)
        if not bridge or not getattr(bridge, "enabled", False):
            self.connection_alert_active = False
            return
        self.update_status_panel("在线", detail, "无")
        if self.connection_alert_active:
            self.notify_project_throttled(
                "account_recovered",
                lambda: bridge.notify_account_recovered(bridge.account_name, bridge.count_outbox_by_status("pending")),
                min_interval=600,
            )
        self.connection_alert_active = False

    def maybe_notify_status_incident(self, key, title, status, reason, suggestion, min_interval=1800):
        self.notify_project_throttled(
            f"status_incident_{key}",
            lambda: self.tg_bridge.notify_status_incident(title, status, reason, suggestion),
            min_interval=min_interval,
        )

    def notify_project_throttled(self, key, notify_fn, min_interval=600):
        now = time.time()
        last = self.project_notify_timestamps.get(key, 0)
        if now - last < min_interval:
            return
        self.project_notify_timestamps[key] = now
        try:
            notify_fn()
        except Exception as e:
            logger.error(f"Telegram项目通知失败: {e}")

    def notify_connection_exception(self, exc):
        error_text = str(exc)
        if self.is_transient_connection_error(exc):
            logger.warning(f"检测到临时网络/DNS错误，跳过 Cookie 异常告警: {error_text}")
            self.update_status_panel("自动重连中", "临时网络/DNS抖动，正在自动重连", error_text[:120])
            return
        if error_text == "TOKEN_UNAVAILABLE" and self.last_token_error == "REMOTE_RATE_LIMIT":
            logger.warning("Token接口限流退避中，跳过Cookie异常告警")
            self.connection_alert_active = True
            self.update_status_panel("自动重连中", "Token接口临时限流，等待退避重试", self.last_token_error)
            return
        if error_text == "TOKEN_UNAVAILABLE" and self.last_token_error in {"TRANSIENT_NETWORK_ERROR", "TOKEN_REFRESH_EXCEPTION"}:
            self.update_status_panel("自动回复暂停", "闲鱼接口暂时不可用，正在自动重连", self.last_token_error)
            self.maybe_notify_status_incident(
                "token_transient",
                "闲鱼接口暂时不可用",
                "自动回复暂停，正在重试",
                self.last_token_error,
                "通常不用处理，等系统自动重试；如果持续超过 10 分钟，检查本机网络、代理和 Docker 网络",
                min_interval=1800,
            )
            self.notify_project_throttled(
                "connection_transient_exception",
                lambda: self.tg_bridge.notify_account_alert(self.tg_bridge.account_name, "闲鱼接口暂时不可用", f"服务正在自动重连，错误：{self.last_token_error}"),
            )
            return
        self.connection_alert_active = True
        self.update_status_panel("异常", "连接异常，正在自动重连", error_text[:120])
        self.maybe_notify_status_incident(
            "auth_or_cookie",
            "可能是 Cookie 或登录异常",
            "异常，正在自动重连",
            error_text[:120],
            "先打开 Chrome 闲鱼消息页确认登录；如有滑块或验证先手动通过；然后让 CK 守护器刷新 Cookie，必要时再重启容器",
            min_interval=1800,
        )
        self.notify_project_throttled(
            "connection_exception",
            lambda: self.tg_bridge.notify_account_alert(self.tg_bridge.account_name, "Cookie 或登录异常", f"服务正在自动重连，错误：{error_text[:80]}"),
        )

    def is_transient_connection_error(self, exc):
        """识别短暂网络/DNS抖动，避免误报为 Cookie 或登录异常。"""
        error_text = str(exc)
        transient_markers = [
            "[Errno -3] Try again",
            "Temporary failure in name resolution",
            "NameResolutionError",
            "nodename nor servname provided",
            "Name or service not known",
            "gaierror",
        ]
        return any(marker in error_text for marker in transient_markers)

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
                self.last_token_error = None
                self.risk_pause_until = 0
                logger.info("Token刷新成功")
                return new_token
            else:
                error_code = token_result.get("error") if isinstance(token_result, dict) else None
                self.last_token_error = error_code or "TOKEN_REFRESH_FAILED"
                if error_code == "RGV587_ERROR":
                    logger.error(f"Token刷新失败: {token_result}")
                    self.risk_pause_until = time.time() + self.risk_control_backoff_seconds
                    logger.warning(f"触发闲鱼风控，暂停重试 {self.risk_control_backoff_seconds} 秒，等待 CK 守护器刷新")
                    self.notify_project_throttled(
                        "token_risk_control",
                        lambda: self.tg_bridge.notify_account_alert(self.tg_bridge.account_name, "登录验证触发", "服务已暂停高频重试，等待 Chrome CK 守护器刷新"),
                    )
                elif error_code in {"TRANSIENT_NETWORK_ERROR", "REMOTE_RATE_LIMIT"}:
                    retry_delay = max(self.token_retry_interval, 600)
                    self.risk_pause_until = time.time() + retry_delay
                    logger.warning(f"Token刷新暂时失败: {token_result}，{retry_delay} 秒后重试")
                elif error_code == "AUTH_LOGIN_REQUIRED":
                    logger.error(f"Token刷新失败: {token_result}")
                    self.notify_project_throttled(
                        "auth_login_required",
                        lambda: self.tg_bridge.notify_account_alert(self.tg_bridge.account_name, "登录状态过期", "Cookie 登录态失效，需要在 Chrome 恢复登录"),
                    )
                else:
                    logger.error(f"Token刷新失败: {token_result}")
                    self.notify_project_throttled(
                        "token_refresh_failed",
                        lambda: self.tg_bridge.notify_account_alert(self.tg_bridge.account_name, "Token刷新失败", f"错误：{str(token_result)[:120]}"),
                    )
                return None

        except Exception as e:
            logger.error(f"Token刷新异常: {str(e)}")
            self.last_token_error = "TOKEN_REFRESH_EXCEPTION"
            retry_delay = max(self.token_retry_interval, 600)
            self.risk_pause_until = time.time() + retry_delay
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
                        if self.risk_pause_until and time.time() < self.risk_pause_until:
                            retry_delay = max(1, int(self.risk_pause_until - time.time()))
                        else:
                            retry_delay = self.token_retry_interval
                        logger.error("Token刷新失败，将在{}分钟后重试".format(max(1, retry_delay // 60)))
                        await asyncio.sleep(retry_delay)
                        continue

                # 每分钟检查一次
                await asyncio.sleep(60)

            except Exception as e:
                logger.error(f"Token刷新循环出错: {e}")
                await asyncio.sleep(60)

    def format_auto_reply_text(self, text):
        text = str(text or "")
        return text if text.startswith("🤖") else f"🤖{text}"

    def recent_auto_reply_exists(self, chat_id, content, within_seconds=300):
        return self.context_manager.recent_assistant_message_exists(
            chat_id,
            self.format_auto_reply_text(content),
            within_seconds=within_seconds,
        ) or self.context_manager.recent_assistant_message_exists(
            chat_id,
            content,
            within_seconds=within_seconds,
        )

    async def send_auto_reply_msg(self, ws, cid, toid, text):
        await self.send_msg(ws, cid, toid, self.format_auto_reply_text(text))

    async def send_msg(self, ws, cid, toid, text):
        message_text = text
        text = {
            "contentType": 1,
            "text": {
                "text": text
            }
        }
        text_base64 = str(base64.b64encode(json.dumps(text).encode('utf-8')), 'utf-8')
        msg = {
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
                            "data": text_base64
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
        await ws.send(json.dumps(msg))
        logger.info(f"发送消息完成: 会话={cid}, 接收方={toid}, 内容={message_text}")

    async def init(self, ws):
        # 如果没有token或者token过期，获取新token
        if self.current_token and self.risk_pause_until and time.time() < self.risk_pause_until:
            logger.warning("Token刷新退避中，继续使用现有 token 建立连接")
        elif not self.current_token or (time.time() - self.last_token_refresh_time) >= self.token_refresh_interval:
            logger.info("获取初始token...")
            await self.refresh_token()

        if not self.current_token:
            logger.error("无法获取有效token，初始化失败")
            raise Exception("TOKEN_UNAVAILABLE")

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
        self.tg_bridge.set_state("last_connected_at", self.tg_bridge.now())
        msg = {"lwp": "/r/SyncStatus/ackDiff", "headers": {"mid": "5701741704675979 0"}, "body": [
            {"pipeline": "sync", "tooLong2Tag": "PNM,1", "channel": "sync", "topic": "sync", "highPts": 0,
             "pts": int(time.time() * 1000) * 1000, "seq": 0, "timestamp": int(time.time() * 1000)}]}
        await ws.send(json.dumps(msg))
        logger.info('连接注册完成')
        self.mark_account_recovered("连接已建立，Token 有效，心跳正常")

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

    def collect_media_candidates(self, value, path=""):
        candidates = []
        if isinstance(value, dict):
            for key, item in value.items():
                key_lower = str(key).lower()
                next_path = f"{path}.{key}" if path else str(key)
                if isinstance(item, str):
                    item_str = item.strip()
                    if item_str.startswith(("http://", "https://")) and any(marker in key_lower for marker in ["url", "pic", "image", "img", "video", "cover"]):
                        candidates.append((next_path, item_str))
                elif isinstance(item, (dict, list)):
                    candidates.extend(self.collect_media_candidates(item, next_path))
        elif isinstance(value, list):
            for idx, item in enumerate(value):
                candidates.extend(self.collect_media_candidates(item, f"{path}[{idx}]"))
        return candidates

    def infer_media_type_from_path_url(self, path, url):
        value = f"{path} {url}".lower()
        if any(marker in value for marker in ["video", ".mp4", ".mov", ".m3u8"]):
            return "视频"
        if any(marker in value for marker in ["pic", "image", "img", "photo", "cover", ".jpg", ".jpeg", ".png", ".webp", ".gif"]):
            return "图片"
        return "媒体"

    def extract_chat_media(self, message):
        """从闲鱼同步包里尽量提取图片/视频 URL；字段形状会随平台变化，保持保守识别。"""
        try:
            if not isinstance(message, dict):
                return None
            reminder = (((message.get("1") or {}).get("10") or {}) if isinstance(message.get("1"), dict) else {})
            content = reminder.get("content") or reminder.get("messageContent") or reminder.get("reminderContent") or ""
            search_roots = [reminder, content]
            if isinstance(content, str):
                try:
                    decoded = json.loads(content)
                    search_roots.append(decoded)
                except Exception:
                    pass
            candidates = []
            for root in search_roots:
                candidates.extend(self.collect_media_candidates(root))
            for path, url in candidates:
                media_type = self.infer_media_type_from_path_url(path, url)
                if media_type in {"图片", "视频"}:
                    caption = str(reminder.get("reminderContent") or "").strip()
                    if caption.startswith("http"):
                        caption = ""
                    return {"media_type": media_type, "media_url": url, "caption": caption}
        except Exception as e:
            logger.debug(f"提取闲鱼媒体失败: {e}")
        return None

    def collect_pnm_message_ids(self, value):
        refs = []
        if isinstance(value, dict):
            for item in value.values():
                refs.extend(self.collect_pnm_message_ids(item))
        elif isinstance(value, list):
            for item in value:
                refs.extend(self.collect_pnm_message_ids(item))
        elif isinstance(value, str):
            clean = value.strip()
            if clean.endswith('.PNM'):
                refs.append(clean)
        return refs

    def remember_media_message_refs(self, message):
        try:
            refs = self.collect_pnm_message_ids(message)
            if not refs:
                return []
            chat_id = ''
            if isinstance(message, dict):
                raw_chat = message.get('3') or message.get('2') or ''
                if isinstance(raw_chat, str) and '@goofish' in raw_chat:
                    chat_id = raw_chat.split('@')[0]
                if not chat_id and isinstance(message.get('1'), dict):
                    raw_chat = message['1'].get('2') or ''
                    if isinstance(raw_chat, str) and '@goofish' in raw_chat:
                        chat_id = raw_chat.split('@')[0]
            if not chat_id:
                return refs
            if not hasattr(self, 'recent_media_message_refs'):
                self.recent_media_message_refs = {}
            bucket = self.recent_media_message_refs.setdefault(chat_id, [])
            now_ms = int(time.time() * 1000)
            for ref in refs:
                bucket.append({'message_id': ref, 'seen_at': now_ms})
            del bucket[:-20]
            logger.info(f"记录闲鱼媒体消息引用: 会话={chat_id}, refs={refs[:3]}")
            return refs
        except Exception as e:
            logger.debug(f"记录媒体消息引用失败: {e}")
            return []

    def recent_media_refs_for_chat(self, chat_id, within_seconds=300, since_ms=None):
        now_ms = int(time.time() * 1000)
        chat_key = str(chat_id or '')
        used_refs = set(getattr(self, 'used_media_message_refs', {}).get(chat_key, []))
        threshold_ms = int(since_ms or 0) - 3000 if since_ms else 0
        refs = []
        for item in getattr(self, 'recent_media_message_refs', {}).get(chat_key, []):
            try:
                seen_at = int(item.get('seen_at') or 0)
                ref = str(item.get('message_id') or '')
                if not ref or ref in used_refs:
                    continue
                if threshold_ms and seen_at < threshold_ms:
                    continue
                if now_ms - seen_at <= within_seconds * 1000:
                    refs.append(ref)
            except Exception:
                pass
        result = []
        seen = set()
        for ref in refs:
            if ref and ref not in seen:
                result.append(ref)
                seen.add(ref)
        return result

    def mark_media_ref_used(self, chat_id, ref):
        if not chat_id or not ref:
            return
        chat_key = str(chat_id or '')
        if not hasattr(self, 'used_media_message_refs'):
            self.used_media_message_refs = {}
        bucket = self.used_media_message_refs.setdefault(chat_key, [])
        ref = str(ref)
        if ref not in bucket:
            bucket.append(ref)
        del bucket[:-50]

    def normalize_customer_media_type(self, media_type):
        value = str(media_type or '').strip().lower()
        if value in {'photo', 'image', 'img', 'picture', '图片'} or '图片' in value:
            return '图片'
        if value in {'video', '视频'} or '视频' in value:
            return '视频'
        return str(media_type or '媒体').strip() or '媒体'

    def customer_media_type_matches(self, expected_type, resolved_type):
        expected = self.normalize_customer_media_type(expected_type)
        resolved = self.normalize_customer_media_type(resolved_type)
        if expected in {'图片', '视频'} and resolved in {'图片', '视频'}:
            return expected == resolved
        return True

    def media_ref_chat_id_from_message(self, message):
        if not isinstance(message, dict):
            return ''
        raw_chat = message.get('3') or message.get('2') or ''
        if isinstance(raw_chat, str) and '@goofish' in raw_chat:
            return raw_chat.split('@')[0]
        if isinstance(message.get('1'), dict):
            raw_chat = message['1'].get('2') or ''
            if isinstance(raw_chat, str) and '@goofish' in raw_chat:
                return raw_chat.split('@')[0]
        return ''

    def remember_pending_customer_media_placeholder(self, chat_id, send_user_id, item_id, send_user_name, media_type):
        if not chat_id:
            return
        if not hasattr(self, 'pending_customer_media_placeholders'):
            self.pending_customer_media_placeholders = {}
        self.pending_customer_media_placeholders[str(chat_id)] = {
            'chat_id': str(chat_id),
            'send_user_id': str(send_user_id or ''),
            'item_id': str(item_id or ''),
            'send_user_name': str(send_user_name or ''),
            'media_type': str(media_type or '媒体'),
            'seen_at': int(time.time() * 1000),
        }

    def peek_pending_customer_media_placeholder(self, chat_id, within_seconds=300):
        pending = getattr(self, 'pending_customer_media_placeholders', {}).get(str(chat_id or ''))
        if not pending:
            return None
        if int(time.time() * 1000) - int(pending.get('seen_at') or 0) > within_seconds * 1000:
            self.pending_customer_media_placeholders.pop(str(chat_id or ''), None)
            return None
        return pending

    def pop_pending_customer_media_placeholder(self, chat_id, within_seconds=300):
        pending = self.peek_pending_customer_media_placeholder(chat_id, within_seconds=within_seconds)
        if not pending:
            return None
        return self.pending_customer_media_placeholders.pop(str(chat_id or ''), None)

    def collect_decoded_custom_payloads(self, value, path=""):
        decoded = []
        if isinstance(value, dict):
            for key, item in value.items():
                next_path = f"{path}.{key}" if path else str(key)
                if str(key) == "data" and isinstance(item, str) and 16 <= len(item) <= 300000:
                    try:
                        padded = item + "=" * (-len(item) % 4)
                        raw = base64.b64decode(padded, validate=False).decode("utf-8")
                        parsed = json.loads(raw)
                        decoded.append(parsed)
                    except Exception:
                        pass
                if isinstance(item, (dict, list)):
                    decoded.extend(self.collect_decoded_custom_payloads(item, next_path))
        elif isinstance(value, list):
            for idx, item in enumerate(value):
                decoded.extend(self.collect_decoded_custom_payloads(item, f"{path}[{idx}]"))
        return decoded

    def extract_media_from_any_payload(self, payload):
        direct = self.extract_chat_media(payload) if isinstance(payload, dict) else None
        if direct:
            return direct
        try:
            search_roots = [payload]
            search_roots.extend(self.collect_decoded_custom_payloads(payload))
            for root in search_roots:
                candidates = self.collect_media_candidates(root)
                for path, url in candidates:
                    media_type = self.infer_media_type_from_path_url(path, url)
                    if media_type in {'图片', '视频'}:
                        return {'media_type': media_type, 'media_url': url, 'caption': ''}
        except Exception as e:
            logger.debug(f"从任意消息详情提取媒体失败: {e}")
        return None

    def schedule_too_long_sync_fetch(self, websocket, reason="PNM media ref"):
        try:
            now = time.time()
            if now - getattr(self, 'last_too_long_sync_at', 0) < 2:
                return
            self.last_too_long_sync_at = now
            asyncio.create_task(self.fetch_too_long_sync(websocket, reason))
        except Exception as e:
            logger.debug(f"调度 tooLong 同步拉取失败: {e!r}")

    async def fetch_too_long_sync(self, websocket, reason="PNM media ref"):
        try:
            state_response = await self.ws_rpc_call(websocket, "/r/SyncStatus/getState", [{"topic": "sync"}], timeout=10)
            state_body = self.ensure_ws_response_ok(state_response, "闲鱼 tooLong getState")
            if not state_body:
                logger.debug(f"闲鱼 tooLong getState 返回空 body: reason={reason}")
                return None
            ack_response = await self.ws_rpc_call(websocket, "/r/SyncStatus/ackDiff", [state_body], timeout=20)
            ack_body = self.ensure_ws_response_ok(ack_response, "闲鱼 tooLong ackDiff")
            logger.info(f"闲鱼 tooLong 同步拉取完成: reason={reason}, keys={list((ack_body or {}).keys())}")
            if isinstance(ack_body, dict) and self.is_sync_package({"body": ack_body}):
                await self.handle_message({"headers": {}, "body": ack_body}, websocket)
            return ack_body
        except Exception as e:
            logger.warning(f"闲鱼 tooLong 同步拉取失败: reason={reason}, error={e!r}")
            return None

    def schedule_customer_media_placeholder_resolve(self, websocket, chat_id, send_user_id, item_id, send_user_name, media_type):
        try:
            chat_key = str(chat_id or '')
            if not chat_key:
                return
            if not hasattr(self, 'pending_customer_media_resolve_tasks'):
                self.pending_customer_media_resolve_tasks = set()
            if not hasattr(self, 'pending_customer_media_reschedule_tasks'):
                self.pending_customer_media_reschedule_tasks = set()
            if chat_key in self.pending_customer_media_resolve_tasks:
                self.pending_customer_media_reschedule_tasks.add(chat_key)
                logger.debug(f"客户{media_type}原文件解析已在进行中，等待本轮结束后补跑: 会话={chat_id}")
                return
            self.pending_customer_media_resolve_tasks.add(chat_key)

            async def _runner():
                try:
                    await self.resolve_customer_media_placeholder(websocket, chat_id, send_user_id, item_id, send_user_name, media_type)
                finally:
                    try:
                        self.pending_customer_media_resolve_tasks.discard(chat_key)
                        should_rerun = chat_key in self.pending_customer_media_reschedule_tasks
                        self.pending_customer_media_reschedule_tasks.discard(chat_key)
                        if should_rerun and self.peek_pending_customer_media_placeholder(chat_key):
                            self.schedule_customer_media_placeholder_resolve(websocket, chat_id, send_user_id, item_id, send_user_name, media_type)
                    except Exception:
                        pass

            asyncio.create_task(_runner())
        except Exception as e:
            logger.debug(f"调度客户媒体原文件解析失败: 会话={chat_id}, error={e!r}")

    async def resolve_customer_media_placeholder(self, websocket, chat_id, send_user_id, item_id, send_user_name, media_type):
        pending = self.peek_pending_customer_media_placeholder(chat_id)
        pending_seen_at = int((pending or {}).get('seen_at') or 0)
        expected_type = self.normalize_customer_media_type(media_type)
        refs = self.recent_media_refs_for_chat(chat_id, since_ms=pending_seen_at)
        if not refs:
            logger.info(f"客户{expected_type}只有占位，暂无可用 PNM 引用: 会话={chat_id}, 商品={item_id}")
            return None
        for ref in reversed(refs):
            try:
                response = await self.ws_rpc_call(websocket, "/r/MessageManager/getUserMessageById", [ref], timeout=8)
                body = self.ensure_ws_response_ok(response, "闲鱼媒体详情解析")
                media = self.extract_media_from_any_payload(body)
                if not media:
                    continue
                resolved_type = self.normalize_customer_media_type(media.get('media_type') or media_type)
                if not self.customer_media_type_matches(expected_type, resolved_type):
                    logger.info(f"客户{expected_type}跳过不同类型 PNM: 会话={chat_id}, ref={ref}, resolved={resolved_type}")
                    continue
                media_url = media.get('media_url') or ''
                if not media_url:
                    continue
                thread_id = self.tg_bridge.push_customer_media(
                    chat_id,
                    send_user_id,
                    item_id,
                    send_user_name,
                    resolved_type,
                    media_url=media_url,
                    caption='原文件解析成功',
                )
                if thread_id is None:
                    logger.warning(f"客户{resolved_type}原文件解析成功但 TG 转发未拿到 topic: 会话={chat_id}, ref={ref}")
                    continue
                self.mark_media_ref_used(chat_id, ref)
                self.pop_pending_customer_media_placeholder(chat_id)
                logger.info(f"客户{resolved_type}原文件解析成功并转发 TG: 会话={chat_id}, ref={ref}")
                return media
            except Exception as e:
                logger.debug(f"客户{expected_type}原文件解析失败: 会话={chat_id}, ref={ref}, error={e!r}")
        logger.warning(f"客户{expected_type}仍只有占位，未解析到匹配原文件: 会话={chat_id}, refs={refs[-3:]}")
        return None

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

    def media_placeholder_type(self, message):
        """识别闲鱼把真实媒体消息折叠成的占位文本，例如 [图片] / [视频]。"""
        try:
            if not message or not isinstance(message, str):
                return ""
            clean_message = message.strip()
            bracket_pairs = (("[", "]"), ("【", "】"))
            inner = ""
            for left, right in bracket_pairs:
                if clean_message.startswith(left) and clean_message.endswith(right):
                    inner = clean_message[len(left):-len(right)].strip()
                    break
            if not inner:
                return ""
            if inner in {"图片", "照片", "图像"}:
                return "图片"
            if inner in {"视频", "小视频"}:
                return "视频"
            return ""
        except Exception as e:
            logger.error(f"检查媒体占位消息失败: {e}")
            return ""

    def bracket_message_inner(self, message):
        """提取 [xxx] / 【xxx】 中的正文；不是完整中括号消息时返回空。"""
        if not message or not isinstance(message, str):
            return ""
        clean_message = message.strip()
        bracket_pairs = (("[", "]"), ("【", "】"))
        for left, right in bracket_pairs:
            if clean_message.startswith(left) and clean_message.endswith(right):
                return clean_message[len(left):-len(right)].strip()
        return ""

    def bracket_system_markers(self):
        """闲鱼中括号平台/交易消息关键词；命中时不能当普通表情兜底回复。"""
        return (
            "付款", "支付", "拍下", "发货", "退款", "退货", "售后", "钱款", "尾款", "订单", "交易",
            "物流", "快递", "运单", "包裹", "地址", "关闭", "取消", "超时", "维权", "申诉",
            "平台", "凭证", "评价", "提醒", "等待卖家", "等待买家", "卖家已", "买家已",
            "确认收货", "申请", "已同意", "已拒绝", "仲裁", "赔付", "保证金",
        )

    def is_bracket_system_message(self, message):
        """检查是否为带中括号的平台/交易系统消息。"""
        try:
            inner = self.bracket_message_inner(message)
            if not inner:
                return False
            if self.media_placeholder_type(message):
                return False
            normalized = "".join(inner.replace('，', ',').split())
            if any(marker in normalized for marker in self.bracket_system_markers()):
                logger.debug(f"检测到系统消息: {message.strip()}")
                return True
            return False
        except Exception as e:
            logger.error(f"检查系统消息失败: {e}")
            return False

    def is_bracket_emoji_message(self, message):
        """结构化识别闲鱼表情/贴纸消息：完整单个中括号消息，且不是媒体占位或平台系统卡片。"""
        try:
            inner = self.bracket_message_inner(message)
            if not inner:
                return False
            if self.media_placeholder_type(message):
                return False
            if self.is_bracket_system_message(message):
                return False
            return True
        except Exception as e:
            logger.error(f"检查表情消息失败: {e}")
            return False


    def is_paid_delivery_card(self, message):
        """检查是否为已付款待发货系统卡片。"""
        if not message or not isinstance(message, str):
            return False
        normalized = "".join(message.strip().replace('，', ',').split())
        legacy_cards = {'[我已付款,等待你发货]'}
        paid_markers = (
            '我已付款',
            '买家已付款',
            '已付款,待发货',
            '付款完成待发货',
            '付款成功',
            '支付成功',
            '记得及时发货',
            '请记得及时发货',
        )
        if normalized in legacy_cards:
            return True
        return any(marker in normalized for marker in paid_markers)

    def is_pending_payment_card(self, message):
        """检查是否为已拍下待付款卡片，用作后续付款字段缺失时的上下文兜底。"""
        if not message or not isinstance(message, str):
            return False
        normalized = "".join(message.strip().replace('，', ',').split())
        markers = ["我已拍下,待付款", "买家已拍下待付款", "等待买家付款", "待付款"]
        return any(marker in normalized for marker in markers)


    def is_paid_order_update_card(self, card):
        """检查订单更新卡片是否表示买家已付款、等待卖家发货。

        闲鱼有时会把付款文案放在 detailNotice / extJson / bizTag，
        同时 reminderContent 已经变成「[你已发货]」。不能只看
        reminderContent，否则会漏掉付款完成待发货事件。
        """
        if not isinstance(card, dict):
            return False
        fields = [
            card.get("reminderContent"),
            card.get("detailNotice"),
            card.get("redReminder"),
            card.get("reminderNotice"),
            card.get("reminderTitle"),
            card.get("bizTag"),
            card.get("extJson"),
            card.get("_CONTENT_MAP_UPDATE_PRE_dxCard.item.main.exContent.button"),
        ]
        combined = "\n".join(str(value or "") for value in fields)
        if self.is_paid_delivery_card(str(card.get("reminderContent") or "")):
            return True
        normalized_combined = "".join(combined.replace("，", ",").split())
        paid_markers = [
            "我已付款",
            "买家已付款",
            "已付款,待发货",
            "付款完成待发货",
            "付款成功",
            "支付成功",
            "记得及时发货",
            "请记得及时发货",
            "TRADE_PAID_DONE_SELLER",
        ]
        return any(marker in normalized_combined for marker in paid_markers)

    def paid_order_trigger_message(self, card):
        """返回用于记录/转发的付款触发文案，避开「[你已发货]」这种状态回写。"""
        if not isinstance(card, dict):
            return "[我已付款，等待你发货]"
        candidates = [card.get("reminderContent"), card.get("detailNotice"), card.get("redReminder")]
        explicit_paid_markers = ("我已付款", "买家已付款", "已付款", "付款完成", "付款成功", "支付成功")
        for candidate in candidates:
            text = str(candidate or "").strip()
            if "你已发货" in text:
                continue
            if self.is_paid_delivery_card(text) or any(marker in text for marker in explicit_paid_markers):
                return text
        return "[我已付款，等待你发货]"

    def is_opening_greeting(self, message):
        """识别买家开场问候。模型偶尔会把“你好”判成 no_reply，这里做确定性兜底。"""
        if not message or not isinstance(message, str):
            return False
        normalized = "".join(message.strip().lower().split()).strip("。.!！?？\"'“”‘’~～")
        greetings = {
            "你好", "您好", "在吗", "在不在", "老板在吗", "老板", "店家在吗", "还在吗",
            "你好在吗", "您好在吗", "老板你好", "老板您好", "hi", "hello", "哈喽", "嗨",
        }
        return normalized in greetings

    def build_opening_greeting_reply(self):
        return "你好，在的，看中哪款直接问我就行"

    def is_low_signal_but_should_reply(self, message):
        """买家只发数字/符号/表情时，模型常判 no_reply；首轮场景仍给一句兜底回复，避免看起来不自动回复。"""
        if not message or not isinstance(message, str):
            return False
        raw = "".join(message.strip().lower().split())
        if not raw:
            return False
        if self.is_bracket_emoji_message(message):
            return True
        exact_messages = {
            "1", "2", "3", "4", "5", "6", "7", "8", "9", "0",
            "？", "?", "??", "？？", "...", "…", "嗯", "哦", "噢", "好", "行", "可以", "ok", "👌", "👍"
        }
        if raw in exact_messages:
            return True
        normalized = raw.strip("。.!！?？\"'“”‘’~～")
        if not normalized:
            return False
        if normalized in exact_messages:
            return True
        return len(normalized) <= 2 and not any(ch.isalpha() or '\u4e00' <= ch <= '\u9fff' for ch in normalized)

    def build_low_signal_reply(self):
        return "在的，看中哪款直接问我就行"

    def is_link_copy_or_install_issue(self, message):
        if not message or not isinstance(message, str):
            return False
        normalized = "".join(message.strip().lower().split())
        markers = [
            "复制是这样", "复制成这样", "为什么我复制", "链接不完整", "链接错", "链接错误", "这个也不行",
            "打不开", "进不去", "安装不了", "解析失败", "无法解析", "链接脚本", "脚本在哪", "安装链接", "领取入口", "授权领取", "授权码", "授权脚本",
        ]
        return any(marker in normalized for marker in markers)

    def is_parse_failed_install_issue(self, message):
        if not message or not isinstance(message, str):
            return False
        normalized = "".join(message.strip().lower().split())
        markers = [
            "解析失败", "无法解析", "解析错误", "解析不了", "安装解析失败", "脚本解析失败",
            "parsefailed", "parseerror", "failedtoparse",
        ]
        return any(marker in normalized for marker in markers)

    def build_parse_failed_install_reply(self):
        return "这个一般不是脚本坏了，是领取和安装环境不一致。你在模拟器 Via 里重新领取安装，先关代理，还失败发截图我查后台"

    def build_link_copy_or_install_reply(self):
        return (
            "打开授权领取页：\n"
            "https://teatime-license.dahucn.top/\n\n"
            "输入授权码后点生成授权脚本。手机推荐 Via 浏览器安装；电脑用 Chrome 或 Edge 先装 Tampermonkey。\n"
            "安装后打开 https://pingzishuo.com，右侧看到脚本按钮就成功。还是不行就发截图或售后信息。"
        )

    def build_delivery_pending_reminder(self):
        return "要完整回复\"确认发货\"四个字，我这边再发授权码和安装领取入口"

    def build_delivery_confirmation_prompt(self):
        return "这是给瓶子说和叔叔不约用的浏览器脚本\n\n筛选通过大量匹配实现，并非官方指定筛选\n\n虚拟商品一经发出（脚本功能无异常）不接受退款，请先回复\"确认发货\"，我再发授权码和安装入口\n\n见谅"


    def is_delivery_confirmation_keyword(self, message):
        """买家明确回复确认发货后才交付卡密/资源。"""
        if not message or not isinstance(message, str):
            return False
        normalized = "".join(message.strip().split()).strip('。.!！?？"\'“”‘’')
        return normalized in {"确认发货", "确认收货"}


    def should_hard_remind_delivery_confirmation(self, message):
        """待确认发货状态下，对明显确认/索要发货内容的短句硬提醒完整回复“确认发货”。"""
        if not message or not isinstance(message, str):
            return False
        normalized = "".join(message.strip().lower().split()).strip("。.!！?？\"'“”‘’")
        exact_confirmish = {"好", "好的", "嗯", "嗯嗯", "行", "可以", "ok", "确认", "已确认", "确认了", "发吧", "发货吧"}
        if normalized in exact_confirmish:
            return True
        if "记得及时发货" in normalized:
            return False
        remind_keywords = [
            "发货", "安装包", "链接", "卡密", "资源", "教程", "发我", "给我", "怎么收货", "收不了货",
            "复制", "网址", "插件地址", "下载地址", "安装链接", "我付了", "付款了", "已付款",
        ]
        return any(keyword in normalized for keyword in remind_keywords)

    def should_deliver_after_pending_followup(self, message):
        """待确认状态下，买家在已提醒后追问，视为确认被平台漏解析/已表达确认，直接交付。"""
        if not message or not isinstance(message, str):
            return False
        normalized = "".join(message.strip().lower().split()).strip("。.!！?？\"'“”‘’")
        followups = {
            "好了吗", "好了没", "发了吗", "还没发吗", "怎么还没发", "怎么还不发",
            "?", "？", "？？", "???", "在吗", "还没好吗", "弄好了吗",
        }
        if normalized in followups:
            return True
        return any(keyword in normalized for keyword in ["好了吗", "发了吗", "还没发", "还不发", "怎么没发"])

    def reserve_teatime_license_code(self, chat_id, send_user_id, item_id, send_user_name):
        if not getattr(self, "unified_state", None):
            logger.error("统一卡密库不可用，拒绝取码")
            return ""
        return self.unified_state.reserve_license(chat_id, send_user_id, item_id, send_user_name)

    def mark_teatime_license_code_used(self, license_code):
        license_code = str(license_code or "").strip()
        if license_code and getattr(self, "unified_state", None):
            self.unified_state.mark_license_used(license_code)

    def release_teatime_license_code(self, license_code):
        license_code = str(license_code or "").strip()
        if license_code and getattr(self, "unified_state", None):
            self.unified_state.release_license(license_code)

    def build_paid_delivery_text(self, license_code=None):
        license_code = str(license_code or "").strip()
        if not license_code:
            return "授权码暂时缺货，我这边马上补码后发你"
        return (
            "脚本授权码\n"
            f"{license_code}\n\n"
            "授权领取页\n"
            "https://teatime-license.dahucn.top/\n\n"
            "安装方式\n"
            "手机：用 Via 浏览器打开领取页，输入授权码，生成并安装授权脚本\n"
            "电脑：用 Chrome 或 Edge，先安装 Tampermonkey，再打开领取页安装\n\n"
            "验证方式\n"
            "安装后打开 https://pingzishuo.com\n"
            "页面右侧出现脚本按钮，就代表安装成功\n\n"
            "售后处理\n"
            "授权异常、设备数满或换设备，在售后信息里把截图或日志发我"
        )

    async def send_paid_delivery(self, websocket, chat_id, send_user_id, item_id, send_user_name):
        license_code = self.reserve_teatime_license_code(chat_id, send_user_id, item_id, send_user_name)
        paid_delivery_text = self.format_auto_reply_text(self.build_paid_delivery_text(license_code))
        try:
            self.tg_bridge.push_auto_delivery(chat_id, send_user_id, item_id, send_user_name, paid_delivery_text)
            await self.send_msg(websocket, chat_id, send_user_id, paid_delivery_text)
        except Exception:
            if getattr(self, "unified_state", None):
                self.unified_state.record_delivery(chat_id, send_user_id, item_id, send_user_name, license_code, "deliver", status="failed", error="send_msg failed")
            self.release_teatime_license_code(license_code)
            raise
        self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", paid_delivery_text)
        if license_code:
            self.mark_teatime_license_code_used(license_code)
            self.context_manager.mark_delivery_delivered(chat_id, send_user_id, item_id)
            if getattr(self, "unified_state", None):
                self.unified_state.record_delivery(chat_id, send_user_id, item_id, send_user_name, license_code, "deliver", status="sent")
        return paid_delivery_text

    async def request_delivery_confirmation(self, websocket, chat_id, send_user_id, item_id, send_user_name, trigger_message):
        status = self.context_manager.get_delivery_confirmation_status(chat_id, send_user_id, item_id)
        if status == "delivered":
            logger.info(f"会话 {chat_id} 商品 {item_id} 已发货，忽略重复付款卡片")
            return

        if self.context_manager.recent_assistant_delivery_exists(chat_id, item_id):
            logger.info(f"会话 {chat_id} 商品 {item_id} 已有交付消息，付款卡片回放不重置 pending")
            self.context_manager.mark_delivery_delivered(chat_id, send_user_id, item_id)
            return

        confirmation_text = self.format_auto_reply_text(self.build_delivery_confirmation_prompt())
        if status == "pending":
            if self.context_manager.recent_assistant_message_exists(chat_id, confirmation_text, within_seconds=7 * 86400):
                logger.info(f"会话 {chat_id} 商品 {item_id} 已在等待确认发货，近期已发送确认提示")
                return
            logger.info(f"会话 {chat_id} 商品 {item_id} 已在等待确认发货，补发确认提示")
        else:
            self.context_manager.mark_delivery_confirmation_pending(chat_id, send_user_id, item_id)
            if getattr(self, "unified_state", None):
                self.unified_state.upsert_order(
                    chat_id,
                    send_user_id,
                    item_id,
                    send_user_name,
                    payment_status="confirmed",
                    confirmation_status="waiting_buyer_confirm",
                    delivery_status="waiting_buyer_confirm",
                    last_error="",
                )
            self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", trigger_message)
            self.tg_bridge.push_customer_message(chat_id, send_user_id, item_id, send_user_name, trigger_message)

        self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", confirmation_text)
        self.tg_bridge.push_auto_delivery(chat_id, send_user_id, item_id, send_user_name, confirmation_text)
        await self.send_msg(websocket, chat_id, send_user_id, confirmation_text)

    def infer_recent_item_id_for_chat(self, chat_id):
        """付款 redReminder 缺 itemId 时，从最近聊天记录里反推同会话商品 ID。"""
        try:
            return self.context_manager.get_latest_item_id_by_chat(chat_id)
        except Exception as e:
            logger.error(f"反推最近商品ID失败: chat_id={chat_id}, error={e}")
            return ""

    def remember_order_update(self, order_update):
        if not isinstance(order_update, dict):
            return
        chat_id = str(order_update.get("chat_id") or "")
        if not chat_id:
            return
        self.recent_order_updates[chat_id] = {
            **order_update,
            "remembered_at": time.time() * 1000,
        }

    def remember_order_context(self, chat_id, send_user_id="", item_id="", send_user_name="", status=""):
        """保存同会话最近订单上下文；用于闲鱼先推字段缺失付款包时兜底补齐。"""
        chat_id = str(chat_id or "")
        if not chat_id:
            return
        current = self.recent_order_updates.get(chat_id) or {}
        merged = {
            **current,
            "chat_id": chat_id,
            "send_user_id": str(send_user_id or current.get("send_user_id") or chat_id or ""),
            "item_id": str(item_id or current.get("item_id") or ""),
            "send_user_name": str(send_user_name or current.get("send_user_name") or "买家"),
            "status": str(status or current.get("status") or ""),
            "remembered_at": time.time() * 1000,
        }
        self.recent_order_updates[chat_id] = merged

    def get_recent_order_update(self, chat_id, within_seconds=120):
        order_update = self.recent_order_updates.get(str(chat_id or ""))
        if not order_update:
            return None
        if (time.time() * 1000 - float(order_update.get("remembered_at") or 0)) > within_seconds * 1000:
            return None
        return order_update

    def payment_uncertain_key(self, chat_id, user_id="", item_id=""):
        return "|".join([str(chat_id or ""), str(user_id or ""), str(item_id or "")])

    def defer_payment_uncertain_alert(self, chat_id, user_id="", item_id="", status="", detail="", customer_name=""):
        """字段缺失的待发货包先进入短暂缓冲，等待后续完整付款卡片补齐，避免误报。"""
        chat_id = str(chat_id or "")
        user_id = str(user_id or "")
        item_id = str(item_id or "")
        if not chat_id:
            return
        if not hasattr(self, "pending_payment_uncertain_alerts"):
            self.pending_payment_uncertain_alerts = {}
        key = self.payment_uncertain_key(chat_id, user_id, item_id)
        self.pending_payment_uncertain_alerts[key] = {
            "chat_id": chat_id,
            "user_id": user_id,
            "item_id": item_id,
            "status": str(status or "等待卖家发货"),
            "detail": str(detail or "字段不完整"),
            "customer_name": str(customer_name or ""),
            "created_at": time.time(),
        }
        logger.warning(
            f"付款状态字段不完整，先缓冲等待完整付款卡片: chat_id={chat_id}, user_id={user_id}, item_id={item_id}, detail={detail}"
        )

    def clear_pending_payment_uncertain(self, chat_id, user_id="", item_id="", reason="paid signal confirmed"):
        """后续完整付款卡片到达后，清理同会话未决字段不足告警。"""
        chat_id = str(chat_id or "")
        user_id = str(user_id or "")
        item_id = str(item_id or "")
        removed = []
        for key, pending in list(getattr(self, "pending_payment_uncertain_alerts", {}).items()):
            if str(pending.get("chat_id") or "") != chat_id:
                continue
            pending_user_id = str(pending.get("user_id") or "")
            pending_item_id = str(pending.get("item_id") or "")
            if user_id and pending_user_id and pending_user_id not in {user_id, chat_id}:
                continue
            if item_id and pending_item_id and pending_item_id != item_id:
                continue
            removed.append(self.pending_payment_uncertain_alerts.pop(key))
        if removed:
            logger.info(f"已取消字段不足付款告警: chat_id={chat_id}, count={len(removed)}, reason={reason}")
        try:
            if getattr(self, "unified_state", None) and chat_id:
                with self.unified_state.connect() as conn:
                    conn.execute(
                        """
                        UPDATE orders
                        SET delivery_status='duplicate_closed', last_error=?, updated_at=?
                        WHERE chat_id=? AND delivery_status='payment_uncertain'
                          AND (?='' OR user_id='' OR user_id=? OR user_id=?)
                          AND (?='' OR item_id='' OR item_id=?)
                        """,
                        (
                            f"resolved: {reason}",
                            self.unified_state.now(),
                            chat_id,
                            user_id,
                            user_id,
                            chat_id,
                            item_id,
                            item_id,
                        ),
                    )
                    conn.commit()
        except Exception as e:
            logger.error(f"清理旧字段不足状态失败: {e}")

    async def flush_payment_uncertain_alerts(self, force=False):
        """把超过缓冲期仍未被完整付款卡片补齐的字段不足事件落库并通知人工。"""
        now = time.time()
        grace = max(0, int(getattr(self, "payment_uncertain_grace_seconds", 15)))
        for key, pending in list(getattr(self, "pending_payment_uncertain_alerts", {}).items()):
            if not force and now - float(pending.get("created_at") or now) < grace:
                continue
            pending = self.pending_payment_uncertain_alerts.pop(key, None)
            if not pending:
                continue
            chat_id = str(pending.get("chat_id") or "")
            user_id = str(pending.get("user_id") or "")
            item_id = str(pending.get("item_id") or "")
            customer_name = str(pending.get("customer_name") or "")
            status = str(pending.get("status") or "等待卖家发货")
            detail = str(pending.get("detail") or "字段不完整")
            if getattr(self, "unified_state", None):
                self.unified_state.upsert_order(
                    chat_id,
                    user_id,
                    item_id,
                    customer_name,
                    payment_status="uncertain",
                    confirmation_status="unknown",
                    delivery_status="payment_uncertain",
                    last_error=detail,
                )
            try:
                self.tg_bridge.notify_payment_extraction_failed(
                    chat_id=chat_id,
                    user_id=user_id,
                    item_id=item_id,
                    status=status,
                    detail=f"{detail}；已等待 {grace} 秒仍未收到完整付款卡片",
                )
            except Exception as alert_error:
                logger.error(f"发送付款提取失败告警失败: {alert_error}")

    def extract_paid_red_reminder(self, message):
        """提取 redReminder=等待卖家发货 的已付款待发货信号。"""
        try:
            if not isinstance(message, dict):
                return None
            meta = message.get("3")
            if not isinstance(meta, dict):
                return None
            if meta.get("redReminder") != "等待卖家发货":
                return None

            chat_source = message.get("1") or ""
            chat_id = str(chat_source).split('@')[0] if chat_source else ""
            recent_order = self.get_recent_order_update(chat_id)
            # redReminder=等待卖家发货 的包里，message['1'] 通常就是买家/会话 id。
            # 很多包没有 extUserId/buyerUserId；不能因此跳过，否则客户付款后不会发确认提示。
            send_user_id = str(meta.get("extUserId") or meta.get("buyerUserId") or (recent_order or {}).get("send_user_id") or chat_id or "")
            item_id = str(meta.get("itemId") or (recent_order or {}).get("item_id") or "")
            if not item_id:
                item_id = self.infer_recent_item_id_for_chat(chat_id)
            if not chat_id or not send_user_id or not item_id:
                logger.warning(
                    f"付款 redReminder 信息不完整: chat_id={chat_id}, send_user_id={send_user_id}, item_id={item_id}, meta_keys={list(meta.keys())}"
                )
                return None

            create_time = int(meta.get("VULCAN_CREATE_TIME") or message.get("4") or time.time() * 1000)
            url_info = f"https://www.goofish.com/item?id={item_id}&itemId={item_id}&peerUserId={send_user_id}&sid={chat_id}"
            return {
                "create_time": create_time,
                "send_user_name": meta.get("customerName") or meta.get("buyerNick") or meta.get("senderNick") or (recent_order or {}).get("send_user_name") or "交易消息",
                "send_user_id": send_user_id,
                "item_id": item_id,
                "send_message": "[我已付款,等待你发货]",
                "url_info": url_info,
                "chat_id": chat_id,
            }
        except Exception as e:
            logger.error(f"提取付款 redReminder 失败: {e}")
            return None

    def extract_ambiguous_order_update(self, message):
        """提取缺少明确付款状态的订单更新，用于人工确认告警。"""
        try:
            if not isinstance(message, dict):
                return None
            meta = message.get("3")
            if not isinstance(meta, dict):
                return None
            order_id = str(meta.get("orderId") or "")
            item_id = str(meta.get("itemId") or "")
            send_user_id = str(meta.get("extUserId") or meta.get("buyerUserId") or "")
            chat_source = message.get("1") or ""
            chat_id = str(chat_source).split('@')[0] if chat_source else ""
            red_reminder = str(meta.get("redReminder") or "")
            if not order_id or not item_id or not send_user_id or not chat_id:
                return None
            combined_status = "".join(
                str(value or "")
                for value in (
                    red_reminder,
                    meta.get("reminderContent"),
                    meta.get("reminderNotice"),
                    meta.get("reminderTitle"),
                    meta.get("detailNotice"),
                )
            ).replace("，", ",")
            normalized_status = "".join(combined_status.split())
            if red_reminder in {"等待卖家发货", "交易关闭"}:
                return None
            if any(marker in normalized_status for marker in ("等待买家付款", "待付款", "我已拍下")):
                self.remember_order_context(
                    chat_id,
                    send_user_id,
                    item_id,
                    meta.get("customerName") or meta.get("buyerNick") or meta.get("senderNick") or send_user_id or "买家",
                    status=red_reminder or "等待买家付款",
                )
                logger.info(
                    f"检测到待付款订单上下文，仅记录不告警: 会话={chat_id}, 用户={send_user_id}, 商品={item_id}, 订单={order_id}, 状态={red_reminder or '待付款'}"
                )
                return None
            if self.is_paid_order_update_card(meta):
                return None
            if not any(marker in normalized_status for marker in ("已付款", "买家已付款", "付款成功", "支付成功", "付款完成", "待发货", "等待卖家发货", "等待你发货")):
                self.remember_order_context(
                    chat_id,
                    send_user_id,
                    item_id,
                    meta.get("customerName") or meta.get("buyerNick") or meta.get("senderNick") or send_user_id or "买家",
                    status=red_reminder or "订单上下文",
                )
                logger.info(
                    f"订单更新无明确付款/发货状态，仅记录上下文不告警: 会话={chat_id}, 用户={send_user_id}, 商品={item_id}, 订单={order_id}"
                )
                return None
            create_time = int(meta.get("VULCAN_CREATE_TIME") or message.get("4") or time.time() * 1000)
            return {
                "create_time": create_time,
                "send_user_name": meta.get("customerName") or meta.get("buyerNick") or meta.get("senderNick") or send_user_id or "买家",
                "send_user_id": send_user_id,
                "item_id": item_id,
                "chat_id": chat_id,
                "order_id": order_id,
                "status": red_reminder or "订单更新缺少付款状态",
            }
        except Exception as e:
            logger.error(f"提取模糊订单更新失败: {e}")
            return None

    def extract_paid_order_update_card(self, message):
        """提取订单卡片更新里的已付款待发货信号。"""
        try:
            if not isinstance(message, dict):
                return None
            card = message.get("4")
            if not isinstance(card, dict):
                return None
            if not self.is_paid_order_update_card(card):
                return None
            send_message = self.paid_order_trigger_message(card)

            url_info = card.get("reminderUrl", "") or ""
            chat_source = message.get("2") or ""
            chat_id = str(chat_source).split('@')[0] if chat_source else ""
            if not chat_id and "sid=" in url_info:
                chat_id = url_info.split("sid=")[1].split("&")[0]

            send_user_id = str(card.get("senderUserId") or "")
            if not send_user_id and "peerUserId=" in url_info:
                send_user_id = url_info.split("peerUserId=")[1].split("&")[0]

            return {
                "create_time": int(message.get("5") or time.time() * 1000),
                "send_user_name": card.get("customerName") or card.get("senderNick") or card.get("reminderTitle") or send_user_id or "买家",
                "send_user_id": send_user_id,
                "item_id": url_info.split("itemId=")[1].split("&")[0] if "itemId=" in url_info else "",
                "send_message": send_message,
                "url_info": url_info,
                "chat_id": chat_id,
            }
        except Exception as e:
            logger.error(f"提取订单卡片更新失败: {e}")
            return None

    def check_toggle_keywords(self, message):
        """检查消息是否包含切换关键词"""
        message_stripped = message.strip()
        return message_stripped in self.toggle_keywords

    def is_manual_mode(self, chat_id):
        """检查特定会话是否处于人工接管模式"""
        current_time = time.time()
        if chat_id in self.manual_mode_conversations:
            if current_time - self.manual_mode_timestamps.get(chat_id, 0) <= self.manual_mode_timeout:
                return True
            self.exit_manual_mode(chat_id)
            return False

        if hasattr(self.context_manager, "get_manual_mode"):
            manual_state = self.context_manager.get_manual_mode(chat_id, current_time)
            if manual_state:
                self.manual_mode_conversations.add(chat_id)
                self.manual_mode_timestamps[chat_id] = float(manual_state["entered_at"])
                return True
        return False

    def enter_manual_mode(self, chat_id):
        """进入人工接管模式"""
        current_time = time.time()
        self.manual_mode_conversations.add(chat_id)
        self.manual_mode_timestamps[chat_id] = current_time
        if hasattr(self.context_manager, "mark_manual_mode"):
            self.context_manager.mark_manual_mode(chat_id, current_time, current_time + self.manual_mode_timeout)

    def exit_manual_mode(self, chat_id):
        """退出人工接管模式"""
        self.manual_mode_conversations.discard(chat_id)
        if chat_id in self.manual_mode_timestamps:
            del self.manual_mode_timestamps[chat_id]
        if hasattr(self.context_manager, "clear_manual_mode"):
            self.context_manager.clear_manual_mode(chat_id)

    def toggle_manual_mode(self, chat_id):
        """切换人工接管模式"""
        if self.is_manual_mode(chat_id):
            self.exit_manual_mode(chat_id)
            return "auto"
        else:
            self.enter_manual_mode(chat_id)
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
            sync_items = message_data["body"]["syncPushPackage"].get("data") or []
            if len(sync_items) > 1:
                logger.info(f"同步包包含多条数据，逐条处理: count={len(sync_items)}")
                for sync_item in sync_items:
                    await self.handle_message(
                        {"body": {"syncPushPackage": {"data": [sync_item]}}},
                        websocket,
                    )
                return

            sync_data = sync_items[0]

            # 检查是否有必要的字段
            if "data" not in sync_data:
                logger.debug("同步包中无data字段")
                return

            # 解密数据
            try:
                data = sync_data["data"]
                try:
                    data = base64.b64decode(data).decode("utf-8")
                    message = json.loads(data)
                    logger.debug(f"同步包明文消息: {message}")
                except Exception as e:
                    # logger.info(f'加密数据: {data}')
                    decrypted_data = decrypt(data)
                    message = json.loads(decrypted_data)
            except Exception as e:
                logger.error(f"消息解密失败: {e}")
                return

            # 判断是否为订单消息,需要自行编写付款后的逻辑
            paid_order_update = None
            try:
                if message['3']['redReminder'] == '等待买家付款':
                    user_id = message['1'].split('@')[0]
                    user_url = f'https://www.goofish.com/personal?userId={user_id}'
                    try:
                        meta = message.get('3') if isinstance(message, dict) else {}
                        self.remember_order_context(
                            user_id,
                            str((meta or {}).get('extUserId') or (meta or {}).get('buyerUserId') or user_id or ''),
                            str((meta or {}).get('itemId') or self.infer_recent_item_id_for_chat(user_id) or ''),
                            str((meta or {}).get('customerName') or (meta or {}).get('buyerNick') or ''),
                            status='等待买家付款',
                        )
                    except Exception as context_error:
                        logger.debug(f"记录待付款上下文失败: {context_error}")
                    logger.info(f'等待买家 {user_url} 付款')
                    return
                elif message['3']['redReminder'] == '交易关闭':
                    user_id = message['1'].split('@')[0]
                    user_url = f'https://www.goofish.com/personal?userId={user_id}'
                    logger.info(f'买家 {user_url} 交易关闭')
                    return
                elif message['3']['redReminder'] == '等待卖家发货':
                    paid_order_update = self.extract_paid_red_reminder(message)
                    user_id = message['1'].split('@')[0]
                    user_url = f'https://www.goofish.com/personal?userId={user_id}'
                    if paid_order_update:
                        self.clear_pending_payment_uncertain(
                            paid_order_update["chat_id"],
                            paid_order_update["send_user_id"],
                            paid_order_update.get("item_id") or "",
                            reason="paid redReminder resolved",
                        )
                        logger.info(f'交易成功 {user_url} 等待卖家发货，检测为已付款待发货，发送确认提示')
                    else:
                        logger.info(f'交易成功 {user_url} 等待卖家发货，但暂时无法提取完整付款信息，进入短暂缓冲等待后续完整付款卡片')
                        meta = message.get('3') if isinstance(message, dict) else {}
                        recent_order = self.get_recent_order_update(user_id)
                        uncertain_item_id = str((meta or {}).get('itemId') or (recent_order or {}).get('item_id') or self.infer_recent_item_id_for_chat(user_id) or '')
                        uncertain_user_id = str((meta or {}).get('extUserId') or (meta or {}).get('buyerUserId') or (recent_order or {}).get('send_user_id') or user_id or '')
                        uncertain_customer_name = str(
                            (meta or {}).get('customerName')
                            or (meta or {}).get('buyerNick')
                            or (recent_order or {}).get('send_user_name')
                            or ''
                        )
                        self.defer_payment_uncertain_alert(
                            chat_id=user_id,
                            user_id=uncertain_user_id,
                            item_id=uncertain_item_id,
                            status=str((meta or {}).get('redReminder') or '等待卖家发货'),
                            detail=f"字段不完整：meta_keys={list((meta or {}).keys())}",
                            customer_name=uncertain_customer_name,
                        )
                        return

            except:
                pass

            # 判断消息类型
            if self.is_typing_status(message):
                logger.debug("用户正在输入")
                return
            elif not paid_order_update and not self.is_chat_message(message):
                paid_order_update = self.extract_paid_order_update_card(message)
                if paid_order_update:
                    self.clear_pending_payment_uncertain(
                        paid_order_update["chat_id"],
                        paid_order_update["send_user_id"],
                        paid_order_update.get("item_id") or "",
                        reason="paid order card arrived",
                    )
                if not paid_order_update:
                    ambiguous_order = self.extract_ambiguous_order_update(message)
                    if ambiguous_order:
                        if (time.time() * 1000 - ambiguous_order["create_time"]) > self.message_expire_time:
                            logger.debug("模糊订单更新已过期，跳过告警")
                            return
                        if self.context_manager.recent_assistant_delivery_exists(
                            ambiguous_order["chat_id"],
                            ambiguous_order["item_id"],
                            within_seconds=7 * 86400,
                        ):
                            logger.info(
                                f"模糊订单更新发生在已发货/已有交付记录之后，跳过人工确认告警: "
                                f"会话={ambiguous_order['chat_id']}, 商品={ambiguous_order['item_id']}, 订单={ambiguous_order['order_id']}"
                            )
                            return
                        self.remember_order_update(ambiguous_order)
                        if getattr(self, "unified_state", None):
                            self.unified_state.upsert_order(
                                ambiguous_order["chat_id"],
                                ambiguous_order["send_user_id"],
                                ambiguous_order["item_id"],
                                ambiguous_order["send_user_name"],
                                payment_status="uncertain",
                                confirmation_status="unknown",
                                delivery_status="payment_uncertain",
                                last_error=f"订单状态不明确：{ambiguous_order['status']}",
                            )
                        logger.warning(
                            f"订单状态缺少明确付款信号，已通知人工确认: "
                            f"会话={ambiguous_order['chat_id']}, 用户={ambiguous_order['send_user_id']}, "
                            f"商品={ambiguous_order['item_id']}, 订单={ambiguous_order['order_id']}, 状态={ambiguous_order['status']}"
                        )
                        self.tg_bridge.push_ambiguous_order_alert(
                            ambiguous_order["chat_id"],
                            ambiguous_order["send_user_id"],
                            ambiguous_order["item_id"],
                            ambiguous_order["send_user_name"],
                            ambiguous_order["order_id"],
                            ambiguous_order["status"],
                        )
                        return
                    media_refs = self.remember_media_message_refs(message)
                    if media_refs:
                        self.schedule_too_long_sync_fetch(websocket, reason="PNM media ref")
                        media_chat_id = self.media_ref_chat_id_from_message(message)
                        pending_media = self.peek_pending_customer_media_placeholder(media_chat_id)
                        if pending_media:
                            self.schedule_customer_media_placeholder_resolve(
                                websocket,
                                pending_media['chat_id'],
                                pending_media['send_user_id'],
                                pending_media['item_id'],
                                pending_media['send_user_name'],
                                pending_media['media_type'],
                            )
                        return
                    logger.debug("其他非聊天消息")
                    logger.debug(f"原始消息: {message}")
                    return

            # 处理聊天消息或订单卡片更新
            url_info = ""
            chat_id = ""
            if paid_order_update:
                create_time = paid_order_update["create_time"]
                send_user_name = paid_order_update["send_user_name"]
                send_user_id = paid_order_update["send_user_id"]
                send_message = paid_order_update["send_message"]
                url_info = paid_order_update["url_info"]
                chat_id = paid_order_update["chat_id"]
            else:
                create_time = int(message["1"]["5"])
                send_user_name = message["1"]["10"]["reminderTitle"]
                send_user_id = message["1"]["10"]["senderUserId"]
                send_message = message["1"]["10"]["reminderContent"]

            # 时效性验证（过滤5分钟前消息）
            if (time.time() * 1000 - create_time) > self.message_expire_time:
                logger.debug("过期消息丢弃")
                return

            # 获取商品ID和会话ID
            if not paid_order_update:
                url_info = message["1"]["10"]["reminderUrl"]
                chat_id = message["1"]["2"].split('@')[0]
            item_id = url_info.split("itemId=")[1].split("&")[0] if "itemId=" in url_info else None

            if not item_id:
                logger.warning("无法获取商品ID")
                return

            # 检查是否为卖家（自己）发送的控制命令
            if send_user_id == self.myid:
                logger.debug("检测到卖家消息，检查是否为控制命令")

                # 检查切换命令
                if self.check_toggle_keywords(send_message):
                    mode = self.toggle_manual_mode(chat_id)
                    if mode == "manual":
                        logger.info(f"🔴 已接管会话 {chat_id} (商品: {item_id})")
                    else:
                        logger.info(f"🟢 已恢复会话 {chat_id} 的自动回复 (商品: {item_id})")
                    return

                # 自己发出的自动确认、自动发货、AI 回复会从闲鱼 WebSocket 回显回来。
                # 这些回显已经在发送前写入 assistant 历史，不应被误判为卖家人工接管。
                if self.context_manager.recent_assistant_message_exists(chat_id, send_message, within_seconds=300):
                    logger.debug(f"检测到自动消息回显，跳过人工接管: 会话={chat_id}, 商品={item_id}, 消息={send_message}")
                    return

                # 平台自动回显的发货凭证不是人工接管；只标记已发货，不暂停售后自动回复。
                if self.context_manager.is_delivery_message(send_message):
                    self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", send_message)
                    self.context_manager.mark_delivery_delivered_by_chat_item(chat_id, item_id)
                    if getattr(self, "unified_state", None):
                        self.unified_state.upsert_order(
                            chat_id,
                            "",
                            item_id,
                            "",
                            delivery_status="delivered",
                            platform_echo_seen=1,
                        )
                    logger.info(f"检测到平台发货凭证回显，会话 {chat_id} 商品 {item_id} 标记为已发货，不进入人工接管")
                    return

                # 记录真正的卖家人工回复，并让普通 AI 自动回复暂停一段时间。
                # 人工暂停只暂停普通 AI，不暂停付款确认/确认发货等交易流程。
                self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", send_message)
                self.enter_manual_mode(chat_id)
                logger.info(f"卖家人工回复 (会话: {chat_id}, 商品: {item_id})，AI普通自动回复暂停 {self.manual_mode_timeout} 秒: {send_message}")
                return

            logger.info(f"用户: {send_user_name} (ID: {send_user_id}), 商品: {item_id}, 会话: {chat_id}, 消息: {send_message}")
            incoming_media = None if paid_order_update else self.extract_chat_media(message)
            media_placeholder = "" if paid_order_update else self.media_placeholder_type(send_message)
            if incoming_media or media_placeholder:
                media_type = incoming_media["media_type"] if incoming_media else media_placeholder
                media_url = incoming_media.get("media_url", "") if incoming_media else ""
                caption = incoming_media.get("caption", "") if incoming_media else ""
                logger.info(f"检测到客户{media_type}，转发到 Telegram: 会话={chat_id}, 商品={item_id}")
                if media_placeholder and not media_url:
                    caption = "闲鱼当前只推送了媒体占位，系统会尝试解析原文件；如果没有后续原文件消息，需要人工打开闲鱼查看。"
                    self.remember_pending_customer_media_placeholder(chat_id, send_user_id, item_id, send_user_name, media_type)
                self.tg_bridge.push_customer_media(
                    chat_id,
                    send_user_id,
                    item_id,
                    send_user_name,
                    media_type,
                    media_url=media_url,
                    caption=caption,
                )
                if media_placeholder and not media_url:
                    self.schedule_too_long_sync_fetch(websocket, reason=f"{media_type} placeholder")
                    self.schedule_customer_media_placeholder_resolve(websocket, chat_id, send_user_id, item_id, send_user_name, media_type)
                media_context_text = f"[客户发来{media_type}]"
                self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", media_context_text)
                if media_placeholder or not str(send_message or "").strip() or str(send_message).strip().startswith("http"):
                    return

            # 检查是否为已付款/待付款交易卡片，交易流程必须优先于通用系统卡片跳过逻辑。
            if self.is_paid_delivery_card(send_message):
                self.clear_pending_payment_uncertain(chat_id, send_user_id, item_id, reason="paid bracket card arrived")
                if self.is_manual_mode(chat_id):
                    logger.info(f"检测到已付款发货卡片：'{send_message}'，当前处于人工暂停，继续发送发货确认提示")
                else:
                    logger.info(f"检测到已付款发货卡片：'{send_message}'，发送发货确认提示")
                await self.request_delivery_confirmation(websocket, chat_id, send_user_id, item_id, send_user_name, send_message)
                return
            if self.is_pending_payment_card(send_message):
                self.remember_order_context(chat_id, send_user_id, item_id, send_user_name, status=send_message)
                logger.info(f"检测到待付款系统消息：'{send_message}'，仅记录上下文，跳过自动回复")
                return
            if self.is_bracket_system_message(send_message):
                logger.info(f"检测到系统消息：'{send_message}'，跳过自动回复")
                return
            if self.is_system_message(message) and not self.is_chat_message(message):
                logger.debug("系统消息，跳过处理")
                return

            self.tg_bridge.push_customer_message(chat_id, send_user_id, item_id, send_user_name, send_message)

            if self.is_bracket_emoji_message(send_message):
                fallback_reply = self.format_auto_reply_text(self.build_low_signal_reply())
                logger.info(f"中括号低信息买家消息触发兜底自动回复: {fallback_reply}")
                self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", fallback_reply)
                self.tg_bridge.push_ai_reply(chat_id, send_user_id, item_id, send_user_name, fallback_reply)
                await self.send_msg(websocket, chat_id, send_user_id, fallback_reply)
                return

            delivery_status = self.context_manager.get_delivery_confirmation_status(chat_id, send_user_id, item_id)
            pending_confirmation_alias = None
            if delivery_status is None and self.is_delivery_confirmation_keyword(send_message):
                pending_confirmation_alias = self.context_manager.find_single_pending_delivery_confirmation(chat_id, item_id)
                if pending_confirmation_alias:
                    logger.info(
                        f"会话 {chat_id} 商品 {item_id} 通过唯一 pending 记录兜底匹配确认发货，"
                        f"原待确认用户={pending_confirmation_alias.get('user_id')}，当前用户={send_user_id}"
                    )
                    self.context_manager.mark_delivery_confirmation_pending(chat_id, send_user_id, item_id)
                    delivery_status = "pending"
            if delivery_status == "pending" and self.context_manager.recent_assistant_delivery_exists(chat_id, item_id):
                logger.info(f"会话 {chat_id} 商品 {item_id} 已有交付消息，修正发货确认状态为 delivered")
                self.context_manager.mark_delivery_delivered(chat_id, send_user_id, item_id)
                delivery_status = "delivered"
            if delivery_status is None and self.is_delivery_confirmation_keyword(send_message):
                logger.info(
                    f"买家 {send_user_name} 回复确认发货，但会话 {chat_id} 商品 {item_id} 没有真实付款 pending 状态，"
                    "为防骗单不自动发货"
                )
            if delivery_status == "pending":
                if self.is_delivery_confirmation_keyword(send_message):
                    self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                    logger.info(f"买家 {send_user_name} 已确认发货，发送交付内容")
                    await self.send_paid_delivery(websocket, chat_id, send_user_id, item_id, send_user_name)
                    if pending_confirmation_alias and pending_confirmation_alias.get("user_id") != send_user_id:
                        self.context_manager.mark_delivery_delivered(chat_id, pending_confirmation_alias.get("user_id"), item_id)
                    return
                if (
                    self.should_deliver_after_pending_followup(send_message)
                    and self.recent_auto_reply_exists(chat_id, self.build_delivery_pending_reminder(), within_seconds=600)
                ):
                    self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                    logger.info(f"会话 {chat_id} 买家在确认提醒后追问：{send_message}，按已确认处理并发送交付内容")
                    await self.send_paid_delivery(websocket, chat_id, send_user_id, item_id, send_user_name)
                    return
                if self.should_hard_remind_delivery_confirmation(send_message):
                    self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                    reminder_text = self.format_auto_reply_text(self.build_delivery_pending_reminder())
                    logger.info(f"会话 {chat_id} 等待确认发货，买家回复不完整/索要交付，硬提醒完整确认")
                    self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", reminder_text)
                    self.tg_bridge.push_ai_reply(chat_id, send_user_id, item_id, send_user_name, reminder_text)
                    await self.send_msg(websocket, chat_id, send_user_id, reminder_text)
                    return
                logger.info(f"会话 {chat_id} 等待确认发货，未命中精确确认发货，继续走 AI 回复")
            if delivery_status == "delivered" and self.is_delivery_confirmation_keyword(send_message):
                logger.info(f"会话 {chat_id} 商品 {item_id} 已发货，忽略重复确认发货消息")
                self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                return

            # 如果当前会话处于人工接管模式，不进行自动回复
            if self.is_manual_mode(chat_id):
                logger.info(f"🔴 会话 {chat_id} 处于人工接管模式，跳过自动回复")
                # 添加用户消息到上下文
                self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                return

            if self.is_opening_greeting(send_message):
                greeting_reply = self.format_auto_reply_text(self.build_opening_greeting_reply())
                if self.context_manager.recent_assistant_message_exists(chat_id, greeting_reply, within_seconds=24 * 3600):
                    logger.info(f"会话 {chat_id} 已回复过开场问候，跳过重复问候自动回复")
                    self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                    return
                logger.info(f"检测到买家开场问候，发送确定性问候回复: {greeting_reply}")
                self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", greeting_reply)
                self.tg_bridge.push_ai_reply(chat_id, send_user_id, item_id, send_user_name, greeting_reply)
                await self.send_msg(websocket, chat_id, send_user_id, greeting_reply)
                return

            if self.is_parse_failed_install_issue(send_message):
                parse_reply = self.format_auto_reply_text(self.build_parse_failed_install_reply())
                logger.info(f"检测到解析失败安装问题，发送精炼售后说明: {parse_reply}")
                self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", parse_reply)
                self.tg_bridge.push_ai_reply(chat_id, send_user_id, item_id, send_user_name, parse_reply)
                await self.send_msg(websocket, chat_id, send_user_id, parse_reply)
                return

            if self.is_link_copy_or_install_issue(send_message):
                link_reply = self.format_auto_reply_text(self.build_link_copy_or_install_reply())
                logger.info(f"检测到链接复制/安装问题，发送确定性链接说明: {link_reply}")
                self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", link_reply)
                self.tg_bridge.push_ai_reply(chat_id, send_user_id, item_id, send_user_name, link_reply)
                await self.send_msg(websocket, chat_id, send_user_id, link_reply)
                return
            # 从数据库中获取商品信息，如果不存在则从API获取并保存
            item_info = self.context_manager.get_item_info(item_id)
            if not item_info:
                logger.info(f"从API获取商品信息: {item_id}")
                api_result = self.xianyu.get_item_info(item_id)
                if 'data' in api_result and 'itemDO' in api_result['data']:
                    item_info = api_result['data']['itemDO']
                    # 保存商品信息到数据库
                    self.context_manager.save_item_info(item_id, item_info)
                else:
                    logger.warning(f"获取商品信息失败: {api_result}")
                    return
            else:
                logger.info(f"从数据库获取商品信息: {item_id}")

            item_description=f"当前商品的信息如下：{self.build_item_description(item_info)}"

            # 获取完整的对话上下文
            context = self.context_manager.get_context_by_chat(chat_id)
            if delivery_status == "pending":
                context.append({
                    "role": "system",
                    "content": "交易状态: pending。平台已显示买家付款，已发送虚拟商品确认提示。只有买家最新消息完整等于“确认发货”四个字时才会由系统自动交付；如果买家只说确认、已确认、确认了、我付了、怎么还没发或索要链接，要提醒他完整回复“确认发货”。不要输出 -。"
                })
            elif delivery_status == "delivered":
                context.append({"role": "system", "content": "交易状态: delivered。该会话已经发过交付内容，不要再次要求确认发货，也不要重复发送链接。"})
            # 生成回复
            bot_reply = bot.generate_reply(
                send_message,
                item_description,
                context=context
            )

            # 检查是否需要回复
            if bot_reply == "-":
                if self.is_low_signal_but_should_reply(send_message):
                    fallback_reply = self.format_auto_reply_text(self.build_low_signal_reply())
                    logger.info(f"低信息买家消息被模型判为无需回复，改用兜底自动回复: {fallback_reply}")
                    self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)
                    self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", fallback_reply)
                    self.tg_bridge.push_ai_reply(chat_id, send_user_id, item_id, send_user_name, fallback_reply)
                    await self.send_msg(websocket, chat_id, send_user_id, fallback_reply)
                    return
                logger.info(f"[无需回复] 用户 {send_user_name} 的消息被识别为无需回复类型")
                return

            # 添加用户消息到上下文
            bot_reply = self.format_auto_reply_text(bot_reply)
            self.context_manager.add_message_by_chat(chat_id, send_user_id, item_id, "user", send_message)

            # 检查是否为价格意图，如果是则增加议价次数
            if bot.last_intent == "price":
                self.context_manager.increment_bargain_count_by_chat(chat_id)
                bargain_count = self.context_manager.get_bargain_count_by_chat(chat_id)
                logger.info(f"用户 {send_user_name} 对商品 {item_id} 的议价次数: {bargain_count}")

            # 添加机器人回复到上下文
            self.context_manager.add_message_by_chat(chat_id, self.myid, item_id, "assistant", bot_reply)

            logger.info(f"机器人回复: {bot_reply}")
            self.tg_bridge.push_ai_reply(chat_id, send_user_id, item_id, send_user_name, bot_reply)

            # 模拟人工输入延迟
            if getattr(self, "simulate_human_typing", False):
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
            try:
                customer_name = locals().get('send_user_name', '未知客户')
                self.notify_project_throttled(
                    "handle_message_failed",
                    lambda: self.tg_bridge.notify_ai_failure(self.tg_bridge.account_name, customer_name, str(e)[:160]),
                )
            except Exception:
                pass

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
            self.last_heartbeat_mid = heartbeat_mid
            self.last_heartbeat_time = time.time()
            if getattr(self, "tg_bridge", None) and self.tg_bridge.enabled:
                self.tg_bridge.set_state("last_heartbeat_at", self.tg_bridge.now())
            logger.debug("心跳包已发送")
            return heartbeat_mid
        except Exception as e:
            logger.error(f"发送心跳包失败: {e}")
            raise

    def heartbeat_response_timed_out(self, current_time):
        if self.last_heartbeat_time > self.last_heartbeat_response:
            return (current_time - self.last_heartbeat_time) > self.heartbeat_timeout
        return (current_time - self.last_heartbeat_response) > (self.heartbeat_interval + self.heartbeat_timeout)

    async def heartbeat_loop(self, ws):
        """心跳维护循环"""
        while True:
            try:
                current_time = time.time()

                # 检查是否需要发送心跳
                if current_time - self.last_heartbeat_time >= self.heartbeat_interval:
                    await self.send_heartbeat(ws)
                await self.flush_payment_uncertain_alerts()
                self.maybe_update_status_panel("在线", "心跳正常", "无")

                # 检查上次心跳发送/响应时间，如果新心跳发出后仍超时则主动关闭连接触发重连
                if self.heartbeat_response_timed_out(current_time):
                    logger.warning("心跳响应超时，主动关闭连接触发重连")
                    try:
                        await ws.close()
                    except Exception:
                        pass
                    break

                await asyncio.sleep(1)
            except Exception as e:
                logger.error(f"心跳循环出错: {e}")
                break

    async def handle_heartbeat_response(self, message_data):
        """只处理当前心跳包响应，避免把普通 RPC 响应误判为心跳。"""
        try:
            mid = str(((message_data or {}).get("headers") or {}).get("mid") or "")
            if (
                mid
                and mid == getattr(self, "last_heartbeat_mid", "")
                and "code" in message_data
                and message_data["code"] == 200
            ):
                self.last_heartbeat_response = time.time()
                logger.debug("收到心跳响应")
                return True
        except Exception as e:
            logger.error(f"处理心跳响应出错: {e}")
        return False

    def resolve_pending_ws_rpc(self, message_data):
        try:
            mid = str(((message_data or {}).get("headers") or {}).get("mid") or "")
            if not mid:
                return False
            pending = getattr(self, "pending_ws_rpcs", {})
            fut = pending.pop(mid, None)
            if not fut:
                return False
            if not fut.done():
                fut.set_result(message_data)
            return True
        except Exception as e:
            logger.error(f"处理 WebSocket RPC 响应失败: {e}")
            return False

    async def ws_rpc_call(self, websocket, lwp, body=None, headers=None, timeout=None):
        mid = generate_mid()
        payload = {
            "lwp": lwp,
            "headers": {"mid": mid},
            "body": body or [],
        }
        if headers:
            payload["headers"].update(headers)
        if not hasattr(self, "pending_ws_rpcs"):
            self.pending_ws_rpcs = {}
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        self.pending_ws_rpcs[mid] = fut
        try:
            await websocket.send(json.dumps(payload))
            return await asyncio.wait_for(fut, timeout or getattr(self, "ws_rpc_timeout", 20))
        finally:
            self.pending_ws_rpcs.pop(mid, None)

    def websocket_response_body(self, response):
        if not isinstance(response, dict):
            return {}
        body = response.get("body") or {}
        if isinstance(body, list) and body:
            body = body[0]
        return body if isinstance(body, dict) else {}

    def ensure_ws_response_ok(self, response, action):
        if not isinstance(response, dict) or response.get("code") != 200:
            raise RuntimeError(f"{action}失败: {str(response)[:240]}")
        return self.websocket_response_body(response)

    def media_file_ext(self, local_path):
        ext = Path(str(local_path or "")).suffix.lower().lstrip(".")
        return "jpg" if ext == "jpeg" else ext

    def xianyu_type_id(self, ext):
        return {
            "jpg": 0,
            "jpeg": 0,
            "gif": 1,
            "png": 2,
            "bmp": 3,
            "mp4": 6,
            "webp": 29,
        }.get(str(ext or "").lower(), 8)

    def xianyu_photo_file_type(self, ext):
        return {
            "webp": 1,
            "png": 2,
            "jpg": 3,
            "jpeg": 3,
            "gif": 4,
        }.get(str(ext or "").lower(), 2)

    def parse_media_meta_json(self, row):
        try:
            raw = row["media_meta_json"] or ""
        except Exception:
            raw = ""
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, dict) else {}
        except Exception:
            return {}

    def media_caption_from_outbox_text(self, text, media_public_url=""):
        lines = []
        for line in str(text or "").splitlines():
            clean = line.strip()
            if not clean:
                continue
            if clean in {"【图片】", "【视频】", "[图片]", "[视频]"}:
                continue
            if media_public_url and clean == str(media_public_url).strip():
                continue
            if clean.startswith(("http://", "https://", "（媒体已保存到本机")):
                continue
            lines.append(clean)
        return "\n".join(lines).strip()

    def image_size_from_file(self, local_path):
        try:
            data = Path(local_path).read_bytes()[:65536]
            if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
                return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")
            if data.startswith(b"\xff\xd8"):
                idx = 2
                while idx + 9 < len(data):
                    if data[idx] != 0xFF:
                        idx += 1
                        continue
                    marker = data[idx + 1]
                    if marker in {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}:
                        return int.from_bytes(data[idx + 5:idx + 7], "big"), int.from_bytes(data[idx + 7:idx + 9], "big")
                    block_len = int.from_bytes(data[idx + 2:idx + 4], "big")
                    idx += 2 + max(block_len, 1)
        except Exception:
            pass
        return 0, 0

    async def upload_xianyu_media_file(self, websocket, chat_id, local_path, media_type, meta=None):
        path = Path(str(local_path or ""))
        if not path.exists() or not path.is_file():
            raise RuntimeError(f"媒体文件不存在，无法发送{media_type}: {local_path}")
        data = path.read_bytes()
        if not data:
            raise RuntimeError(f"媒体文件为空，无法发送{media_type}: {local_path}")
        ext = self.media_file_ext(path)
        meta = meta or {}
        width = int(meta.get("width") or 0)
        height = int(meta.get("height") or 0)
        if media_type == "图片" and (not width or not height):
            width, height = self.image_size_from_file(path)
        mime = str(meta.get("mime_type") or "").strip()
        if not mime:
            if ext in {"jpg", "jpeg"}:
                mime = "image/jpeg"
            elif ext in {"png", "gif", "webp"}:
                mime = f"image/{ext}"
            elif ext == "mp4":
                mime = "video/mp4"
            else:
                mime = "application/octet-stream"
        conversation_id = f"{chat_id}@goofish"
        pre_payload = {
            "conversationId": conversation_id,
            "type": ext,
            "fileLen": len(data),
            "isInternal": False,
            "mediaIdVer": 2,
            "authType": 6,
            "expireTime": 120,
            "onlyAuth": True,
            "bizType": "impaas",
            "bizEntity": {},
        }
        if width and height:
            pre_payload["width"] = width
            pre_payload["height"] = height
        pre_body = self.ensure_ws_response_ok(
            await self.ws_rpc_call(websocket, "/r/FileUpload/pre", [pre_payload]),
            "闲鱼媒体预上传",
        )
        upload_info = pre_body.get("uploadInfo")
        media_id = pre_body.get("mediaId")
        if not upload_info or not media_id:
            raise RuntimeError(f"闲鱼媒体预上传缺少 uploadInfo/mediaId: {str(pre_body)[:240]}")
        frag_len = int(pre_body.get("fragLen") or 102400)
        total_parts = max(1, math.ceil(len(data) / frag_len))
        next_part = 0
        for part_number in range(max(0, total_parts - 1)):
            chunk = data[part_number * frag_len:(part_number + 1) * frag_len]
            frag_payload = {
                "uploadInfo": upload_info,
                "mediaId": media_id,
                "partNumber": part_number,
                "body": base64.b64encode(chunk).decode("ascii"),
            }
            frag_body = self.ensure_ws_response_ok(
                await self.ws_rpc_call(websocket, "/r/FileUpload/frag", [frag_payload]),
                "闲鱼媒体分片上传",
            )
            next_part = int(((frag_body.get("fragMetaModel") or {}).get("partNumber")) or part_number) + 1
        final_part_number = max(next_part, total_parts - 1)
        final_chunk = data[final_part_number * frag_len:final_part_number * frag_len + frag_len]
        ci_payload = {
            "conversationId": conversation_id,
            "uploadId": upload_info,
            "mediaId": media_id,
            "partNumber": final_part_number,
            "body": base64.b64encode(final_chunk).decode("ascii"),
            "totalPartNumber": total_parts,
            "bizType": "impaas",
            "bizEntity": {},
        }
        ci_body = self.ensure_ws_response_ok(
            await self.ws_rpc_call(websocket, "/r/FileUpload/ci", [ci_payload]),
            "闲鱼媒体完成上传",
        )
        auth_media_id = ci_body.get("authMediaId")
        if not auth_media_id:
            raise RuntimeError(f"闲鱼媒体完成上传未返回 authMediaId: {str(ci_body)[:240]}")
        return {
            "authMediaId": auth_media_id,
            "fileInfo": {
                "name": str(meta.get("file_name") or path.name),
                "size": len(data),
                "type": ext,
                "typeOrigin": mime,
                "width": width,
                "height": height,
            },
        }

    async def send_xianyu_media_content(self, websocket, chat_id, user_id, content):
        msg = {
            "uuid": generate_uuid(),
            "cid": f"{chat_id}@goofish",
            "conversationType": 1,
            "content": content,
            "redPointPolicy": 0,
            "extension": {"extJson": "{}"},
            "ctx": {"appVersion": "1.0", "platform": "web"},
            "mtags": {},
            "msgReadStatusSetting": 1,
        }
        receiver_scope = {"actualReceivers": [f"{user_id}@goofish", f"{self.myid}@goofish"]}
        self.ensure_ws_response_ok(
            await self.ws_rpc_call(websocket, "/r/MessageSend/sendByReceiverScope", [msg, receiver_scope]),
            "闲鱼媒体消息发送",
        )

    async def send_xianyu_photo_msg(self, websocket, chat_id, user_id, local_path, meta=None):
        upload = await self.upload_xianyu_media_file(websocket, chat_id, local_path, "图片", meta or {})
        file_info = upload["fileInfo"]
        ext = file_info.get("type") or self.media_file_ext(local_path)
        content = {
            "photo": {
                "mediaId": upload["authMediaId"],
                "picSize": file_info.get("size") or 0,
                "type": int(self.xianyu_type_id(ext)),
                "fileType": int(self.xianyu_photo_file_type(ext)),
                "orientation": 0,
                "extension": {
                    "width": str(file_info.get("width") or 0),
                    "height": str(file_info.get("height") or 0),
                    "type": ext,
                    "typeOrigin": file_info.get("typeOrigin") or "",
                },
                "filename": file_info.get("name") or Path(local_path).name,
            },
            "contentType": 2,
        }
        await self.send_xianyu_media_content(websocket, chat_id, user_id, content)

    async def send_xianyu_video_msg(self, websocket, chat_id, user_id, local_path, meta=None):
        upload = await self.upload_xianyu_media_file(websocket, chat_id, local_path, "视频", meta or {})
        file_info = upload["fileInfo"]
        ext = file_info.get("type") or self.media_file_ext(local_path)
        content = {
            "video": {
                "videoMediaId": upload["authMediaId"],
                "fileName": file_info.get("name") or Path(local_path).name,
                "fileType": int(self.xianyu_type_id(ext)),
                "fileSize": file_info.get("size") or 0,
                "duration": int((meta or {}).get("duration") or 0),
                "width": int((meta or {}).get("width") or file_info.get("width") or 0),
                "height": int((meta or {}).get("height") or file_info.get("height") or 0),
                "picMediaId": str((meta or {}).get("picMediaId") or ""),
            },
            "contentType": 4,
        }
        await self.send_xianyu_media_content(websocket, chat_id, user_id, content)

    async def send_media_outbox_row(self, websocket, row):
        media_type = str(row["media_type"] or "")
        local_path = str(row["media_local_path"] or "")
        meta = self.parse_media_meta_json(row)
        media_public_url = ""
        try:
            media_public_url = row["media_public_url"] or ""
        except Exception:
            media_public_url = ""
        caption = self.media_caption_from_outbox_text(row["text"], media_public_url)
        if media_type == "图片":
            await self.send_xianyu_photo_msg(websocket, row["chat_id"], row["user_id"], local_path, meta)
        elif media_type == "视频":
            await self.send_xianyu_video_msg(websocket, row["chat_id"], row["user_id"], local_path, meta)
        else:
            raise RuntimeError(f"暂不支持的媒体类型: {media_type}")
        if caption:
            await self.send_msg(websocket, row["chat_id"], row["user_id"], caption)
            return f"【{media_type}】\n{caption}"
        return f"【{media_type}】"

    async def send_queued_outbox_row(self, websocket, row):
        media_type = ""
        try:
            media_type = row["media_type"] or ""
        except Exception:
            media_type = ""
        text = row["text"]
        if media_type:
            return await self.send_media_outbox_row(websocket, row)
        await self.send_msg(websocket, row["chat_id"], row["user_id"], text)
        return text

    def build_panel_direct_send_text(self, row):
        text = str(row["text"] or "").strip()
        media_type = ""
        media_url = ""
        try:
            media_type = str(row["media_type"] or "").strip()
            media_url = str(row["media_url"] or "").strip()
        except Exception:
            pass
        if media_url:
            label = media_type or "媒体"
            parts = []
            if text:
                parts.append(text)
            parts.append(f"{label}链接：{media_url}")
            return "\n".join(parts).strip()
        return text

    async def send_panel_direct_row(self, websocket, row):
        text = self.build_panel_direct_send_text(row)
        if not text:
            raise RuntimeError("直发内容为空")
        await self.send_msg(websocket, row["chat_id"], row["user_id"], text)
        return text

    async def panel_direct_send_loop(self, websocket):
        """处理管理面板创建的直发闲鱼任务。"""
        while True:
            try:
                if not getattr(self, "unified_state", None):
                    await asyncio.sleep(2)
                    continue
                rows = self.unified_state.claim_panel_direct_send_tasks(limit=10)
                for row in rows:
                    try:
                        sent_text = await self.send_panel_direct_row(websocket, row)
                        self.context_manager.add_message_by_chat(row["chat_id"], self.myid, row["item_id"], "assistant", sent_text)
                        self.enter_manual_mode(row["chat_id"])
                        self.unified_state.mark_panel_direct_send_task(row["id"], "sent")
                        try:
                            self.unified_state.audit_panel_action(
                                "direct_send_sent",
                                str(row["chat_id"]),
                                f"task={row['id']} item={row['item_id']} user={row['user_id']}",
                                True,
                                "",
                            )
                        except Exception:
                            pass
                        logger.info(f"面板直发已发送给客户: task={row['id']}, 会话={row['chat_id']}, 用户={row['user_id']}")
                    except Exception as send_exc:
                        logger.error(f"面板直发失败: task={row['id']}, error={send_exc}")
                        self.unified_state.mark_panel_direct_send_task(row["id"], "failed", str(send_exc))
                        try:
                            self.unified_state.audit_panel_action("direct_send_failed", str(row["chat_id"]), f"task={row['id']}", False, str(send_exc))
                        except Exception:
                            pass
                await asyncio.sleep(self.panel_direct_send_poll_interval)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"面板直发循环出错: {e}")
                await asyncio.sleep(2)

    async def telegram_update_loop(self, websocket):
        """快速接收 Telegram 消息并入队。使用长轮询，消息到达后立即返回。"""
        if not self.tg_bridge.enabled:
            return
        while True:
            try:
                count = await asyncio.to_thread(self.tg_bridge.poll_updates_once, timeout=self.tg_update_long_poll_timeout)
                if count:
                    logger.info(f"Telegram更新已入队: count={count}")
                if self.tg_update_long_poll_timeout <= 0:
                    await asyncio.sleep(0.2)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"Telegram 更新轮询出错: {e}")
                await asyncio.sleep(self.tg_update_error_sleep)

    async def telegram_outbox_loop(self, websocket):
        """高频处理 Telegram 人工回复 outbox，不被 Telegram API 拉取阻塞。"""
        if not self.tg_bridge.enabled:
            return
        while True:
            try:
                rows = self.tg_bridge.claim_pending_outbox(limit=20)
                if rows:
                    logger.info(f"Telegram人工回复队列开始发送: count={len(rows)}")
                for row in rows:
                    try:
                        sent_text = await self.send_queued_outbox_row(websocket, row)
                        self.context_manager.add_message_by_chat(row["chat_id"], self.myid, row["item_id"], "assistant", sent_text)
                        self.enter_manual_mode(row["chat_id"])
                        self.tg_bridge.mark_outbox_sent(row["id"], sent_text)
                        if getattr(self, "unified_state", None):
                            self.unified_state.mark_delivery_outbox_status(row["id"], "sent")
                        logger.info(f"Telegram人工回复已发送给客户: outbox={row['id']}, 会话={row['chat_id']}, 用户={row['user_id']}")
                    except Exception as send_exc:
                        logger.error(f"Telegram人工回复转发失败: outbox={row['id']}, error={send_exc}")
                        self.tg_bridge.mark_outbox_failed(row["id"], str(send_exc))
                        if getattr(self, "unified_state", None):
                            self.unified_state.mark_delivery_outbox_status(row["id"], "failed", str(send_exc))
                await asyncio.sleep(self.tg_outbox_poll_interval)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"Telegram outbox loop 出错: {e}")
                await asyncio.sleep(2)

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

                    # 启动 Telegram 更新接收和人工回复出队任务
                    if self.tg_bridge.enabled:
                        self.tg_bridge_task = asyncio.create_task(self.telegram_update_loop(websocket))
                        self.tg_outbox_task = asyncio.create_task(self.telegram_outbox_loop(websocket))

                    # 启动管理面板直发任务
                    self.panel_direct_send_task = asyncio.create_task(self.panel_direct_send_loop(websocket))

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

                            # 处理主动 RPC 响应，例如媒体上传/媒体发送，不再进入通用消息分支。
                            if self.resolve_pending_ws_rpc(message_data):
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
                            self.notify_project_throttled(
                                "ai_message_processing_failed",
                                lambda e=e: self.tg_bridge.notify_ai_failure(self.tg_bridge.account_name, "未知客户", str(e)[:160]),
                            )

            except websockets.exceptions.ConnectionClosed:
                logger.warning("WebSocket连接已关闭")
                self.notify_project_throttled(
                    "websocket_closed",
                    lambda: self.tg_bridge.notify_account_alert(self.tg_bridge.account_name, "账号掉线", "服务正在自动重连"),
                )

            except Exception as e:
                logger.error(f"连接发生错误: {e}")
                self.notify_connection_exception(e)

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

                if self.panel_direct_send_task:
                    self.panel_direct_send_task.cancel()
                    try:
                        await self.panel_direct_send_task
                    except asyncio.CancelledError:
                        pass

                if self.tg_bridge_task:
                    self.tg_bridge_task.cancel()
                    try:
                        await self.tg_bridge_task
                    except asyncio.CancelledError:
                        pass

                if self.tg_outbox_task:
                    self.tg_outbox_task.cancel()
                    try:
                        await self.tg_outbox_task
                    except asyncio.CancelledError:
                        pass

                # 如果是主动重启，立即重连；否则按风控退避或普通间隔重连
                if self.connection_restart_flag:
                    logger.info("主动重启连接，立即重连...")
                else:
                    delay = 5
                    if self.risk_pause_until and time.time() < self.risk_pause_until:
                        delay = max(delay, int(self.risk_pause_until - time.time()))
                        logger.info(f"风控退避中，等待 {delay} 秒后重连...")
                    else:
                        logger.info("等待5秒后重连...")
                    await asyncio.sleep(delay)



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
    bot = XianyuReplyBot()
    xianyuLive = XianyuLive(cookies_str)
    # 常驻进程
    asyncio.run(xianyuLive.main())
