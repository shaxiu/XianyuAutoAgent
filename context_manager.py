import sqlite3
import os
import json
from datetime import datetime
from loguru import logger


class ChatContextManager:
    """
    聊天上下文管理器
    
    负责存储和检索用户与商品之间的对话历史，使用SQLite数据库进行持久化存储。
    支持按会话ID检索对话历史，以及议价次数统计。
    """
    
    def __init__(self, max_history=100, db_path="data/xianyu_agent.db"):
        """
        初始化聊天上下文管理器
        
        Args:
            max_history: 每个对话保留的最大消息数
            db_path: SQLite数据库文件路径
        """
        self.max_history = max_history
        self.db_path = db_path
        self._init_db()
        
    def _init_db(self):
        """初始化数据库表结构"""
        # 确保数据库目录存在
        db_dir = os.path.dirname(self.db_path)
        if db_dir and not os.path.exists(db_dir):
            os.makedirs(db_dir)
            
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        # 创建消息表
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT NOT NULL,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
            chat_id TEXT
        )
        ''')
        
        # 检查是否需要添加chat_id字段（兼容旧数据库）
        cursor.execute("PRAGMA table_info(messages)")
        columns = [column[1] for column in cursor.fetchall()]
        if 'chat_id' not in columns:
            cursor.execute('ALTER TABLE messages ADD COLUMN chat_id TEXT')
            logger.info("已为messages表添加chat_id字段")
        
        # 创建索引以加速查询
        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_user_item ON messages (user_id, item_id)
        ''')
        
        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_chat_id ON messages (chat_id)
        ''')
        
        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_timestamp ON messages (timestamp)
        ''')
        
        # 创建基于会话ID的议价次数表
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS chat_bargain_counts (
            chat_id TEXT PRIMARY KEY,
            count INTEGER DEFAULT 0,
            last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        ''')
        
        # 创建商品信息表
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS items (
            item_id TEXT PRIMARY KEY,
            data TEXT NOT NULL,
            price REAL,
            description TEXT,
            last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        ''')

        # 付款后先要求买家确认虚拟商品规则，明确回复“确认发货”后再交付
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS delivery_confirmations (
            chat_id TEXT NOT NULL,
            user_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'pending',
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            delivered_at DATETIME,
            PRIMARY KEY (chat_id, user_id, item_id)
        )
        ''')

        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_delivery_confirmations_status
        ON delivery_confirmations (status, updated_at)
        ''')

        cursor.execute('''
        CREATE TABLE IF NOT EXISTS manual_mode_sessions (
            chat_id TEXT PRIMARY KEY,
            entered_at REAL NOT NULL,
            expires_at REAL NOT NULL,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
        ''')

        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_manual_mode_sessions_expires
        ON manual_mode_sessions (expires_at)
        ''')
        
        conn.commit()
        conn.close()
        logger.info(f"聊天历史数据库初始化完成: {self.db_path}")
        

            
    def save_item_info(self, item_id, item_data):
        """
        保存商品信息到数据库
        
        Args:
            item_id: 商品ID
            item_data: 商品信息字典
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        try:
            # 从商品数据中提取有用信息
            price = float(item_data.get('soldPrice', 0))
            description = item_data.get('desc', '')
            
            # 将整个商品数据转换为JSON字符串
            data_json = json.dumps(item_data, ensure_ascii=False)
            
            cursor.execute(
                """
                INSERT INTO items (item_id, data, price, description, last_updated) 
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(item_id) 
                DO UPDATE SET data = ?, price = ?, description = ?, last_updated = ?
                """,
                (
                    item_id, data_json, price, description, datetime.now().isoformat(),
                    data_json, price, description, datetime.now().isoformat()
                )
            )
            
            conn.commit()
            logger.debug(f"商品信息已保存: {item_id}")
        except Exception as e:
            logger.error(f"保存商品信息时出错: {e}")
            conn.rollback()
        finally:
            conn.close()
    
    def recent_assistant_message_exists(self, chat_id, content, within_seconds=300):
        """检查指定会话内近期是否已有相同助手消息，用于识别自己发出的消息回显。"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                SELECT 1 FROM messages
                WHERE chat_id = ? AND role = 'assistant' AND content = ?
                  AND datetime(timestamp) >= datetime('now', ?)
                ORDER BY timestamp DESC
                LIMIT 1
                """,
                (chat_id, content, f'-{int(within_seconds)} seconds')
            )
            return cursor.fetchone() is not None
        except Exception as e:
            logger.error(f"检查近期助手消息时出错: {e}")
            return False
        finally:
            conn.close()

    def get_item_info(self, item_id):
        """
        从数据库获取商品信息
        
        Args:
            item_id: 商品ID
            
        Returns:
            dict: 商品信息字典，如果不存在返回None
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        try:
            cursor.execute(
                "SELECT data FROM items WHERE item_id = ?",
                (item_id,)
            )
            
            result = cursor.fetchone()
            if result:
                return json.loads(result[0])
            return None
        except Exception as e:
            logger.error(f"获取商品信息时出错: {e}")
            return None
        finally:
            conn.close()

    def add_message_by_chat(self, chat_id, user_id, item_id, role, content):
        """
        基于会话ID添加新消息到对话历史
        
        Args:
            chat_id: 会话ID
            user_id: 用户ID (用户消息存真实user_id，助手消息存卖家ID)
            item_id: 商品ID
            role: 消息角色 (user/assistant)
            content: 消息内容
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        try:
            # 插入新消息，使用chat_id作为额外标识
            cursor.execute(
                "INSERT INTO messages (user_id, item_id, role, content, timestamp, chat_id) VALUES (?, ?, ?, ?, ?, ?)",
                (user_id, item_id, role, content, datetime.now().isoformat(), chat_id)
            )
            
            # 检查是否需要清理旧消息（基于chat_id）
            cursor.execute(
                """
                SELECT id FROM messages 
                WHERE chat_id = ? 
                ORDER BY timestamp DESC 
                LIMIT ?, 1
                """, 
                (chat_id, self.max_history)
            )
            
            oldest_to_keep = cursor.fetchone()
            if oldest_to_keep:
                cursor.execute(
                    "DELETE FROM messages WHERE chat_id = ? AND id < ?",
                    (chat_id, oldest_to_keep[0])
                )
            
            conn.commit()
        except Exception as e:
            logger.error(f"添加消息到数据库时出错: {e}")
            conn.rollback()
        finally:
            conn.close()

    def get_latest_item_id_by_chat(self, chat_id):
        """获取某个会话最近出现过的商品ID，用于订单事件字段缺失时兜底。"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                SELECT item_id FROM messages
                WHERE chat_id = ? AND item_id IS NOT NULL AND item_id != ''
                ORDER BY timestamp DESC, id DESC
                LIMIT 1
                """,
                (chat_id,)
            )
            row = cursor.fetchone()
            return row[0] if row else ""
        except Exception as e:
            logger.error(f"获取最近商品ID时出错: {e}")
            return ""
        finally:
            conn.close()

    def get_context_by_chat(self, chat_id):
        """
        基于会话ID获取对话历史
        
        Args:
            chat_id: 会话ID
            
        Returns:
            list: 包含对话历史的列表
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        try:
            cursor.execute(
                """
                SELECT role, content FROM messages 
                WHERE chat_id = ? 
                ORDER BY timestamp ASC
                LIMIT ?
                """, 
                (chat_id, self.max_history)
            )
            
            messages = [{"role": role, "content": content} for role, content in cursor.fetchall()]
            
            # 获取议价次数并添加到上下文中
            bargain_count = self.get_bargain_count_by_chat(chat_id)
            if bargain_count > 0:
                messages.append({
                    "role": "system", 
                    "content": f"议价次数: {bargain_count}"
                })
            
        except Exception as e:
            logger.error(f"获取对话历史时出错: {e}")
            messages = []
        finally:
            conn.close()
        
        return messages

    def mark_manual_mode(self, chat_id, entered_at, expires_at):
        """持久化人工接管状态，避免服务重启后立刻恢复 AI 自动回复。"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        now = datetime.now().isoformat()
        try:
            cursor.execute(
                """
                INSERT INTO manual_mode_sessions (chat_id, entered_at, expires_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id)
                DO UPDATE SET entered_at = ?, expires_at = ?, updated_at = ?
                """,
                (str(chat_id or ""), float(entered_at), float(expires_at), now, float(entered_at), float(expires_at), now)
            )
            conn.commit()
        except Exception as e:
            logger.error(f"保存人工接管状态时出错: {e}")
            conn.rollback()
        finally:
            conn.close()

    def get_manual_mode(self, chat_id, now_ts):
        """获取仍未过期的人工接管状态；过期记录自动清理。"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT entered_at, expires_at FROM manual_mode_sessions WHERE chat_id = ?",
                (str(chat_id or ""),)
            )
            row = cursor.fetchone()
            if not row:
                return None
            entered_at, expires_at = float(row[0]), float(row[1])
            if expires_at <= float(now_ts):
                cursor.execute("DELETE FROM manual_mode_sessions WHERE chat_id = ?", (str(chat_id or ""),))
                conn.commit()
                return None
            return {"entered_at": entered_at, "expires_at": expires_at}
        except Exception as e:
            logger.error(f"获取人工接管状态时出错: {e}")
            return None
        finally:
            conn.close()

    def clear_manual_mode(self, chat_id):
        """清除指定会话的持久化人工接管状态。"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        try:
            cursor.execute("DELETE FROM manual_mode_sessions WHERE chat_id = ?", (str(chat_id or ""),))
            conn.commit()
        except Exception as e:
            logger.error(f"清除人工接管状态时出错: {e}")
            conn.rollback()
        finally:
            conn.close()

    def _delivery_markers(self):
        return [
            "pan.quark.cn",
            "我用夸克网盘给你分享",
            "[我已发货",
            "我已发货，请查看发货凭证",
            "脚本授权码",
            "TEATIME-",
            "teatime-license.dahucn.top",
            "授权码暂时缺货",
        ]

    def is_delivery_message(self, content):
        """判断一条助手/卖家消息是否属于真实交付内容或发货凭证。"""
        text = str(content or "")
        return any(marker in text for marker in self._delivery_markers())

    def recent_assistant_delivery_exists(self, chat_id, item_id, within_seconds=86400):
        """检查指定会话近期是否已经发过交付内容或发货凭证。"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        delivery_markers = self._delivery_markers()
        try:
            marker_sql = " OR ".join(["content LIKE ?" for _ in delivery_markers])
            cursor.execute(
                f"""
                SELECT 1 FROM messages
                WHERE chat_id = ? AND item_id = ? AND role = 'assistant'
                  AND datetime(timestamp) >= datetime('now', ?)
                  AND ({marker_sql})
                ORDER BY timestamp DESC
                LIMIT 1
                """,
                (str(chat_id or ""), str(item_id or ""), f'-{int(within_seconds)} seconds', *[f'%{m}%' for m in delivery_markers])
            )
            return cursor.fetchone() is not None
        except Exception as e:
            logger.error(f"检查近期交付消息时出错: {e}")
            return False
        finally:
            conn.close()

    def get_delivery_confirmation_status(self, chat_id, user_id, item_id):
        """获取付款后发货确认状态：pending / delivered / None"""
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                SELECT status FROM delivery_confirmations
                WHERE chat_id = ? AND user_id = ? AND item_id = ?
                """,
                (str(chat_id or ""), str(user_id or ""), str(item_id or ""))
            )
            result = cursor.fetchone()
            return result[0] if result else None
        except Exception as e:
            logger.error(f"获取发货确认状态时出错: {e}")
            return None
        finally:
            conn.close()

    def find_single_pending_delivery_confirmation(self, chat_id, item_id):
        """按会话+商品查唯一待确认记录，用于闲鱼系统卡片缺少真实 user_id 的兜底。"""
        chat_id = str(chat_id or "")
        item_id = str(item_id or "")
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()
        try:
            cursor.execute(
                """
                SELECT chat_id, user_id, item_id, status
                FROM delivery_confirmations
                WHERE chat_id = ? AND item_id = ? AND status = 'pending'
                ORDER BY updated_at DESC
                LIMIT 2
                """,
                (chat_id, item_id),
            )
            rows = cursor.fetchall()
            if len(rows) == 1:
                return dict(rows[0])
            return None
        except Exception as e:
            logger.error(f"查找唯一待确认发货状态时出错: {e}")
            return None
        finally:
            conn.close()

    def mark_delivery_confirmation_pending(self, chat_id, user_id, item_id):
        """标记会话已进入付款后待确认发货状态。"""
        chat_id = str(chat_id or "")
        user_id = str(user_id or "")
        item_id = str(item_id or "")
        current_status = self.get_delivery_confirmation_status(chat_id, user_id, item_id)
        if current_status == "delivered":
            return "delivered"

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        now = datetime.now().isoformat()
        try:
            cursor.execute(
                """
                INSERT INTO delivery_confirmations (chat_id, user_id, item_id, status, created_at, updated_at, delivered_at)
                VALUES (?, ?, ?, 'pending', ?, ?, NULL)
                ON CONFLICT(chat_id, user_id, item_id)
                DO UPDATE SET status = 'pending', updated_at = ?, delivered_at = NULL
                """,
                (chat_id, user_id, item_id, now, now, now)
            )
            conn.commit()
            return "pending"
        except Exception as e:
            logger.error(f"标记待确认发货状态时出错: {e}")
            conn.rollback()
            return current_status
        finally:
            conn.close()

    def mark_delivery_delivered(self, chat_id, user_id, item_id):
        """标记会话已完成自动发货。"""
        chat_id = str(chat_id or "")
        user_id = str(user_id or "")
        item_id = str(item_id or "")
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        now = datetime.now().isoformat()
        try:
            cursor.execute(
                """
                INSERT INTO delivery_confirmations (chat_id, user_id, item_id, status, created_at, updated_at, delivered_at)
                VALUES (?, ?, ?, 'delivered', ?, ?, ?)
                ON CONFLICT(chat_id, user_id, item_id)
                DO UPDATE SET status = 'delivered', updated_at = ?, delivered_at = ?
                """,
                (chat_id, user_id, item_id, now, now, now, now, now)
            )
            conn.commit()
            return "delivered"
        except Exception as e:
            logger.error(f"标记已发货状态时出错: {e}")
            conn.rollback()
            return self.get_delivery_confirmation_status(chat_id, user_id, item_id)
        finally:
            conn.close()

    def mark_delivery_delivered_by_chat_item(self, chat_id, item_id):
        """当卖家人工发出交付内容/发货凭证时，按会话+商品把待确认记录修正为已发货。"""
        chat_id = str(chat_id or "")
        item_id = str(item_id or "")
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        now = datetime.now().isoformat()
        try:
            cursor.execute(
                """
                UPDATE delivery_confirmations
                SET status = 'delivered', updated_at = ?, delivered_at = COALESCE(delivered_at, ?)
                WHERE chat_id = ? AND item_id = ? AND status != 'delivered'
                """,
                (now, now, chat_id, item_id)
            )
            changed = cursor.rowcount
            conn.commit()
            return changed
        except Exception as e:
            logger.error(f"按会话商品标记已发货状态时出错: {e}")
            conn.rollback()
            return 0
        finally:
            conn.close()

    def increment_bargain_count_by_chat(self, chat_id):
        """
        基于会话ID增加议价次数
        
        Args:
            chat_id: 会话ID
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        try:
            # 使用UPSERT语法直接基于chat_id增加议价次数
            cursor.execute(
                """
                INSERT INTO chat_bargain_counts (chat_id, count, last_updated)
                VALUES (?, 1, ?)
                ON CONFLICT(chat_id) 
                DO UPDATE SET count = count + 1, last_updated = ?
                """,
                (chat_id, datetime.now().isoformat(), datetime.now().isoformat())
            )
            
            conn.commit()
            logger.debug(f"会话 {chat_id} 议价次数已增加")
        except Exception as e:
            logger.error(f"增加议价次数时出错: {e}")
            conn.rollback()
        finally:
            conn.close()

    def get_bargain_count_by_chat(self, chat_id):
        """
        基于会话ID获取议价次数
        
        Args:
            chat_id: 会话ID
            
        Returns:
            int: 议价次数
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()
        
        try:
            cursor.execute(
                "SELECT count FROM chat_bargain_counts WHERE chat_id = ?",
                (chat_id,)
            )
            
            result = cursor.fetchone()
            return result[0] if result else 0
        except Exception as e:
            logger.error(f"获取议价次数时出错: {e}")
            return 0
        finally:
            conn.close() 