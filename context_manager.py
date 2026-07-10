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
    
    def __init__(self, max_history=100, db_path="data/chat_history.db"):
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

        # 创建商品级人工回复学习表：用于轻量RAG检索
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS item_reply_examples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            item_id TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            user_question TEXT NOT NULL,
            seller_answer TEXT NOT NULL,
            usage_count INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            last_used_at DATETIME
        )
        ''')

        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_item_reply_examples_item_id
        ON item_reply_examples (item_id)
        ''')

        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_item_reply_examples_item_created
        ON item_reply_examples (item_id, created_at)
        ''')

        # 已购订单表：用于区分售前咨询和售后咨询
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS paid_orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            buyer_id TEXT NOT NULL,
            chat_id TEXT NOT NULL,
            item_id TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(buyer_id, item_id)
        )
        ''')

        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_paid_orders_buyer_item
        ON paid_orders (buyer_id, item_id)
        ''')

        cursor.execute('''
        CREATE INDEX IF NOT EXISTS idx_paid_orders_chat_id
        ON paid_orders (chat_id)
        ''')

        # 人工接管状态表：用于重启后恢复人工接管会话
        cursor.execute('''
        CREATE TABLE IF NOT EXISTS manual_modes (
            chat_id TEXT PRIMARY KEY,
            item_id TEXT,
            entered_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )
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

    def is_item_info_stale(self, item_id, ttl_seconds):
        """
        判断商品信息缓存是否过期。

        Args:
            item_id: 商品ID
            ttl_seconds: 缓存有效秒数；小于等于0表示总是过期
        """
        if ttl_seconds <= 0:
            return True

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        try:
            cursor.execute(
                "SELECT last_updated FROM items WHERE item_id = ?",
                (item_id,)
            )
            result = cursor.fetchone()
            if not result or not result[0]:
                return True

            try:
                last_updated = datetime.fromisoformat(result[0])
            except ValueError:
                return True

            age_seconds = (datetime.now() - last_updated).total_seconds()
            return age_seconds > ttl_seconds
        except Exception as e:
            logger.error(f"判断商品缓存是否过期时出错: {e}")
            return True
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

    def get_last_user_message_by_chat(self, chat_id, item_id=None):
        """
        获取某个会话中最近一条买家消息，可按商品ID进一步过滤。

        Args:
            chat_id: 会话ID
            item_id: 商品ID，可选

        Returns:
            str: 最近一条用户消息；不存在则返回空字符串
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        try:
            if item_id:
                cursor.execute(
                    """
                    SELECT content FROM messages
                    WHERE chat_id = ? AND item_id = ? AND role = 'user'
                    ORDER BY timestamp DESC, id DESC
                    LIMIT 1
                    """,
                    (chat_id, item_id)
                )
            else:
                cursor.execute(
                    """
                    SELECT content FROM messages
                    WHERE chat_id = ? AND role = 'user'
                    ORDER BY timestamp DESC, id DESC
                    LIMIT 1
                    """,
                    (chat_id,)
                )

            result = cursor.fetchone()
            return result[0] if result else ""
        except Exception as e:
            logger.error(f"获取最近用户消息时出错: {e}")
            return ""
        finally:
            conn.close()

    def get_latest_chat_by_user_id(self, user_id):
        """
        根据买家ID获取最近一次出现过的会话，用于订单消息反查 chat_id/item_id。

        Args:
            user_id: 买家用户ID

        Returns:
            dict | None: {"chat_id": chat_id, "item_id": item_id}；找不到则返回None
        """
        if not user_id:
            return None

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        try:
            cursor.execute(
                """
                SELECT chat_id, item_id
                FROM messages
                WHERE user_id = ? AND role = 'user' AND chat_id IS NOT NULL AND chat_id != ''
                ORDER BY timestamp DESC, id DESC
                LIMIT 1
                """,
                (str(user_id),)
            )

            result = cursor.fetchone()
            if not result:
                return None

            chat_id, item_id = result
            return {
                "chat_id": chat_id,
                "item_id": item_id
            }
        except Exception as e:
            logger.error(f"根据用户ID获取最近会话时出错: {e}")
            return None
        finally:
            conn.close()

    def get_latest_buyer_by_chat_id(self, chat_id):
        """
        根据会话ID获取最近一条买家消息对应的 buyer_id/item_id。

        订单推送有时只给 sid/chat_id，不直接给买家ID；发送消息时需要用这个方法反查买家。

        Args:
            chat_id: 会话ID

        Returns:
            dict | None: {"buyer_id": user_id, "chat_id": chat_id, "item_id": item_id}；找不到则返回None
        """
        if not chat_id:
            return None

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        try:
            cursor.execute(
                """
                SELECT user_id, item_id
                FROM messages
                WHERE chat_id = ? AND role = 'user'
                ORDER BY timestamp DESC, id DESC
                LIMIT 1
                """,
                (str(chat_id),)
            )

            result = cursor.fetchone()
            if not result:
                return None

            buyer_id, item_id = result
            return {
                "buyer_id": buyer_id,
                "chat_id": str(chat_id),
                "item_id": item_id
            }
        except Exception as e:
            logger.error(f"根据会话ID获取最近买家时出错: {e}")
            return None
        finally:
            conn.close()

    def save_paid_order(self, buyer_id, chat_id, item_id, status):
        """
        保存或更新已购订单记录。

        Args:
            buyer_id: 买家ID
            chat_id: 会话ID
            item_id: 商品ID
            status: 订单状态，如 等待卖家发货 / 交易成功

        Returns:
            bool: 保存成功返回True；缺少关键ID或异常返回False
        """
        buyer_id = str(buyer_id).strip() if buyer_id else ""
        chat_id = str(chat_id).strip() if chat_id else ""
        item_id = str(item_id).strip() if item_id else ""
        status = str(status).strip() if status else ""

        if not buyer_id or not chat_id or not item_id:
            return False

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        try:
            now = datetime.now().isoformat()
            cursor.execute(
                """
                INSERT INTO paid_orders (buyer_id, chat_id, item_id, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(buyer_id, item_id)
                DO UPDATE SET chat_id = ?, status = ?, updated_at = ?
                """,
                (
                    buyer_id, chat_id, item_id, status, now, now,
                    chat_id, status, now
                )
            )
            conn.commit()
            logger.debug(f"已保存已购订单: buyer_id={buyer_id}, chat_id={chat_id}, item_id={item_id}, status={status}")
            return True
        except Exception as e:
            logger.error(f"保存已购订单时出错: {e}")
            conn.rollback()
            return False
        finally:
            conn.close()

    def get_paid_order(self, buyer_id, item_id):
        """
        查询某买家是否购买过某商品。

        Returns:
            dict | None: 已购订单记录；没有则返回None
        """
        buyer_id = str(buyer_id).strip() if buyer_id else ""
        item_id = str(item_id).strip() if item_id else ""
        if not buyer_id or not item_id:
            return None

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        try:
            cursor.execute(
                """
                SELECT buyer_id, chat_id, item_id, status, created_at, updated_at
                FROM paid_orders
                WHERE buyer_id = ? AND item_id = ?
                LIMIT 1
                """,
                (buyer_id, item_id)
            )
            row = cursor.fetchone()
            if not row:
                return None
            return {
                "buyer_id": row[0],
                "chat_id": row[1],
                "item_id": row[2],
                "status": row[3],
                "created_at": row[4],
                "updated_at": row[5],
            }
        except Exception as e:
            logger.error(f"查询已购订单时出错: {e}")
            return None
        finally:
            conn.close()

    def has_paid_order(self, buyer_id, item_id):
        """判断某买家是否已购买某商品。"""
        return self.get_paid_order(buyer_id, item_id) is not None

    def save_manual_mode(self, chat_id, item_id=None):
        """
        保存人工接管状态。重启程序后会从这里恢复。

        Args:
            chat_id: 会话ID
            item_id: 商品ID，可选

        Returns:
            bool: 保存成功返回True
        """
        chat_id = str(chat_id).strip() if chat_id else ""
        item_id = str(item_id).strip() if item_id else ""

        if not chat_id:
            return False

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        try:
            now = datetime.now().isoformat()
            cursor.execute(
                """
                INSERT INTO manual_modes (chat_id, item_id, entered_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(chat_id)
                DO UPDATE SET item_id = ?, updated_at = ?
                """,
                (chat_id, item_id, now, now, item_id, now)
            )
            conn.commit()
            logger.debug(f"已保存人工接管状态: chat_id={chat_id}, item_id={item_id}")
            return True
        except Exception as e:
            logger.error(f"保存人工接管状态时出错: {e}")
            conn.rollback()
            return False
        finally:
            conn.close()

    def remove_manual_mode(self, chat_id):
        """
        删除人工接管状态。只有手动恢复自动回复或超时退出时才调用。

        Args:
            chat_id: 会话ID

        Returns:
            bool: 删除成功返回True
        """
        chat_id = str(chat_id).strip() if chat_id else ""
        if not chat_id:
            return False

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        try:
            cursor.execute("DELETE FROM manual_modes WHERE chat_id = ?", (chat_id,))
            conn.commit()
            logger.debug(f"已删除人工接管状态: chat_id={chat_id}")
            return True
        except Exception as e:
            logger.error(f"删除人工接管状态时出错: {e}")
            conn.rollback()
            return False
        finally:
            conn.close()

    def get_manual_modes(self):
        """
        获取所有仍处于人工接管状态的会话。

        Returns:
            list[dict]: [{"chat_id": ..., "item_id": ..., "entered_at": ..., "updated_at": ...}]
        """
        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        try:
            cursor.execute(
                """
                SELECT chat_id, item_id, entered_at, updated_at
                FROM manual_modes
                ORDER BY updated_at DESC
                """
            )
            rows = cursor.fetchall()
            return [
                {
                    "chat_id": row[0],
                    "item_id": row[1],
                    "entered_at": row[2],
                    "updated_at": row[3],
                }
                for row in rows
            ]
        except Exception as e:
            logger.error(f"获取人工接管状态时出错: {e}")
            return []
        finally:
            conn.close()

    def save_item_reply_example(self, item_id, chat_id, user_question, seller_answer):
        """
        保存商品级人工回复样例，用于后续同商品RAG参考。

        Args:
            item_id: 商品ID
            chat_id: 会话ID
            user_question: 买家上一句问题
            seller_answer: 卖家人工回复

        Returns:
            bool: 成功新增返回True；被过滤或重复返回False
        """
        user_question = self._clean_example_text(user_question)
        seller_answer = self._clean_example_text(seller_answer)

        if not item_id or not chat_id or len(user_question) < 2 or len(seller_answer) < 3:
            return False

        if self._contains_unsafe_learning_content(user_question) or self._contains_unsafe_learning_content(seller_answer):
            logger.debug("人工回复样例包含敏感内容，跳过学习")
            return False

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        try:
            cursor.execute(
                """
                SELECT id FROM item_reply_examples
                WHERE item_id = ? AND user_question = ? AND seller_answer = ?
                LIMIT 1
                """,
                (item_id, user_question, seller_answer)
            )
            if cursor.fetchone():
                return False

            now = datetime.now().isoformat()
            cursor.execute(
                """
                INSERT INTO item_reply_examples
                (item_id, chat_id, user_question, seller_answer, usage_count, created_at)
                VALUES (?, ?, ?, ?, 0, ?)
                """,
                (item_id, chat_id, user_question, seller_answer, now)
            )

            conn.commit()
            logger.debug(f"已学习商品 {item_id} 的人工回复样例")
            return True
        except Exception as e:
            logger.error(f"保存人工回复样例时出错: {e}")
            conn.rollback()
            return False
        finally:
            conn.close()

    def get_item_reply_examples(self, item_id, current_question, limit=3):
        """
        获取同商品历史人工回复样例，优先返回与当前问题更相似的记录。

        Args:
            item_id: 商品ID
            current_question: 当前买家消息
            limit: 返回数量

        Returns:
            list[dict]: 人工回复样例
        """
        if not item_id or limit <= 0:
            return []

        conn = sqlite3.connect(self.db_path)
        cursor = conn.cursor()

        try:
            cursor.execute(
                """
                SELECT id, item_id, chat_id, user_question, seller_answer, usage_count, created_at
                FROM item_reply_examples
                WHERE item_id = ?
                ORDER BY created_at DESC, id DESC
                LIMIT 50
                """,
                (item_id,)
            )
            rows = cursor.fetchall()

            examples = []
            for row in rows:
                example = {
                    "id": row[0],
                    "item_id": row[1],
                    "chat_id": row[2],
                    "user_question": row[3],
                    "seller_answer": row[4],
                    "usage_count": row[5],
                    "created_at": row[6],
                    "score": self._question_similarity_score(current_question, row[3]),
                }
                examples.append(example)

            examples.sort(key=lambda item: (item["score"], item["created_at"], item["id"]), reverse=True)
            selected = examples[:limit]

            if selected:
                now = datetime.now().isoformat()
                selected_ids = [example["id"] for example in selected]
                cursor.executemany(
                    """
                    UPDATE item_reply_examples
                    SET usage_count = usage_count + 1, last_used_at = ?
                    WHERE id = ?
                    """,
                    [(now, example_id) for example_id in selected_ids]
                )
                conn.commit()

            return selected
        except Exception as e:
            logger.error(f"获取商品人工回复样例时出错: {e}")
            return []
        finally:
            conn.close()

    def _clean_example_text(self, text):
        """清理人工回复样例文本，避免保存多余空白。"""
        if text is None:
            return ""
        return " ".join(str(text).strip().split())

    def _contains_unsafe_learning_content(self, text):
        """过滤不适合学习进自动回复的站外交易或敏感内容。"""
        lowered = text.lower()
        unsafe_markers = ["微信", "qq", "支付宝", "银行卡", "线下", "v信", "vx"]
        return any(marker in lowered for marker in unsafe_markers)

    def _question_similarity_score(self, current_question, learned_question):
        """轻量相似度：关键词命中 + 字符重合，避免引入向量库。"""
        current = self._clean_example_text(current_question)
        learned = self._clean_example_text(learned_question)

        if not current or not learned:
            return 0

        score = 0
        keywords = [
            "观看", "登录", "播放器", "深造", "课程", "资料", "回放", "更新",
            "年级", "科目", "班型", "价格", "优惠", "便宜", "发货", "账号",
            "手机", "电脑", "密码", "有效期", "多久", "怎么", "哪里"
        ]
        for keyword in keywords:
            if keyword in current and keyword in learned:
                score += 5

        current_chars = set(current)
        learned_chars = set(learned)
        if current_chars and learned_chars:
            score += len(current_chars & learned_chars)

        return score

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
