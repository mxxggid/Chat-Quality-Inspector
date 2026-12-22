#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抽取配置的店铺昨天的 BKF 聊天记录，并写入飞书多维表格。

指定 dry-run 只拉取并生成本地预览，不写飞书：
    python -B bkf_feishu_three_shop_sync.py --dry-run

真正写入飞书前，需要设置环境变量：
    FEISHU_APP_ID
    FEISHU_APP_SECRET

然后运行：
    python -B bkf_feishu_three_shop_sync.py
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


BKF_APP_ID = os.getenv("BKF_APP_ID")
BKF_API_URL = os.getenv("BKF_API_URL")
FEISHU_APP_TOKEN = os.getenv("FEISHU_APP_TOKEN")
FEISHU_TABLE_ID = os.getenv("FEISHU_TABLE_ID")

FIELD_WAITER = "客服ID"
FIELD_ENTRY_DATE = "录入时间"
FIELD_CHAT = "聊天记录"
CMSGNUM_MIN = 12
ROBOT_WAITER_PREFIXES = ("jimi",)

SHOPS = json.loads(os.getenv("BKF_SHOPS", "[]"))

# 不依赖服务器本地时区，固定按中国时间计算“昨天”和飞书日期值。
CHINA_TZ = dt.timezone(dt.timedelta(hours=8), name="Asia/Shanghai")

HEADER_RE = re.compile(
    r"^(?P<speaker>.+?)\s+(?P<date>\d{4}-\d{2}-\d{2})\s+"
    r"(?P<time>\d{2}:\d{2}:\d{2})[ \t]*$",
    re.MULTILINE,
)
HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")
EMOTION_RE = re.compile(r"#E-[A-Za-z0-9_-]+")


def post_json(url: str, payload: dict[str, Any], token: str | None = None) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, data=data, headers=headers, method="POST")
    with urllib.request.urlopen(request, timeout=60) as response:
        text = response.read().decode("utf-8", "replace")
    return json.loads(text, strict=False)


