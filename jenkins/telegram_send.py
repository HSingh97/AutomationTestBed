#!/usr/bin/env python3
"""Deliver a Jenkins Telegram notice. The pipeline passes secrets in the environment."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

TEXT_PATH = Path(".telegram-status.txt")
ID_PATH = Path(".telegram-message-id")
KEYBOARD = {"inline_keyboard": [[{"text": "Status", "callback_data": "status"}]]}


def post(method: str, payload: dict) -> tuple[int, dict]:
    token = os.environ["TG_TOKEN"]
    data = urllib.parse.urlencode(payload).encode()
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/{method}",
        data=data,
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        print(f"Telegram: {method} HTTP {exc.code} {raw[:300]}")
        return exc.code, {}


def send_document(chat_id: str, path: Path, caption: str) -> tuple[int, dict]:
    token = os.environ["TG_TOKEN"]
    boundary = "----tg" + uuid.uuid4().hex
    file_bytes = path.read_bytes()

    def part(name: str, value: bytes, filename: str = "", content_type: str = "") -> bytes:
        head = f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"'
        if filename:
            head += f'; filename="{filename}"'
        head += "\r\n"
        if content_type:
            head += f"Content-Type: {content_type}\r\n"
        head += "\r\n"
        return head.encode() + value + b"\r\n"

    body = b"".join([
        part("chat_id", str(chat_id).encode()),
        part("parse_mode", b"HTML"),
        part("caption", caption[:1024].encode()),
        part("document", file_bytes, filename=path.name, content_type="text/html"),
        f"--{boundary}--\r\n".encode(),
    ])
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{token}/sendDocument",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")
        print(f"Telegram: sendDocument HTTP {exc.code} {raw[:300]}")
        return exc.code, {}


def split_ids(raw: str) -> list[str]:
    return [item.strip() for item in (raw or "").split(",") if item.strip()]


def user_map(raw: str) -> dict[str, str]:
    found = {}
    for item in (raw or "").split(","):
        if "=" not in item:
            continue
        key, value = item.split("=", 1)
        if key.strip() and value.strip():
            found[key.strip()] = value.strip()
    return found


def send_text(chat_id: str, text: str, keyboard: bool) -> tuple[int, dict]:
    payload = {
        "chat_id": chat_id,
        "parse_mode": "HTML",
        "disable_web_page_preview": "true",
        "text": text,
    }
    if keyboard:
        payload["reply_markup"] = json.dumps(KEYBOARD)
    return post("sendMessage", payload)


def main() -> None:
    text = TEXT_PATH.read_text(encoding="utf-8")
    keyboard = os.environ.get("TG_KEYBOARD") == "true"
    edit_id = os.environ.get("TG_EDIT_ID", "").strip()
    if not edit_id and ID_PATH.exists():
        ID_PATH.unlink()
    report = os.environ.get("TG_REPORT", "").strip()
    report_path = Path(report) if report else None
    to_report = os.environ.get("TG_TO_REPORT") == "true"
    to_group = os.environ.get("TG_TO_GROUP") == "true"
    group = os.environ.get("TG_GROUP", "").strip()
    starter = os.environ.get("TG_STARTER", "").strip()
    mapped = user_map(os.environ.get("TG_USER_CHATS", ""))

    if to_report:
        ids = split_ids(os.environ.get("TG_CHATS", ""))
        extra = mapped.get(starter)
        if extra and extra not in ids:
            ids.append(extra)
        for chat_id in ids:
            if report_path and report_path.is_file():
                code, _body = send_document(chat_id, report_path, text)
                if code == 200:
                    print(f"Telegram: sent report to {chat_id}")
                    continue
                print(f"Telegram: report upload failed for {chat_id}, sending text")
            code, _body = send_text(chat_id, text, False)
            if code == 200:
                print(f"Telegram: sent to {chat_id}")
            else:
                print(f"Telegram: failed for {chat_id} (HTTP {code})")

    if to_group and group:
        edited = False
        if edit_id:
            payload = {
                "chat_id": group,
                "message_id": edit_id,
                "parse_mode": "HTML",
                "disable_web_page_preview": "true",
                "text": text,
            }
            if keyboard:
                payload["reply_markup"] = json.dumps(KEYBOARD)
            code, _body = post("editMessageText", payload)
            if code == 200:
                print(f"Telegram: updated {edit_id}")
                edited = True
            else:
                print(f"Telegram: edit failed for {edit_id}, sending a new message")
        if report_path and report_path.is_file():
            code, _body = send_document(group, report_path, text)
            if code == 200:
                print(f"Telegram: sent report to group {group}")
            else:
                print(f"Telegram: report failed for group {group} (HTTP {code})")
            return
        if edited:
            return
        code, body = send_text(group, text, keyboard)
        if code == 200:
            message_id = (body.get("result") or {}).get("message_id")
            if message_id:
                ID_PATH.write_text(str(message_id), encoding="utf-8")
            print(f"Telegram: sent to group {group}")
        else:
            print(f"Telegram: failed for group {group} (HTTP {code})")


if __name__ == "__main__":
    main()
