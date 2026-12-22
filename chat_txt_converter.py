#!/usr/bin/env python3
"""把京东客服接口返回的 JSON 文本转换为可读聊天记录。"""

from __future__ import annotations

import argparse
import csv
import html
import json
import re
import sys
from pathlib import Path
from typing import Any


HEADER_RE = re.compile(
    r"^(?P<speaker>.+?)\s+(?P<date>\d{4}-\d{2}-\d{2})\s+"
    r"(?P<time>\d{2}:\d{2}:\d{2})[ \t]*$",
    re.MULTILINE,
)
EMOTION_RE = re.compile(r"#E-[A-Za-z0-9_-]+")
HTML_TAG_RE = re.compile(r"</?[A-Za-z][^>]*>")
INVALID_FILENAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def read_json_file(path: Path) -> Any:
    raw: str | None = None
    errors: list[str] = []
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            raw = path.read_text(encoding=encoding)
            break
        except UnicodeError as exc:
            errors.append(f"{encoding}: {exc}")

    if raw is None:
        raise ValueError("无法识别文件编码：" + "; ".join(errors))

    raw = raw.strip()
    try:
        # 某些接口会把消息中的换行直接写进 JSON 字符串，strict=False 可兼容。
        return json.loads(raw, strict=False)
    except json.JSONDecodeError as exc:
        # 兼容少数接口把 JSON 包在 callback(...) 中的情况。
        left, right = raw.find("{"), raw.rfind("}")
        if left >= 0 and right > left:
            try:
                return json.loads(raw[left : right + 1], strict=False)
            except json.JSONDecodeError:
                pass
        raise ValueError(
            f"文件不是有效的 JSON 数据（第 {exc.lineno} 行，第 {exc.colno} 列）"
        ) from exc


