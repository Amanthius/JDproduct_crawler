import argparse
import json
import os
import random
import re
import time
from urllib.parse import quote

DEFAULT_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/135.0.0.0 Safari/537.36"
)


def init_browser(port=None, no_imgs=True):
    """初始化 Chromium 浏览器实例，按需配置无图加速、静音与调试端口。"""
    from DrissionPage import Chromium, ChromiumOptions
    from DrissionPage.common import Settings

    Settings.set_language("zh_cn")
    Settings.raise_when_ele_not_found = False

    co = ChromiumOptions()
    co.set_user_agent(DEFAULT_UA)
    co.no_imgs(no_imgs).mute(True)
    if port is not None:
        co.set_local_port(port)

    return Chromium(addr_or_opts=co)


def extract_percentage(text):
    """从文本中提取百分比字符串（如 '97%'），未匹配时返回空串。"""
    match = re.search(r"\d+(?:\.\d+)?%", text or "")
    return match.group(0) if match else ""


def safe_text(page, selector):
    """安全获取页面元素文本，元素不存在时返回空串，避免污染原始字段。"""
    ele = page.ele(selector)
    if not ele:
        return ""
    return (ele.text or "").strip()


def get_sku_list(page, keyword, max_pages=10, max_products=50):
    """打开搜索页并循环翻页，提取去重后的商品 SKU 列表。"""
    search_url = f"https://search.jd.com/Search?keyword={quote(keyword)}&psort=4&stock=1"
    page.get(search_url)

    sku_list = []
    seen = set()

    for page_num in range(1, max_pages + 1):
        time.sleep(random.uniform(1, 2))
        gl_warp = page.ele(".gl-warp clearfix")
        if gl_warp:
            for item in gl_warp.eles("tag:li") or []:
                sku = item.attr("data-sku")
                if sku:
                    sku_str = str(sku).strip()
                    if sku_str not in seen:
                        seen.add(sku_str)
                        sku_list.append(sku_str)
                        if len(sku_list) >= max_products:
                            return sku_list

        if page_num >= max_pages:
            break

        next_btn = page("下一页", timeout=2)
        if not next_btn:
            break
        try:
            next_btn.click(by_js=True)
            page.wait.load_start()
        except Exception as exc:
            print(f"[警告] 第 {page_num} 页点击下一页失败: {exc}")
            break

    return sku_list


def _find_comment_infos(node):
    """递归遍历响应 JSON 节点，查找所有 commentInfo，避免写死楼层下标。"""
    if isinstance(node, dict):
        info = node.get("commentInfo")
        if isinstance(info, dict):
            yield info
        for key, value in node.items():
            if key != "commentInfo" and isinstance(value, (dict, list)):
                yield from _find_comment_infos(value)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                yield from _find_comment_infos(item)


def extract_comments(responses):
    """从监听捕获到的 client.action 响应中解析评论，并按 commentId 去重。"""
    comments = []
    seen_ids = set()

    for resp in responses or []:
        if isinstance(resp, (dict, list, str, bytes)):
            body = resp
        else:
            inner = getattr(resp, "response", None)
            body = getattr(inner, "body", None) if inner is not None else None

        if isinstance(body, bytes):
            body = body.decode("utf-8", errors="replace")
        if isinstance(body, str):
            text = body.strip()
            if not text:
                continue
            try:
                body = json.loads(text)
            except json.JSONDecodeError:
                continue

        if not isinstance(body, (dict, list)):
            continue

        for info in _find_comment_infos(body):
            cid = str(info.get("commentId") or "").strip()
            content = str(info.get("commentData") or "")
            ctime = str(info.get("commentDate") or "").strip()
            if not cid or not content.strip() or cid in seen_ids:
                continue
            seen_ids.add(cid)
            comments.append(
                {
                    "comment_id": cid,
                    "content": content,
                    "comment_time": ctime,
                }
            )

    return comments


