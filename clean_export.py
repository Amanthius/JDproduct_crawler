import argparse
import csv
import html
import json
import os
import re

SKU_RE = re.compile(r"/(\d+)\.html")
PRICE_RE = re.compile(r"(\d+(?:\.\d+)?)")
RATE_RE = re.compile(r"(\d+(?:\.\d+)?)%")
SPACE_RE = re.compile(r"[ \t\r\f\v]+")
TITLE_SUFFIX_RE = re.compile(r"\s*收藏\s*$")


def extract_sku(url):
    match = SKU_RE.search(url or "")
    return match.group(1) if match else ""


def parse_price(raw):
    if not raw:
        return None
    match = PRICE_RE.search(str(raw).replace(",", "").strip())
    return float(match.group(1)) if match else None


def parse_good_rate(raw):
    if not raw:
        return None
    match = RATE_RE.search(str(raw).strip())
    return float(match.group(1)) if match else None


def clean_title(raw):
    text = html.unescape(raw or "").strip()
    text = SPACE_RE.sub(" ", text)
    return TITLE_SUFFIX_RE.sub("", text).strip()


def clean_comment(raw):
    original = raw or ""
    unescaped = html.unescape(original)
    decoded_entity = unescaped != original
    has_newline = "\n" in unescaped or "\r" in unescaped
    normalized = unescaped.replace("\r\n", " ").replace("\r", " ").replace("\n", " ")
    normalized = SPACE_RE.sub(" ", normalized).strip()
    return normalized, decoded_entity, has_newline


def load_products(file_path):
    """兼容读取 JSONL（每行一个商品）与早期整块 JSON 数组文件。"""
    products = []
    with open(file_path, "r", encoding="utf-8") as fh:
        content = fh.read().strip()
    if not content:
        return products

    if content.startswith("["):
        items = json.loads(content)
    else:
        items = [json.loads(line) for line in content.splitlines() if line.strip()]

    fallback_cat = os.path.splitext(os.path.basename(file_path))[0]
    for item in items:
        url = str(item.get("url") or "").strip()
        raw_comments = item.get("comments")
        if raw_comments is None:
            raw_comments = item.get("comment") or []

        comments = []
        for c in raw_comments:
            comments.append(
                {
                    "comment_id": str(c.get("comment_id") or c.get("用户ID") or "").strip(),
                    "content": str(c.get("content") if "content" in c else c.get("评论", "")),
                    "comment_time": str(c.get("comment_time") or c.get("评论日期") or "").strip(),
                }
            )

        products.append(
            {
                "category": str(item.get("category") or fallback_cat).strip(),
                "sku": str(item.get("sku") or extract_sku(url)).strip(),
                "url": url,
                "title": str(item.get("title") or item.get("商品信息") or "").strip(),
                "price_raw": str(item.get("price_raw") or item.get("价格") or "").strip(),
                "good_rate_raw": str(item.get("good_rate_raw") or item.get("好评率") or "").strip(),
                "comments": comments,
            }
        )
    return products


