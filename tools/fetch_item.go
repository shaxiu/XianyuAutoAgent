package main

import (
	"bytes"
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"strconv"
	"strings"
	"time"
)

type mtopResponse struct {
	Data struct {
		ItemDO json.RawMessage `json:"itemDO"`
	} `json:"data"`
}

func main() {
	itemID := flag.String("item", "", "闲鱼商品 ID（必填，也支持直接作为位置参数传入）")
	fromJSON := flag.String("from-json", "", "从本地 JSON 文件读取（支持浏览器 DevTools 复制的完整接口响应或纯 itemDO JSON）")
	showTemplate := flag.Bool("template", false, "输出最小可用 itemDO 模板 JSON 与对应 SQL")
	outSQL := flag.String("sql", "", "可选：将生成的 SQLite INSERT 语句写入指定文件")
	outJSON := flag.String("json", "", "可选：将解析后的 itemDO JSON 写入指定文件")
	flag.Parse()

	if *itemID == "" && flag.NArg() > 0 {
		*itemID = flag.Arg(0)
	}
	if strings.TrimSpace(*itemID) == "" || (!*showTemplate && *fromJSON == "") {
		fmt.Fprintln(os.Stderr, "用法:")
		fmt.Fprintln(os.Stderr, "  go run tools/fetch_item.go -item <商品ID> -from-json resp.json [-sql item.sql] [-json item.json]")
		fmt.Fprintln(os.Stderr, "  go run tools/fetch_item.go -item <商品ID> -template [-json item.json] [-sql item.sql]")
		os.Exit(1)
	}

	var itemDO json.RawMessage
	var err error
	if *showTemplate {
		itemDO = buildTemplateItemDO(*itemID)
	} else {
		itemDO, err = loadItemDOFromFile(*fromJSON)
		if err != nil {
			fmt.Fprintf(os.Stderr, "解析 %s 失败: %v\n", *fromJSON, err)
			os.Exit(1)
		}
	}

	var pretty bytes.Buffer
	if err := json.Indent(&pretty, itemDO, "", "  "); err != nil {
		fmt.Fprintf(os.Stderr, "格式化 JSON 失败: %v\n", err)
		os.Exit(1)
	}

	sqlStmt, err := buildUpsertSQL(*itemID, itemDO)
	if err != nil {
		fmt.Fprintf(os.Stderr, "生成 SQL 失败: %v\n", err)
		os.Exit(1)
	}

	if *outJSON != "" {
		if err := os.WriteFile(*outJSON, append(pretty.Bytes(), '\n'), 0644); err != nil {
			fmt.Fprintf(os.Stderr, "写入 JSON 文件失败: %v\n", err)
			os.Exit(1)
		}
		fmt.Fprintf(os.Stderr, "已写入 JSON: %s\n", *outJSON)
	}
	if *outSQL != "" {
		if err := os.WriteFile(*outSQL, []byte(sqlStmt+"\n"), 0644); err != nil {
			fmt.Fprintf(os.Stderr, "写入 SQL 文件失败: %v\n", err)
			os.Exit(1)
		}
		fmt.Fprintf(os.Stderr, "已写入 SQL: %s\n", *outSQL)
	}

	fmt.Println("=== itemDO JSON ===")
	fmt.Println(pretty.String())
	fmt.Println("\n=== SQLite UPSERT SQL (写入 data/chat_history.db 的 items 表) ===")
	fmt.Println(sqlStmt)
}

func loadItemDOFromFile(path string) (json.RawMessage, error) {
	raw, err := os.ReadFile(path)
	if err != nil {
		return nil, err
	}
	raw = bytes.TrimSpace(raw)

	var wrapped mtopResponse
	if err := json.Unmarshal(raw, &wrapped); err == nil && len(wrapped.Data.ItemDO) > 0 && string(wrapped.Data.ItemDO) != "null" {
		return wrapped.Data.ItemDO, nil
	}

	var obj map[string]json.RawMessage
	if err := json.Unmarshal(raw, &obj); err != nil {
		return nil, fmt.Errorf("文件内容不是合法的 JSON 对象: %w", err)
	}
	return raw, nil
}

func buildTemplateItemDO(itemID string) json.RawMessage {
	tpl := map[string]any{
		"itemId":    itemID,
		"title":     "请替换为商品标题",
		"desc":      "请替换为商品详细描述",
		"soldPrice": "0.00",
		"quantity":  1,
		"skuList":   []any{},
	}
	b, _ := json.Marshal(tpl)
	return b
}

func buildUpsertSQL(itemID string, itemDO json.RawMessage) (string, error) {
	var fields struct {
		SoldPrice json.RawMessage `json:"soldPrice"`
		Desc      string          `json:"desc"`
	}
	if err := json.Unmarshal(itemDO, &fields); err != nil {
		return "", err
	}

	price := 0.0
	if len(fields.SoldPrice) > 0 {
		s := strings.Trim(string(fields.SoldPrice), `"`)
		if p, err := strconv.ParseFloat(s, 64); err == nil {
			price = p
		}
	}

	var compact bytes.Buffer
	if err := json.Compact(&compact, itemDO); err != nil {
		return "", err
	}

	now := time.Now().Format("2006-01-02T15:04:05")
	sql := fmt.Sprintf(
		"INSERT INTO items (item_id, data, price, description, last_updated) VALUES ('%s', '%s', %v, '%s', '%s') "+
			"ON CONFLICT(item_id) DO UPDATE SET data = excluded.data, price = excluded.price, description = excluded.description, last_updated = excluded.last_updated;",
		escapeSQL(itemID),
		escapeSQL(compact.String()),
		price,
		escapeSQL(fields.Desc),
		escapeSQL(now),
	)
	return sql, nil
}

func escapeSQL(s string) string {
	return strings.ReplaceAll(s, "'", "''")
}
