#!/usr/bin/env python3
"""Fetch important WeChat accounts from AlphaPai and archive articles by 7-day week."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = PROJECT_ROOT / ".agents" / "skills" / "alphapai-research"
sys.path.insert(0, str(SKILL_DIR / "scripts"))

from alphapai_base import AlphaPaiClient, load_config  # noqa: E402
from cmd_social import article_list  # noqa: E402


IMPORTANT_ACCOUNTS = [
    "华泰证券固收研究",
    "固收彬法",
    "郁言债市",
    "郁见投资",
    "睿哲固收研究",
    "覃汉研究笔记",
    "申万宏源固收研究",
    "冠南固收视野",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", required=True, type=date.fromisoformat)
    parser.add_argument("--end", required=True, type=date.fromisoformat)
    parser.add_argument("--output", required=True, type=Path)
    return parser.parse_args()


def safe_name(value: str, limit: int = 100) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")
    value = re.sub(r"\s+", " ", value)
    return (value[:limit].rstrip() or "untitled")


def body_to_markdown(content: str) -> str:
    if not content:
        return ""
    if not re.search(r"<[^>]+>", content):
        return content.strip()
    try:
        result = subprocess.run(
            ["pandoc", "--from=html", "--to=gfm", "--wrap=none"],
            input=content,
            text=True,
            encoding="utf-8",
            capture_output=True,
            check=True,
        )
        return result.stdout.strip()
    except (FileNotFoundError, subprocess.CalledProcessError):
        text = re.sub(r"<[^>]+>", " ", content)
        return re.sub(r"\s+", " ", html.unescape(text)).strip()


def week_number(published: date, start: date) -> int:
    return ((published - start).days // 7) + 1


def article_key(row: dict[str, Any]) -> str:
    account = str(row.get("accountName") or "")
    url = str(row.get("originUrl") or row.get("url") or "").strip()
    if url:
        return f"{account}|{url.split('#', 1)[0]}"
    return f"{account}|{row.get('publishDate') or ''}|{row.get('title') or ''}"


def fetch_account(
    client: AlphaPaiClient, account: str, start: date, end: date
) -> tuple[list[dict[str, Any]], int]:
    articles: list[dict[str, Any]] = []
    page_num = 1
    total_pages = 1
    while page_num <= total_pages:
        response = article_list(
            client,
            page_num=page_num,
            page_size=100,
            start_date=start.isoformat(),
            end_date=end.isoformat(),
            source_name=account,
            exclude_content=False,
        )
        if response.get("code") != 200000:
            raise RuntimeError(
                f"{account} page {page_num}: {response.get('message') or response.get('msg')}"
            )
        page = response.get("data") or {}
        total_pages = max(int(page.get("totalPageNum") or 1), 1)
        for item in page.get("data") or []:
            if item.get("accountName") == account:
                articles.append(item)
        page_num += 1
    return articles, total_pages


def main() -> None:
    args = parse_args()
    if args.end < args.start:
        raise SystemExit("end must not be earlier than start")
    if (args.end - args.start).days != 41:
        raise SystemExit("this exporter requires an exact rolling 42-day range")
    if args.output.exists():
        raise SystemExit(f"output already exists: {args.output}")

    config = load_config(SKILL_DIR / "config.json")
    client = AlphaPaiClient(config)
    args.output.mkdir(parents=True)

    unique: dict[str, dict[str, Any]] = {}
    pages_by_account: dict[str, int] = {}
    raw_counts: Counter[str] = Counter()
    for account in IMPORTANT_ACCOUNTS:
        rows, pages = fetch_account(client, account, args.start, args.end)
        pages_by_account[account] = pages
        raw_counts[account] = len(rows)
        for row in rows:
            unique[article_key(row)] = row

    weekly_counts: dict[int, Counter[str]] = defaultdict(Counter)
    missing_content: list[str] = []
    invalid_rows: list[str] = []
    exported = 0

    for key, row in sorted(
        unique.items(),
        key=lambda pair: (pair[1].get("publishDate") or "", pair[1].get("accountName") or ""),
    ):
        account = str(row.get("accountName") or "")
        published_raw = str(row.get("publishDate") or "")
        try:
            published = datetime.strptime(published_raw, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            invalid_rows.append(f"{account}: invalid publishDate {published_raw!r}")
            continue
        if not (args.start <= published.date() <= args.end):
            invalid_rows.append(f"{account}: out of range {published_raw}")
            continue

        week = week_number(published.date(), args.start)
        week_start = args.start + timedelta(days=(week - 1) * 7)
        week_end = min(week_start + timedelta(days=6), args.end)
        week_dir = args.output / f"week-{week:02d}_{week_start.isoformat()}_to_{week_end.isoformat()}"
        account_dir = week_dir / safe_name(account)
        account_dir.mkdir(parents=True, exist_ok=True)

        title = str(row.get("title") or "无标题")
        short_id = hashlib.sha1(key.encode("utf-8")).hexdigest()[:8]
        filename = f"{published:%Y%m%d-%H%M%S}_{safe_name(title)}_{short_id}.md"
        article_url = str(row.get("originUrl") or row.get("url") or "")
        body = body_to_markdown(str(row.get("content") or ""))
        if not body:
            missing_content.append(f"{account} | {published_raw} | {title}")
            body = "_AlphaPai 文章主列表未返回正文。_"

        document = (
            f"# {title}\n\n"
            f"- 公众号：{account}\n"
            f"- 发布时间：{published_raw}\n"
            f"- 原文链接：<{article_url}>\n"
            f"- 数据来源：Alpha派 OpenPai 社媒文章主列表\n"
            f"- 查询参数：excludeContent=false\n"
            f"- 抓取区间：{args.start.isoformat()} 至 {args.end.isoformat()}\n"
            f"- 周次：第 {week} 周（{week_start.isoformat()} 至 {week_end.isoformat()}）\n"
            f"- 导出日期：{date.today().isoformat()}\n\n"
            f"---\n\n{body}\n"
        )
        (account_dir / filename).write_text(document, encoding="utf-8")
        weekly_counts[week][account] += 1
        exported += 1

    index_lines = [
        "# 8 个重要公众号过去 6 周文章归档",
        "",
        f"- 抓取区间：{args.start.isoformat()} 至 {args.end.isoformat()}（滚动 42 天）",
        "- 分类口径：从开始日期起，每 7 天为一周，共 6 周",
        "- 数据来源：Alpha派 OpenPai 社媒文章主列表",
        "- 查询规则：`excludeContent=false`；按 `totalPageNum` 读取全部分页；按 `accountName` 精确匹配",
        f"- API 原始记录：{sum(raw_counts.values())} 条",
        f"- 去重后导出文章：{exported} 篇",
        f"- 重复记录：{sum(raw_counts.values()) - exported} 条",
        f"- 正文缺失：{len(missing_content)} 篇",
        f"- 无效记录：{len(invalid_rows)} 条",
        "",
        "## 按周统计",
        "",
        "| 周次 | 日期范围 | " + " | ".join(IMPORTANT_ACCOUNTS) + " | 合计 |",
        "| --- | --- | " + " | ".join(["---:"] * len(IMPORTANT_ACCOUNTS)) + " | ---: |",
    ]
    for week in range(1, 7):
        week_start = args.start + timedelta(days=(week - 1) * 7)
        week_end = min(week_start + timedelta(days=6), args.end)
        counts = weekly_counts[week]
        values = [counts[account] for account in IMPORTANT_ACCOUNTS]
        index_lines.append(
            f"| 第 {week} 周 | {week_start.isoformat()} 至 {week_end.isoformat()} | "
            + " | ".join(map(str, values))
            + f" | {sum(values)} |"
        )

    index_lines.extend(
        [
            "",
            "## 按公众号统计",
            "",
            "| 公众号 | API 原始记录 | 去重后文章 | 请求页数 |",
            "| --- | ---: | ---: | ---: |",
        ]
    )
    for account in IMPORTANT_ACCOUNTS:
        unique_count = sum(counts[account] for counts in weekly_counts.values())
        index_lines.append(
            f"| {account} | {raw_counts[account]} | {unique_count} | {pages_by_account[account]} |"
        )

    if missing_content:
        index_lines.extend(["", "## 正文缺失", "", *[f"- {item}" for item in missing_content]])
    if invalid_rows:
        index_lines.extend(["", "## 无效记录", "", *[f"- {item}" for item in invalid_rows]])

    (args.output / "README.md").write_text("\n".join(index_lines) + "\n", encoding="utf-8")
    manifest = {
        "startDate": args.start.isoformat(),
        "endDate": args.end.isoformat(),
        "excludeContent": False,
        "accounts": IMPORTANT_ACCOUNTS,
        "pagesByAccount": pages_by_account,
        "rawRecordCount": sum(raw_counts.values()),
        "articleCount": exported,
        "duplicateRecordCount": sum(raw_counts.values()) - exported,
        "missingContentCount": len(missing_content),
        "invalidRecordCount": len(invalid_rows),
    }
    (args.output / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