def process_file(file_path, output_csv=None, dedup_mode="sku"):
    """清洗单个数据文件，按 SKU 聚合商品并执行去重，可选导出 CSV。"""
    raw_items = load_products(file_path)
    category = raw_items[0]["category"] if raw_items else os.path.basename(file_path)

    merged = {}
    raw_comments = 0
    for item in raw_items:
        raw_comments += len(item["comments"])
        sku = item["sku"] or f"_unknown_{len(merged)}"
        if sku not in merged:
            merged[sku] = {**item, "comments": list(item["comments"])}
        else:
            if not merged[sku]["title"] and item["title"]:
                merged[sku]["title"] = item["title"]
            if not merged[sku]["price_raw"] and item["price_raw"]:
                merged[sku]["price_raw"] = item["price_raw"]
            if not merged[sku]["good_rate_raw"] and item["good_rate_raw"]:
                merged[sku]["good_rate_raw"] = item["good_rate_raw"]
            merged[sku]["comments"].extend(item["comments"])

    sku_seen = set()
    global_seen = set()
    rows = []
    sku_dedup_count = 0
    global_dedup_count = 0
    invalid_prices = 0
    missing_rates = 0
    html_entities = 0
    newlines = 0

    for sku, prod in merged.items():
        title = clean_title(prod["title"])
        price = parse_price(prod["price_raw"])
        good_rate = parse_good_rate(prod["good_rate_raw"])
        if price is None:
            invalid_prices += 1
        if good_rate is None:
            missing_rates += 1

        for c in prod["comments"]:
            text, has_entity, has_nl = clean_comment(c["content"])
            if not text:
                continue

            cid = c["comment_id"]
            if cid and (sku, cid) in sku_seen:
                continue
            if cid:
                sku_seen.add((sku, cid))
            sku_dedup_count += 1

            is_global_dup = bool(cid and cid in global_seen)
            if not is_global_dup:
                if cid:
                    global_seen.add(cid)
                global_dedup_count += 1

            if dedup_mode == "global" and is_global_dup:
                continue

            if has_entity:
                html_entities += 1
            if has_nl:
                newlines += 1

            rows.append(
                {
                    "category": prod["category"],
                    "sku": sku,
                    "url": prod["url"],
                    "title": title,
                    "price": "" if price is None else price,
                    "good_rate_pct": "" if good_rate is None else good_rate,
                    "comment_id": cid,
                    "content": text,
                    "comment_time": c["comment_time"],
                }
            )

    if output_csv:
        parent = os.path.dirname(output_csv)
        if parent:
            os.makedirs(parent, exist_ok=True)
        fieldnames = [
            "category",
            "sku",
            "url",
            "title",
            "price",
            "good_rate_pct",
            "comment_id",
            "content",
            "comment_time",
        ]
        with open(output_csv, "w", newline="", encoding="utf-8-sig") as fh:
            writer = csv.DictWriter(fh, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

    return {
        "category": category,
        "raw_products": len(raw_items),
        "unique_skus": len(merged),
        "raw_comments": raw_comments,
        "sku_dedup": sku_dedup_count,
        "global_dedup": global_dedup_count,
        "invalid_prices": invalid_prices,
        "missing_rates": missing_rates,
        "html_entities": html_entities,
        "newlines": newlines,
    }


def print_stats_table(stats_list, markdown=False):
    headers = [
        "品类",
        "原始商品",
        "唯一SKU",
        "原始评论",
        "同SKU去重",
        "全局SPU去重",
        "异常价格",
        "缺失好评率",
        "HTML实体",
        "换行规整",
    ]
    keys = [
        "raw_products",
        "unique_skus",
        "raw_comments",
        "sku_dedup",
        "global_dedup",
        "invalid_prices",
        "missing_rates",
        "html_entities",
        "newlines",
    ]

    rows = []
    totals = [0] * len(keys)
    for st in stats_list:
        vals = [st[k] for k in keys]
        for i, v in enumerate(vals):
            totals[i] += v
        rows.append([st["category"]] + [f"{v:,}" for v in vals])

    if len(stats_list) > 1:
        rows.append(["合计"] + [f"{v:,}" for v in totals])

    if markdown:
        print("| " + " | ".join(headers) + " |")
        print("| " + " | ".join(["---"] + ["---:"] * (len(headers) - 1)) + " |")
        for r in rows:
            print("| " + " | ".join(r) + " |")
        return

    widths = [max(len(headers[i]), *(len(r[i]) for r in rows)) for i in range(len(headers))]
    print(" | ".join(headers[i].ljust(widths[i]) for i in range(len(headers))))
    print("-+-".join("-" * widths[i] for i in range(len(headers))))
    for r in rows:
        print(
            " | ".join(
                r[i].ljust(widths[i]) if i == 0 else r[i].rjust(widths[i])
                for i in range(len(headers))
            )
        )


def main():
    parser = argparse.ArgumentParser(description="原始评论数据清洗、去重与 CSV 导出脚本")
    parser.add_argument("input_path", help="输入文件或包含 .jsonl/.json 的目录")
    parser.add_argument("-o", "--output", default=None, help="输出 CSV 文件或目录")
    parser.add_argument(
        "--dedup",
        choices=("sku", "global"),
        default="sku",
        help="去重模式: sku（单商品内去重）或 global（跨同款SKU全局去重）",
    )
    parser.add_argument("--stats-only", action="store_true", help="仅打印数据统计，不写 CSV")
    parser.add_argument("--markdown", action="store_true", help="以 Markdown 表格格式输出统计")
    args = parser.parse_args()

    stats_list = []
    if os.path.isfile(args.input_path):
        out_csv = None if args.stats_only else args.output
        stats_list.append(process_file(args.input_path, out_csv, dedup_mode=args.dedup))
    else:
        files = sorted(
            os.path.join(args.input_path, f)
            for f in os.listdir(args.input_path)
            if f.lower().endswith((".jsonl", ".json", ".txt"))
        )
        for fp in files:
            out_csv = None
            if not args.stats_only and args.output:
                stem = os.path.splitext(os.path.basename(fp))[0]
                out_csv = os.path.join(args.output, f"{stem}.csv")
            stats_list.append(process_file(fp, out_csv, dedup_mode=args.dedup))

    print_stats_table(stats_list, markdown=args.markdown)


if __name__ == "__main__":
    main()
