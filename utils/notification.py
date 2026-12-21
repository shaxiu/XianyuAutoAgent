import json
import os
import time
from datetime import datetime
from pathlib import Path

import requests
from loguru import logger

DEFAULT_BARK_SERVER = 'https://api.day.app'


class CookieIssueNotifier:
    def __init__(self, session, state_path=None, cooldown_seconds=None):
        self.session = session
        self.wecom_webhook = os.getenv('WECOM_BOT_WEBHOOK', '').strip()
        self.bark_key = os.getenv('BARK_KEY', '').strip()
        self.bark_server = (os.getenv('BARK_SERVER') or '').strip() or DEFAULT_BARK_SERVER
        self.bark_group = os.getenv('BARK_GROUP', '').strip()
        self.generic_webhook = os.getenv('GENERIC_WEBHOOK_URL', '').strip()
        self.timeout = 10

        if cooldown_seconds is None:
            try:
                cooldown_seconds = int(os.getenv('NOTIFY_COOLDOWN_SECONDS', '3600'))
            except ValueError:
                cooldown_seconds = 3600
        self.cooldown_seconds = max(0, cooldown_seconds)
        self.state_path = Path(
            state_path or os.getenv('NOTIFY_STATE_FILE', 'data/notification_state.json')
        )

    def notify(self, title, reason, action, detail=''):
        channels = [
            name for name, enabled in (
                ('企业微信', self.wecom_webhook),
                ('Bark', self.bark_key),
                ('通用 Webhook', self.generic_webhook),
            ) if enabled
        ]
        if not channels or not self._should_notify():
            return

        account = self.session.cookies.get('unb', '') or '未知'
        occurred_at = datetime.now().astimezone().strftime('%Y-%m-%d %H:%M:%S %Z')
        lines = [
            f'账号：{account}',
            f'原因：{reason}',
            f'时间：{occurred_at}',
            f'处理建议：{action}',
        ]
        if detail:
            lines.append(f'错误详情：{detail[:500]}')
        body = '\n'.join(lines)
        message = f'{title}\n{body}'

        sent_any = False
        for channel in channels:
            try:
                if channel == '企业微信':
                    self._send_wecom(message)
                elif channel == 'Bark':
                    self._send_bark(title, body)
                else:
                    self._send_generic(title, message)
                sent_any = True
                logger.info(f'{channel}通知发送成功')
            except Exception as exc:
                logger.error(f'{channel}通知发送失败：{type(exc).__name__}')

        if sent_any and self.cooldown_seconds > 0:
            self._mark_notified()

    def reset(self):
        try:
            if not self.state_path.exists():
                return
            self.state_path.write_text('{}', encoding='utf-8')
        except OSError as exc:
            logger.warning(f'清理通知状态失败：{type(exc).__name__}')

    def _should_notify(self):
        if self.cooldown_seconds == 0:
            return True
        try:
            state = json.loads(self.state_path.read_text(encoding='utf-8'))
            if not isinstance(state, dict):
                return True
            last_sent = float(state.get('last_sent', 0))
            return time.time() - last_sent >= self.cooldown_seconds
        except FileNotFoundError:
            return True
        except (OSError, ValueError, TypeError, json.JSONDecodeError):
            return True

    def _mark_notified(self):
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            temp_path = self.state_path.with_name(f'{self.state_path.name}.tmp')
            temp_path.write_text(
                json.dumps({'last_sent': time.time()}), encoding='utf-8'
            )
            temp_path.replace(self.state_path)
        except OSError as exc:
            logger.warning(f'保存通知状态失败：{type(exc).__name__}')

    def _send_wecom(self, message):
        response = requests.post(
            self.wecom_webhook,
            json={'msgtype': 'text', 'text': {'content': message}},
            timeout=self.timeout,
        )
        response.raise_for_status()
        result = response.json()
        if result.get('errcode') != 0:
            raise RuntimeError(f'企业微信返回错误码 {result.get("errcode")}')

    def _send_bark(self, title, message):
        push_url = f'{self.bark_server.rstrip("/")}/push'
        payload = {
            'device_key': self.bark_key,
            'title': title,
            'body': message,
        }
        if self.bark_group:
            payload['group'] = self.bark_group

        response = requests.post(push_url, json=payload, timeout=self.timeout)
        response.raise_for_status()
        result = response.json()
        if result.get('code') != 200:
            raise RuntimeError(f'Bark 返回错误码 {result.get("code")}')

    def _send_generic(self, title, message):
        response = requests.post(
            self.generic_webhook,
            json={'title': title, 'content': message},
            timeout=self.timeout,
        )
        response.raise_for_status()