def extract_records(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        records = payload
    elif isinstance(payload, dict):
        records = payload.get("data", [])
        if isinstance(records, str):
            records = json.loads(records)
    else:
        records = []

    if not isinstance(records, list):
        raise ValueError("没有找到可转换的 data 列表")

    return [item for item in records if isinstance(item, dict)]


def clean_message(text: str, keep_markers: bool = False) -> str:
    text = html.unescape(text.replace("\r\n", "\n").replace("\r", "\n"))
    text = HTML_TAG_RE.sub("", text)
    if not keep_markers:
        text = EMOTION_RE.sub("", text)

    lines = text.splitlines()
    cleaned: list[str] = []
    for line in lines:
        line = line.strip()
        if line.startswith("~"):
            line = line[1:].lstrip()
        cleaned.append(line.rstrip())

    while cleaned and not cleaned[0]:
        cleaned.pop(0)
    while cleaned and not cleaned[-1]:
        cleaned.pop()
    return "\n".join(cleaned)


def speaker_label(speaker: str, record: dict[str, Any]) -> str:
    waiter = str(record.get("waiter") or "")
    customer = str(record.get("customer") or "")
    if speaker == waiter:
        return f"客服（{speaker}）"
    if speaker == customer or speaker.startswith("jd_") or speaker.startswith("jd*"):
        return f"客户（{speaker}）"
    return speaker


def format_chat(record: dict[str, Any], safe: bool, keep_markers: bool) -> str:
    source_field = "msgjson_safety" if safe else "msgjson"
    chat = record.get(source_field) or record.get("msgjson") or record.get(
        "msgjson_safety"
    )
    if not chat:
        return "（本条会话没有聊天正文）"

    normalized_chat = str(chat).replace("\r\n", "\n").replace("\r", "\n").strip()
    matches = list(HEADER_RE.finditer(normalized_chat))
    output: list[str] = []
    for index, match in enumerate(matches):
        body_start = match.end()
        body_end = matches[index + 1].start() if index + 1 < len(matches) else None
        raw_body = normalized_chat[body_start:body_end]
        speaker = speaker_label(match.group("speaker"), record)
        timestamp = f"{match.group('date')} {match.group('time')}"
        body = clean_message(raw_body, keep_markers)
        if not body:
            continue

        indented = "\n".join(f"    {line}" if line else "" for line in body.splitlines())
        output.append(f"[{timestamp}] {speaker}\n{indented}")

    return "\n\n".join(output) if output else "（没有可显示的聊天内容）"


def safe_filename(value: Any, fallback: str) -> str:
    name = INVALID_FILENAME_RE.sub("_", str(value or "")).strip(" ._")
    return (name or fallback)[:80]


def session_document(
    record: dict[str, Any], number: int, safe: bool, keep_markers: bool
) -> str:
    fields = [
        ("会话序号", number),
        ("会话ID", record.get("lsid") or record.get("sessid") or ""),
        ("客服", record.get("waiter") or ""),
        ("客户", record.get("customer") or ""),
        ("开始时间", record.get("sesstime") or ""),
        ("结束时间", record.get("sessendtime") or ""),
        ("咨询类型", record.get("sesstype") or ""),
        ("商品SKU", record.get("skuid") or ""),
        ("商品名称", record.get("skuname") or ""),
        ("满意度", record.get("approve") or ""),
    ]
    metadata = "\n".join(f"{label}：{value}" for label, value in fields if value != "")
    chat = format_chat(record, safe=safe, keep_markers=keep_markers)
    return f"{metadata}\n\n{'=' * 24} 聊天正文 {'=' * 24}\n\n{chat}\n"


def convert(
    input_path: Path,
    output_dir: Path | None = None,
    safe: bool = False,
    keep_markers: bool = False,
) -> tuple[Path, int]:
    payload = read_json_file(input_path)
    records = extract_records(payload)
    if not records:
        raise ValueError("data 中没有找到会话记录")

    output_dir = output_dir or input_path.with_name(f"{input_path.stem}_可读")
    output_dir.mkdir(parents=True, exist_ok=True)

    documents: list[str] = []
    index_rows: list[dict[str, Any]] = []
    for number, record in enumerate(records, 1):
        document = session_document(record, number, safe, keep_markers)
        documents.append(document)

        customer = safe_filename(record.get("customer"), "未知客户")
        start = safe_filename(record.get("sesstime"), "未知时间").replace(" ", "_")
        filename = f"{number:03d}_{start}_{customer}.txt"
        (output_dir / filename).write_text(document, encoding="utf-8-sig")

        index_rows.append(
            {
                "序号": number,
                "文件名": filename,
                "会话ID": record.get("lsid") or record.get("sessid") or "",
                "客服": record.get("waiter") or "",
                "客户": record.get("customer") or "",
                "开始时间": record.get("sesstime") or "",
                "结束时间": record.get("sessendtime") or "",
                "商品SKU": record.get("skuid") or "",
                "商品名称": record.get("skuname") or "",
                "满意度": record.get("approve") or "",
            }
        )

    divider = "\n\n" + "#" * 78 + "\n\n"
    combined = divider.join(documents)
    (output_dir / "聊天记录_全部.txt").write_text(combined, encoding="utf-8-sig")

    with (output_dir / "会话索引.csv").open(
        "w", encoding="utf-8-sig", newline=""
    ) as file:
        writer = csv.DictWriter(file, fieldnames=list(index_rows[0]))
        writer.writeheader()
        writer.writerows(index_rows)

    return output_dir, len(records)


def run_gui() -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox

    root = tk.Tk()
    root.withdraw()
    input_name = filedialog.askopenfilename(
        title="选择接口返回的 数据.txt",
        filetypes=[("文本或 JSON 文件", "*.txt *.json"), ("所有文件", "*.*")],
    )
    if not input_name:
        return 0

    try:
        output_dir, count = convert(Path(input_name))
    except Exception as exc:
        messagebox.showerror("转换失败", str(exc))
        return 1

    messagebox.showinfo(
        "转换完成",
        f"已转换 {count} 段会话。\n\n输出位置：\n{output_dir}",
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="把客服接口 JSON 转为可读聊天记录")
    parser.add_argument("input", nargs="?", type=Path, help="输入的 txt/json 文件")
    parser.add_argument("-o", "--output", type=Path, help="输出目录")
    parser.add_argument(
        "--safe",
        action="store_true",
        help="优先使用已隐藏客户账号的 msgjson_safety 字段",
    )
    parser.add_argument(
        "--keep-markers",
        action="store_true",
        help="保留 #E-s21 等系统表情标记",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    if args.input is None:
        return run_gui()

    try:
        output_dir, count = convert(
            args.input,
            output_dir=args.output,
            safe=args.safe,
            keep_markers=args.keep_markers,
        )
    except Exception as exc:
        print(f"转换失败：{exc}", file=sys.stderr)
        return 1

    print(f"转换完成：{count} 段会话")
    print(f"输出目录：{output_dir.resolve()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
