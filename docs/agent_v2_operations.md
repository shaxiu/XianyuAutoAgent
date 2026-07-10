# Agent V2 运维手册

## 1. 默认状态与上线顺序

`AGENT_V2_ENABLED` 默认是 `False`。未显式开启时，机器人继续使用原有 `price/tech/default/aftersale` 路由和提示词。

推荐顺序：

1. 安装依赖并备份 `data/chat_history.db`。
2. 运行黄金回放和历史数据库只读回放。
3. 在记忆管理页审核已有 `pending` 或冲突记忆。
4. 设置 `AGENT_V2_ENABLED=True` 后启动机器人。
5. 观察回复、兜底、零模型调用、记忆辅助和重复拦截指标。
6. 出现异常时立即关闭开关并重启，恢复旧链路。

## 2. 配置

```dotenv
AGENT_V2_ENABLED=False
CHAT_DB_PATH=data/chat_history.db
MODEL_TIMEOUT_SECONDS=20
MODEL_MAX_RETRIES=2
MEMORY_AUTO_ACTIVATE_CONFIDENCE=0.85
MEMORY_LEARNING_QUIET_SECONDS=5
MEMORY_ADMIN_HOST=127.0.0.1
MEMORY_ADMIN_PORT=8765
MEMORY_ADMIN_TOKEN=
COURSE_KNOWLEDGE_DIR=data/knowledge
```

- `MEMORY_AUTO_ACTIVATE_CONFIDENCE`：高于阈值、没有事实冲突且不含敏感联系方式时，人工经验自动生效。
- `MEMORY_LEARNING_QUIET_SECONDS`：连续人工回复合并为一个学习任务前等待的静默时间。
- 管理页默认只监听回环地址。绑定 `0.0.0.0` 或其他非本机地址时必须设置 `MEMORY_ADMIN_TOKEN`。

## 3. 离线回放

黄金用例：

```bash
python3 scripts/replay_conversations.py \
  --fixture tests/fixtures/golden_conversations.json
```

历史数据库：

```bash
python3 scripts/replay_conversations.py \
  --db data/chat_history.db \
  --limit 50
```

数据库模式使用只读连接，不连接闲鱼 WebSocket、不调用 `send_msg()`，并掩码 user/chat ID。重点检查：

- `好的` 是否只简短收尾。
- 已知年级和班型是否被重复询问。
- 犹豫时是否先询问或解决顾虑。
- 购买与售后动作是否匹配当前阶段。
- 未知课程事实是否保持“暂未写明/需要确认”。

## 4. 记忆管理

```bash
python3 memory_admin.py
```

默认访问地址：`http://127.0.0.1:8765/memories`。

处理建议：

- `active`：已参与自动回复，可继续修订事实、策略和参考话术。
- `pending`：低置信、含敏感信息或与既有事实冲突，需要人工核对后再设为 `active`。
- `disabled`：不会参与检索，可随时恢复。
- 重复记忆只在 `course_key` 与 `question_type` 相同时合并。
- 修改、停用或恢复后，下一轮回复立即读取新状态，无需改提示词。

管理页若需远程访问：

```dotenv
MEMORY_ADMIN_HOST=0.0.0.0
MEMORY_ADMIN_TOKEN=请设置长随机令牌
```

请求使用 `Authorization: Bearer <token>`，也可以临时使用 `?token=<token>`。

## 5. 添加课程 Markdown

在 `data/knowledge/courses/` 新增一门课程一个文件。最小 front matter：

```markdown
---
course_key: shiwu-math-qianao-4
name: 拾伍思维四年级浅奥
aliases:
  - 4年级浅奥
item_ids:
  - 闲鱼商品ID
subject: 数学
grade: 四年级
updated_at: 2026-07-10
---

## 课程定位
主要用于自主学习。

## 资料与纸质书
书内有详细解析。
```

添加或修改后重启机器人以重建本地 FTS 索引。价格、库存、开课时间和有效期等易变信息应附核验日期；矛盾信息写入“暂未确认的信息”，不要自行补全。

## 6. 指标与排查

管理页顶部显示最近 24 小时：

- **自动回复**：已生成并审计的回复决策数。
- **兜底回复**：模型、证据或校验失败后使用意图兜底的数量。
- **零模型调用**：确认消息等确定性路径数量。
- **记忆辅助**：引用已生效人工记忆的回复数量。
- **重复拦截**：相同平台消息 ID 被持久化去重拦截的次数。

排查顺序：先看 `fallback_reason` 和模型尝试次数，再核对使用的知识 ID、记忆 ID、课程映射及对应 Markdown。记忆详情页会显示掩码会话、使用时间和关联回复动作。

## 7. 回退

```dotenv
AGENT_V2_ENABLED=False
```

保存配置并重启 `main.py`。旧 Agent、旧提示词、聊天记录和人工回答样例均保留；关闭 V2 不会删除课程知识、学习任务或结构化记忆。
