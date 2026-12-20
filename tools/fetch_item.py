#!/usr/bin/env python3
"""
离线解析闲鱼商品信息并生成 SQLite UPSERT SQL（或直接写入 chat_history.db）。

用于将浏览器 DevTools 导出的商品 JSON 或手动填写的模板写入数据库，
从而跳过容易触发 RGV587 风控的在线商品详情接口。仅使用 Python 3 标准库。
"""

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple


def load_item_do_from_file(path: str) -> Dict[str, Any]:
    """从本地 JSON 文件加载 itemDO（兼容完整 MTOP 响应或纯 itemDO 对象）。"""
    with open(path, "r", encoding="utf-8") as f:
        obj = json.load(f)

    if not isinstance(obj, dict):
        raise ValueError("JSON 顶层必须是对象")

    nested = obj.get("data", {}).get("itemDO") if isinstance(obj.get("data"), dict) else None
    if isinstance(nested, dict):
        return nested
    return obj


def build_template_item_do(item_id: str) -> Dict[str, Any]:
    """构造最小可用 itemDO 模板。"""
    return {
        "itemId": item_id,
        "title": "请替换为商品标题",
        "desc": "请替换为商品详细描述",
        "soldPrice": "0.00",
        "quantity": 1,
        "skuList": [],
    }


def escape_sql(value: str) -> str:
    """转义 SQL 单引号。"""
    return value.replace("'", "''")


def extract_price_and_desc(item_do: Dict[str, Any]) -> Tuple[float, str]:
    """提取价格和描述，与 context_manager.py 保持一致。"""
    try:
        price = float(item_do.get("soldPrice", 0) or 0)
    except (TypeError, ValueError):
        price = 0.0
    desc = str(item_do.get("desc", "") or "")
    return price, desc


def build_upsert_sql(item_id: str, item_do: Dict[str, Any]) -> str:
    """生成写入 items 表的 SQLite UPSERT 语句。"""
    price, desc = extract_price_and_desc(item_do)
    compact_json = json.dumps(item_do, ensure_ascii=False, separators=(",", ":"))
    now = datetime.now().strftime("%Y-%m-%dT%H:%M:%S")
    return (
        "INSERT INTO items (item_id, data, price, description, last_updated) "
        f"VALUES ('{escape_sql(item_id)}', '{escape_sql(compact_json)}', {price}, "
        f"'{escape_sql(desc)}', '{escape_sql(now)}') "
        "ON CONFLICT(item_id) DO UPDATE SET "
        "data = excluded.data, price = excluded.price, "
        "description = excluded.description, last_updated = excluded.last_updated;"
    )


def upsert_into_sqlite(db_path: str, item_id: str, item_do: Dict[str, Any]) -> None:
    """直接将商品信息写入 SQLite 数据库。"""
    parent = os.path.dirname(os.path.abspath(db_path))
    if parent:
        os.makedirs(parent, exist_ok=True)

    price, desc = extract_price_and_desc(item_do)
    data_json = json.dumps(item_do, ensure_ascii=False)
    now = datetime.now().isoformat()

    conn = sqlite3.connect(db_path)
    try:
        cursor = conn.cursor()
        cursor.execute(
            """
            CREATE TABLE IF NOT EXISTS items (
                item_id TEXT PRIMARY KEY,
                data TEXT NOT NULL,
                price REAL,
                description TEXT,
                last_updated DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cursor.execute(
            """
            INSERT INTO items (item_id, data, price, description, last_updated)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(item_id)
            DO UPDATE SET data = ?, price = ?, description = ?, last_updated = ?
            """,
            (item_id, data_json, price, desc, now, data_json, price, desc, now),
        )
        conn.commit()
    finally:
        conn.close()


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="离线解析闲鱼商品 JSON 并生成 SQLite UPSERT SQL（纯标准库）"
    )
    parser.add_argument("positional_item", nargs="?", help="闲鱼商品 ID")
    parser.add_argument("--item", "-item", dest="item_id", default="", help="闲鱼商品 ID")
    parser.add_argument(
        "--from-json",
        "-from-json",
        dest="from_json",
        default="",
        help="从本地 JSON 文件读取（支持浏览器 DevTools 复制的完整接口响应或纯 itemDO JSON）",
    )
    parser.add_argument(
        "--template",
        "-template",
        action="store_true",
        help="输出最小可用 itemDO 模板 JSON 与对应 SQL",
    )
    parser.add_argument("--sql", "-sql", default="", help="可选：将 SQL 写入指定文件")
    parser.add_argument("--json", "-json", dest="out_json", default="", help="可选：将 itemDO JSON 写入指定文件")
    parser.add_argument("--db", "-db", default="", help="可选：直接写入指定的 SQLite 数据库（如 data/chat_history.db）")
    return parser.parse_args(argv)


def main() -> int:
    args = parse_args()
    item_id = (args.item_id or args.positional_item or "").strip()
    if not item_id or (not args.template and not args.from_json):
        print(
            "用法:\n"
            "  python3 tools/fetch_item.py --item <商品ID> --from-json resp.json [--sql item.sql] [--json item.json] [--db data/chat_history.db]\n"
            "  python3 tools/fetch_item.py --item <商品ID> --template [--json item.json] [--sql item.sql]",
            file=sys.stderr,
        )
        return 1

    if args.template:
        item_do = build_template_item_do(item_id)
    else:
        try:
            item_do = load_item_do_from_file(args.from_json)
        except Exception as e:
            print(f"解析 {args.from_json} 失败: {e}", file=sys.stderr)
            return 1

    pretty_json = json.dumps(item_do, ensure_ascii=False, indent=2)
    sql_stmt = build_upsert_sql(item_id, item_do)

    if args.out_json:
        with open(args.out_json, "w", encoding="utf-8") as f:
            f.write(pretty_json + "\n")
        print(f"已写入 JSON: {args.out_json}", file=sys.stderr)

    if args.sql:
        with open(args.sql, "w", encoding="utf-8") as f:
            f.write(sql_stmt + "\n")
        print(f"已写入 SQL: {args.sql}", file=sys.stderr)

    if args.db:
        upsert_into_sqlite(args.db, item_id, item_do)
        print(f"已写入数据库: {args.db}", file=sys.stderr)

    print("=== itemDO JSON ===")
    print(pretty_json)
    print("\n=== SQLite UPSERT SQL (写入 data/chat_history.db 的 items 表) ===")
    print(sql_stmt)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