def get_feishu_json(url: str, token: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(request, timeout=60) as response:
        text = response.read().decode("utf-8", "replace")
    return json.loads(text, strict=False)


def get_json(url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=90) as response:
        text = response.read().decode("utf-8", "replace")
    return json.loads(text, strict=False)


def md5_text(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def bkf_sign(app_id: str, timestamp: str, sdate: str, edate: str, slrid: str) -> str:
    return md5_text(app_id + timestamp + sdate + edate + slrid)


def fetch_bkf_records(
    shop: dict[str, Any], sdate: dt.date, edate: dt.date, cmsgnum_min: int
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    sdate_text = sdate.strftime("%Y-%m-%d")
    edate_text = edate.strftime("%Y-%m-%d")
    timestamp = dt.datetime.now(CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    slrid = str(shop["slrid"])
    params = {
        "app_id": BKF_APP_ID,
        "timestamp": timestamp,
        "slrid": slrid,
        "sdate": sdate_text,
        "edate": edate_text,
        "proportion": str(shop["proportion"]),
        "cmsgnum": str(cmsgnum_min),
        "sign": bkf_sign(BKF_APP_ID, timestamp, sdate_text, edate_text, slrid),
    }
    url = BKF_API_URL + "?" + urllib.parse.urlencode(params)
    payload = get_json(url)
    if int(payload.get("retid", -1)) != 0:
        raise RuntimeError(f"BKF 接口失败：{payload.get('retmsg') or payload}")
    records = payload.get("data") or []
    if not isinstance(records, list):
        raise RuntimeError("BKF 返回的 data 不是列表")
    return payload, [item for item in records if isinstance(item, dict)]


def clean_message(text: str) -> str:
    text = html.unescape(text.replace("\r\n", "\n").replace("\r", "\n"))
    text = HTML_TAG_RE.sub("", text)
    text = EMOTION_RE.sub("", text)
    lines = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("~"):
            line = line[1:].lstrip()
        lines.append(line.rstrip())
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def speaker_label(speaker: str, record: dict[str, Any]) -> str:
    waiter = str(record.get("waiter") or "")
    customer = str(record.get("customer") or "")
    if speaker == waiter:
        return f"客服（{speaker}）"
    if speaker == customer or speaker.startswith("jd_") or speaker.startswith("jd*"):
        return f"客户（{speaker}）"
    return speaker


def format_chat(record: dict[str, Any], safe: bool = True) -> str:
    field = "msgjson_safety" if safe else "msgjson"
    source = record.get(field) or record.get("msgjson") or record.get("msgjson_safety") or ""
    text = str(source).replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return "（本条会话没有聊天正文）"

    matches = list(HEADER_RE.finditer(text))
    if not matches:
        return clean_message(text) or "（没有可显示的聊天内容）"

    output: list[str] = []
    for index, match in enumerate(matches):
        body_start = match.end()
        body_end = matches[index + 1].start() if index + 1 < len(matches) else None
        body = clean_message(text[body_start:body_end])
        if not body:
            continue
        speaker = speaker_label(match.group("speaker"), record)
        timestamp = f"{match.group('date')} {match.group('time')}"
        output.append(f"[{timestamp}] {speaker}\n{body}")
    return "\n\n".join(output) if output else "（没有可显示的聊天内容）"


def feishu_date_value(target_date: dt.date, as_text: bool = False) -> int | str:
    if as_text:
        return target_date.strftime("%Y/%m/%d")
    midnight = dt.datetime.combine(target_date, dt.time.min, tzinfo=CHINA_TZ)
    return int(midnight.timestamp() * 1000)


def record_entry_date(record: dict[str, Any], fallback_date: dt.date) -> dt.date:
    for field in ("sesstime", "date_key", "sessendtime"):
        value = str(record.get(field) or "").strip()
        if not value:
            continue
        for fmt, length in (
            ("%Y-%m-%d %H:%M:%S", 19),
            ("%Y-%m-%d", 10),
            ("%Y/%m/%d", 10),
        ):
            try:
                return dt.datetime.strptime(value[:length], fmt).date()
            except ValueError:
                pass
    return fallback_date


def normalize_chat_value(value: Any) -> str:
    if isinstance(value, list):
        return "\n".join(normalize_chat_value(item) for item in value)
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def normalize_date_value(value: Any) -> str:
    if isinstance(value, (int, float)):
        try:
            return dt.datetime.fromtimestamp(value / 1000, CHINA_TZ).strftime("%Y-%m-%d")
        except (OSError, OverflowError, ValueError):
            return str(value)
    text = str(value or "").strip()
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%Y.%m.%d"):
        try:
            return dt.datetime.strptime(text[:10], fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return text


def row_dedupe_key(fields: dict[str, Any]) -> tuple[str, str, str]:
    return (
        str(fields.get(FIELD_WAITER) or "").strip(),
        normalize_date_value(fields.get(FIELD_ENTRY_DATE)),
        normalize_chat_value(fields.get(FIELD_CHAT)),
    )


def make_feishu_rows(records: list[dict[str, Any]], fallback_date: dt.date, date_as_text: bool) -> list[dict[str, Any]]:
    rows = []
    for record in records:
        entry_date = record_entry_date(record, fallback_date)
        rows.append(
            {
                "fields": {
                    FIELD_WAITER: str(record.get("waiter") or ""),
                    FIELD_ENTRY_DATE: feishu_date_value(entry_date, as_text=date_as_text),
                    FIELD_CHAT: format_chat(record, safe=True),
                }
            }
        )
    return rows


def list_existing_keys(token: str, sdate: dt.date, edate: dt.date) -> set[tuple[str, str, str]]:
    base_url = (
        "https://open.feishu.cn/open-apis/bitable/v1/apps/"
        f"{FEISHU_APP_TOKEN}/tables/{FEISHU_TABLE_ID}/records"
    )
    sdate_text = sdate.strftime("%Y-%m-%d")
    edate_text = edate.strftime("%Y-%m-%d")
    keys: set[tuple[str, str, str]] = set()
    page_token = ""
    while True:
        params = {"page_size": "500"}
        if page_token:
            params["page_token"] = page_token
        url = base_url + "?" + urllib.parse.urlencode(params)
        result = get_feishu_json(url, token=token)
        if result.get("code") != 0:
            raise RuntimeError(f"读取飞书已有记录失败：{result}")
        data = result.get("data") or {}
        for item in data.get("items") or []:
            fields = item.get("fields") or {}
            entry_date_text = normalize_date_value(fields.get(FIELD_ENTRY_DATE))
            if sdate_text <= entry_date_text <= edate_text:
                keys.add(row_dedupe_key(fields))
        if not data.get("has_more"):
            break
        page_token = str(data.get("page_token") or "")
        if not page_token:
            break
    return keys


def skip_existing_rows(rows: list[dict[str, Any]], token: str, sdate: dt.date, edate: dt.date) -> tuple[list[dict[str, Any]], int]:
    existing_keys = list_existing_keys(token, sdate, edate)
    output = []
    skipped = 0
    seen_this_run: set[tuple[str, str, str]] = set()
    for row in rows:
        key = row_dedupe_key(row["fields"])
        if key in existing_keys or key in seen_this_run:
            skipped += 1
            continue
        output.append(row)
        seen_this_run.add(key)
    return output, skipped


def is_robot_waiter(record: dict[str, Any]) -> bool:
    waiter = str(record.get("waiter") or "").strip().lower()
    return any(waiter.startswith(prefix) for prefix in ROBOT_WAITER_PREFIXES)


def filter_records(records: list[dict[str, Any]], skip_robot: bool = True) -> tuple[list[dict[str, Any]], dict[str, int]]:
    stats = {"input": len(records), "robot_skipped": 0, "output": 0}
    output = []
    for record in records:
        if skip_robot and is_robot_waiter(record):
            stats["robot_skipped"] += 1
            continue
        output.append(record)
    stats["output"] = len(output)
    return output, stats


def get_tenant_access_token() -> str:
    app_id = os.environ.get("FEISHU_APP_ID")
    app_secret = os.environ.get("FEISHU_APP_SECRET")
    if not app_id or not app_secret:
        raise RuntimeError("缺少 FEISHU_APP_ID / FEISHU_APP_SECRET 环境变量")

    url = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
    payload = {"app_id": app_id, "app_secret": app_secret}
    result = post_json(url, payload)
    if result.get("code") != 0:
        raise RuntimeError(f"获取飞书 tenant_access_token 失败：{result}")
    return str(result["tenant_access_token"])


def batch_create_records(rows: list[dict[str, Any]], batch_size: int = 100) -> int:
    token = get_tenant_access_token()
    url = (
        "https://open.feishu.cn/open-apis/bitable/v1/apps/"
        f"{FEISHU_APP_TOKEN}/tables/{FEISHU_TABLE_ID}/records/batch_create"
    )
    created = 0
    for start in range(0, len(rows), batch_size):
        batch = rows[start : start + batch_size]
        result = post_json(url, {"records": batch}, token=token)
        if result.get("code") != 0:
            raise RuntimeError(f"写入飞书失败：{result}")
        created += len(batch)
        time.sleep(0.2)
    return created


def date_range_label(sdate: dt.date, edate: dt.date) -> str:
    if sdate == edate:
        return f"{sdate:%Y-%m-%d}"
    return f"{sdate:%Y-%m-%d}_至_{edate:%Y-%m-%d}"


def write_preview(output_dir: Path, sdate: dt.date, edate: dt.date, rows: list[dict[str, Any]]) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    label = date_range_label(sdate, edate)
    json_path = output_dir / f"飞书写入预览_{label}.json"
    csv_path = output_dir / f"飞书写入预览_{label}.csv"

    json_path.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8-sig")
    with csv_path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=[FIELD_WAITER, FIELD_ENTRY_DATE, FIELD_CHAT])
        writer.writeheader()
        for row in rows:
            writer.writerow(row["fields"])


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="BKF 三店铺聊天记录同步到飞书多维表格")
    parser.add_argument("--date", help="抽取日期，默认昨天，格式 YYYY-MM-DD")
    parser.add_argument("--sdate", help="开始日期，格式 YYYY-MM-DD；优先级高于 --date")
    parser.add_argument("--edate", help="结束日期，格式 YYYY-MM-DD；优先级高于 --date")
    parser.add_argument("--dry-run", action="store_true", help="只拉取并生成本地预览，不写入飞书")
    parser.add_argument("--date-as-text", action="store_true", help="录入时间按文本写入；默认按飞书日期字段时间戳写入")
    parser.add_argument("--limit", type=int, help="最多写入/预览多少条，用于小批量测试")
    parser.add_argument("--cmsgnum", type=int, default=CMSGNUM_MIN, help="顾客消息数下限，默认 12")
    parser.add_argument("--include-robot", action="store_true", help="包含 jimi 等机器人客服记录；默认跳过")
    parser.add_argument("--force-append", action="store_true", help="不查重，强制追加写入")
    parser.add_argument("--output-dir", default="bkf_sync_output", help="本地预览/原始数据保存目录")
    return parser.parse_args()


def parse_date(value: str) -> dt.date:
    return dt.datetime.strptime(value, "%Y-%m-%d").date()


def main() -> int:
    args = parse_args()
    if not (BKF_APP_ID and BKF_API_URL and BKF_API_URL.startswith("https://") and SHOPS):
        raise SystemExit("请设置 BKF_APP_ID、HTTPS BKF_API_URL 和 BKF_SHOPS")
    if not args.dry_run and not (FEISHU_APP_TOKEN and FEISHU_TABLE_ID):
        raise SystemExit("请设置 FEISHU_APP_TOKEN 和 FEISHU_TABLE_ID")
    yesterday = dt.datetime.now(CHINA_TZ).date() - dt.timedelta(days=1)
    if args.sdate or args.edate:
        sdate = parse_date(args.sdate) if args.sdate else yesterday
        edate = parse_date(args.edate) if args.edate else sdate
    elif args.date:
        sdate = edate = parse_date(args.date)
    else:
        sdate = edate = yesterday
    if edate < sdate:
        raise ValueError("结束日期不能早于开始日期")

    output_dir = Path(args.output_dir)
    raw_dir = output_dir / f"raw_{date_range_label(sdate, edate)}"
    raw_dir.mkdir(parents=True, exist_ok=True)

    all_records: list[dict[str, Any]] = []
    print(f"抽取日期：{date_range_label(sdate, edate)}")
    print(f"顾客消息数下限 cmsgnum：{args.cmsgnum}")
    for shop in SHOPS:
        print(
            f"请求店铺 {shop['shop_name']}（ID={shop['slrid']}，"
            f"比例={shop['proportion']}%，cmsgnum>={args.cmsgnum}）..."
        )
        try:
            payload, records = fetch_bkf_records(shop, sdate, edate, args.cmsgnum)
        except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"  失败：{exc}", file=sys.stderr)
            continue

        raw_path = raw_dir / f"{shop['slrid']}_{shop['shop_name']}.json"
        raw_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8-sig")
        print(
            f"  成功：total_all={payload.get('total_all')}，"
            f"total_data={payload.get('total_data')}，实际记录={len(records)}"
        )
        all_records.extend(records)

    filtered_records, filter_stats = filter_records(all_records, skip_robot=not args.include_robot)
    print(
        f"过滤结果：原始 {filter_stats['input']} 条，"
        f"跳过机器人 {filter_stats['robot_skipped']} 条，"
        f"保留 {filter_stats['output']} 条"
    )

    rows = make_feishu_rows(filtered_records, sdate, date_as_text=args.date_as_text)
    if args.limit is not None:
        rows = rows[: max(args.limit, 0)]
    write_preview(output_dir, sdate, edate, rows)
    print(f"合计待写入：{len(rows)} 条")
    print(f"已生成本地预览：{output_dir.resolve()}")

    if args.dry_run:
        print("dry-run 模式：未写入飞书。")
        return 0

    if not args.force_append:
        token = get_tenant_access_token()
        rows, duplicate_skipped = skip_existing_rows(rows, token, sdate, edate)
        print(f"飞书查重：跳过已存在 {duplicate_skipped} 条，实际待写入 {len(rows)} 条")
        if not rows:
            print("没有需要新增的记录。")
            return 0

    created = batch_create_records(rows)
    print(f"飞书写入完成：{created} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