def crawl_product(page, sku, category):
    """进入单个商品页，模拟点击与滚动加载评价，并拦截评论接口返回包。"""
    url = f"https://item.jd.com/{sku}.html"
    page.get(url)

    title = safe_text(page, ".sku-name")
    price_raw = safe_text(page, ".p-price")
    good_rate_raw = extract_percentage(safe_text(page, ".applause-rate"))

    # 在触发评价加载前开启监听，finally 中确保关闭，防止影响下一个商品
    page.listen.start("client.action")
    responses = []
    try:
        time.sleep(0.5)
        btn = page("全部评价", timeout=2)
        if btn:
            btn.click(by_js=True)

        width = page.run_js("return document.documentElement.scrollWidth") or 1280
        height = page.run_js("return document.documentElement.scrollHeight") or 720
        center_x = int(width) // 2
        center_y = int(height) // 2

        page.actions.move_to((center_x, center_y))
        page.actions.m_click()
        page.actions.down(400)

        resps = page.listen.wait(count=30, timeout=12, fit_count=False)
        page.actions.m_click()
        if isinstance(resps, (list, tuple)):
            responses = list(resps)
    finally:
        try:
            page.listen.stop()
        except Exception:
            pass

    return {
        "category": category,
        "sku": sku,
        "url": url,
        "title": title,
        "price_raw": price_raw,
        "good_rate_raw": good_rate_raw,
        "comments": extract_comments(responses),
    }


def crawl_with_retry(page, sku, category, max_retries=3):
    """单商品抓取失败时进行指数退避重试，提升长周期运行稳定性。"""
    for attempt in range(1, max_retries + 1):
        try:
            return crawl_product(page, sku, category)
        except Exception as exc:
            if attempt >= max_retries:
                raise
            wait_sec = (2 ** attempt) + random.uniform(0.5, 1.5)
            print(f"[重试] SKU={sku} 第 {attempt} 次失败 ({exc})，{wait_sec:.1f}s 后重试...")
            time.sleep(wait_sec)


def load_done_skus(output_path):
    """读取已有 JSONL 输出文件中已保存的 SKU，用于断点续爬。"""
    done = set()
    if not os.path.exists(output_path):
        return done
    with open(output_path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if obj.get("sku"):
                    done.add(str(obj["sku"]))
            except json.JSONDecodeError:
                continue
    return done


def append_jsonl(output_path, record):
    """每完成一个商品立即追加写入一行 JSON，避免中途中断丢失进度。"""
    parent = os.path.dirname(output_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(output_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")


def parse_args():
    parser = argparse.ArgumentParser(
        description="基于 DrissionPage 自动化翻页与 CDP 流量监听的京东商品评论爬虫"
    )
    parser.add_argument("--keyword", required=True, help="京东搜索关键词，例如：环保马克杯")
    parser.add_argument("--category", default="", help="保存的品类名称，默认与关键词一致")
    parser.add_argument("--max-pages", type=int, default=10, help="搜索页最大翻页数（默认 10）")
    parser.add_argument("--max-products", type=int, default=50, help="最多采集商品数量（默认 50）")
    parser.add_argument(
        "-o", "--output", default="data/raw/output.jsonl", help="输出 JSONL 文件路径"
    )
    parser.add_argument("--port", type=int, default=None, help="连接已有 Chromium 调试端口")
    parser.add_argument("--with-imgs", action="store_true", help="采集时加载图片（默认关闭以提速）")
    return parser.parse_args()


def main():
    args = parse_args()
    category = args.category.strip() or args.keyword.strip()

    done_skus = load_done_skus(args.output)
    if done_skus:
        print(f"[断点恢复] 已从 {args.output} 读取 {len(done_skus)} 个已完成 SKU，将自动跳过。")

    browser = init_browser(port=args.port, no_imgs=not args.with_imgs)
    page = browser.latest_tab
    crawled_count = 0
    comment_count = 0
    failed_skus = []

    try:
        sku_list = get_sku_list(
            page,
            keyword=args.keyword,
            max_pages=args.max_pages,
            max_products=args.max_products,
        )
        pending = [sku for sku in sku_list if sku not in done_skus]
        print(f"[任务开始] 共发现 {len(sku_list)} 个 SKU，待采集 {len(pending)} 个。")

        for idx, sku in enumerate(pending, start=1):
            try:
                record = crawl_with_retry(page, sku, category)
                append_jsonl(args.output, record)
                crawled_count += 1
                comment_count += len(record["comments"])
                print(f"[{idx}/{len(pending)}] SKU={sku} 完成，提取评论 {len(record['comments'])} 条")
            except Exception as exc:
                failed_skus.append(sku)
                print(f"[{idx}/{len(pending)}] SKU={sku} 采集失败: {exc}")

            if idx % 5 == 0 and idx < len(pending):
                time.sleep(random.uniform(5, 10))
    finally:
        try:
            browser.quit()
        except Exception:
            pass

    print(
        f"[任务结束] 新增商品 {crawled_count} 个，新增评论 {comment_count} 条，"
        f"失败 {len(failed_skus)} 个。"
    )


if __name__ == "__main__":
    main()
