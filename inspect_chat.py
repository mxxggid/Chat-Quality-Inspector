"""Offline, agent-only review of exported conversations."""
import argparse
import json
from pathlib import Path

from chat_txt_converter import HEADER_RE, clean_message, extract_records, read_json_file


def review(record, rules):
    text = str(record.get("msgjson_safety") or record.get("msgjson") or "").replace("\r", "")
    headers = list(HEADER_RE.finditer(text))
    messages = []
    for index, header in enumerate(headers):
        if header["speaker"] != record.get("waiter"):
            continue
        end = headers[index + 1].start() if index + 1 < len(headers) else len(text)
        body = clean_message(text[header.end():end])
        if body:
            messages.append((header["time"], body))
    issues = []
    if not messages:
        issues.append("无可识别客服发言")
    else:
        if not any(word in messages[0][1] for word in rules["greetings"]):
            issues.append("首句缺少问候")
        for time, body in messages:
            for word in rules["flags"]:
                if word in body:
                    issues.append(f"{time} 命中「{word}」")
    return {"id": record.get("lsid") or record.get("sessid"),
            "status": "待复核" if issues else "通过", "issues": issues}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--rules", type=Path, default=Path("rules.json"))
    args = parser.parse_args()
    rules = read_json_file(args.rules)
    for item in extract_records(read_json_file(args.input)):
        print(json.dumps(review(item, rules), ensure_ascii=False))
