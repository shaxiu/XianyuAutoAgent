# 课程 Markdown 目录说明

每门课程在 `data/knowledge/courses/` 下单独创建一个 `.md` 文件。文件必须使用 YAML front matter，包含以下字段：

```yaml
---
course_key: stable-course-key
name: 对外课程名称
aliases:
  - 常用简称
item_ids:
  - 闲鱼商品ID
subject: 数学
grade: 四年级
updated_at: 2026-07-10
---
```

正文使用 `##` 拆分课程定位、适合人群、课程内容、观看方式、资料与纸质书、更新与有效期、价格信息、试看规则、暂未确认的信息和推荐回答等小节。

后续收到卖家提供的课程文本时，应先去重并区分明确事实、销售口径和未知信息；矛盾内容标记待确认，不自行猜测。价格、库存和开课时间等易变信息应写明核验日期。
