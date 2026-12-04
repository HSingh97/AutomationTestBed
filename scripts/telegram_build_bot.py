#!/usr/bin/env python3
"""Answer /status with the Jenkins builds that are still running.

The bot token and Jenkins user come from the environment
(~/.config/senao-telegram/bot.env). This process is the only getUpdates
consumer for the bot.
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

IST = timezone(timedelta(hours=5, minutes=30))
JENKINS_URL = os.environ.get("JENKINS_URL", "http://127.0.0.1:8081").rstrip("/")
JENKINS_USER = os.environ.get("JENKINS_USER", "harman")
TOKEN_FILE = Path(os.environ.get("JENKINS_TOKEN_FILE", str(Path.home() / ".jenkins-api-token")))
STATE_DIR = Path(os.environ.get("TELEGRAM_STATE_DIR", str(Path.home() / ".config" / "senao-telegram")))
OFFSET_PATH = STATE_DIR / "offset"
ALERTS_PATH = STATE_DIR / "alerts.json"
GROUP_CHAT = os.environ.get("TELEGRAM_GROUP_CHAT_ID", "").strip()
NOTIFY_JOBS = {
    "CPU Utilization",
    "Channel Connectivity",
    "Throughput Test - Trex",
}
JOB_ALIASES = {
    "cpu": "CPU Utilization",
    "l2": "CPU Utilization L2",
    "channel": "Channel Connectivity",
    "regression": "Regression",
    "throughput": "Throughput Test - Trex",
    "trex": "Throughput Test - Trex",
    "shaping": "Traffic Shaping",
    "validation": "Automation Test Cases",
    "automation": "Automation Test Cases",
    "suites": "Automation Test Cases",
}


def esc(value: object) -> str:
    return (
        str(value or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


def span(seconds: int) -> str:
    total = max(int(seconds), 0)
    hours, rem = divmod(total, 3600)
    mins = rem // 60
    if hours and mins:
        return f"{hours} h {mins} min"
    if hours:
        return f"{hours} h"
    if total >= 60:
        return f"{mins} min"
    return f"{total} s"


def clock(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, IST).strftime("%H:%M IST")


def jenkins_token() -> str:
    return TOKEN_FILE.read_text(encoding="utf-8").strip()


def http_json(url: str, payload: dict | None = None, auth: bool = False) -> dict:
    data = None
    headers = {}
    if payload is not None:
        data = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if auth:
        import base64

        basic = base64.b64encode(f"{JENKINS_USER}:{jenkins_token()}".encode()).decode()
        headers["Authorization"] = f"Basic {basic}"
    request = urllib.request.Request(url, data=data, headers=headers)
    with urllib.request.urlopen(request, timeout=40) as response:
        return json.load(response)


def telegram(method: str, payload: dict) -> dict:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    return http_json(f"https://api.telegram.org/bot{token}/{method}", payload)


def jenkins_get(path: str) -> dict:
    return http_json(f"{JENKINS_URL}{path}", auth=True)


def job_paths() -> list[str]:
    found: list[str] = []

    def walk(prefix: str) -> None:
        try:
            data = jenkins_get(prefix + "api/json?tree=jobs[name,_class]")
        except Exception:
            return
        for job in data.get("jobs") or []:
            name = urllib.parse.quote(job.get("name") or "")
            path = f"{prefix}job/{name}/"
            if "Folder" in (job.get("_class") or ""):
                walk(path)
            else:
                found.append(path)

    walk("/job/Automation%20Framework/")
    return found


def cause_name(actions: list) -> str:
    for action in actions or []:
        for cause in action.get("causes") or []:
            if cause.get("userName"):
                return str(cause["userName"])
    return ""


def stand_name(actions: list) -> str:
    for action in actions or []:
        for param in action.get("parameters") or []:
            if param.get("name") in {"TARGET_STAND", "Target stand"} and param.get("value"):
                return str(param["value"])
    return ""


def expected_seconds(description: str, estimated_ms: int) -> int:
    match = re.search(r"expected_s=(\d+)", description or "")
    if match and int(match.group(1)) > 0:
        return int(match.group(1))
    if estimated_ms and estimated_ms > 0:
        return int(estimated_ms / 1000)
    return 0


def jenkins_text(path: str) -> str:
    import base64

    basic = base64.b64encode(f"{JENKINS_USER}:{jenkins_token()}".encode()).decode()
    request = urllib.request.Request(f"{JENKINS_URL}{path}")
    request.add_header("Authorization", f"Basic {basic}")
    with urllib.request.urlopen(request, timeout=40) as response:
        return response.read().decode("utf-8", "replace")


def jenkins_script(script: str) -> str:
    import base64

    crumb = jenkins_get("/crumbIssuer/api/json")
    basic = base64.b64encode(f"{JENKINS_USER}:{jenkins_token()}".encode()).decode()
    data = urllib.parse.urlencode({"script": script}).encode()
    request = urllib.request.Request(JENKINS_URL + "/scriptText", data=data)
    request.add_header("Authorization", f"Basic {basic}")
    request.add_header(crumb["crumbRequestField"], crumb["crumb"])
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8", "replace")


def current_stage(path: str) -> str:
    try:
        data = jenkins_get(path + "wfapi/describe")
    except Exception:
        return ""
    stages = data.get("stages") or []
    for stage in reversed(stages):
        if stage.get("status") in {"IN_PROGRESS", "PAUSED_PENDING_INPUT", "FAILED", "ABORTED"}:
            return str(stage.get("name") or "")
    if stages:
        return str(stages[-1].get("name") or "")
    return ""


def cpu_progress(path: str) -> str:
    try:
        text = jenkins_text(path + "consoleText")
    except Exception:
        return ""
    tail = "\n".join(text.splitlines()[-400:])
    order = re.findall(r"\[cpu\] order: (.+)", tail)
    titles = [item.strip() for item in order[-1].split(",") if item.strip()] if order else []
    runs = re.findall(r"\[cpu\] REG_04 scenario (\d+) (.+?) for (\d+)s", tail)
    if not runs:
        return ""
    scenario, title, duration_s = runs[-1]
    index = next((i + 1 for i, item in enumerate(titles) if item.startswith(scenario + " ")), len(runs))
    total = len(titles) or max(len({item[0] for item in runs}), 1)
    samples = re.findall(r"^\s*t=(\d+)s cpu=", tail, re.M)
    captured = int(samples[-1]) if samples else 0
    duration = max(int(duration_s), 1)
    if captured:
        return (
            f"Case {index} of {total}, {title.strip()}, "
            f"{captured // 60} of {max(duration // 60, 1)} min"
        )
    if "waiting" in tail.lower():
        return f"Case {index} of {total}, {title.strip()}, waiting for traffic"
    return f"Case {index} of {total}, {title.strip()}"


def describe_build(path: str, build: dict) -> list[str]:
    now = time.time()
    started = float(build.get("timestamp") or 0) / 1000.0
    elapsed = int(now - started) if started else 0
    expected = expected_seconds(build.get("description") or "", int(build.get("estimatedDuration") or 0))
    who = cause_name(build.get("actions") or [])
    stand = stand_name(build.get("actions") or [])
    meta = " · ".join(part for part in (who, stand) if part)
    lines = [f"▶️ <b>{esc(build.get('fullDisplayName') or 'Build')}</b>"]
    if meta:
        lines.append(esc(meta))
    stage = current_stage(path + "lastBuild/")
    progress = cpu_progress(path + "lastBuild/")
    if stage and progress:
        lines.append(f"{esc(stage)} · {esc(progress)}")
    elif stage:
        lines.append(esc(stage))
    elif progress:
        lines.append(esc(progress))
    lines.append(f"Elapsed {span(elapsed)}")
    if expected:
        finish = started + expected if started else now + max(expected - elapsed, 0)
        if elapsed <= expected:
            lines.append(f"Left about {span(expected - elapsed)}")
            lines.append(f"Finish around {clock(finish)}")
        else:
            lines.append(f"Past the estimate by {span(elapsed - expected)}")
    else:
        lines.append("Finish time is not estimated yet")
    url = build.get("url") or ""
    if url:
        lines.append(f'<a href="{esc(url)}">Open build</a>')
    return lines


def queue_items() -> list[dict]:
    try:
        queue = jenkins_get("/queue/api/json?tree=items[id,task[name,url],why,actions[causes[userName]]]")
    except Exception:
        return []
    items = []
    for item in queue.get("items") or []:
        task_url = str((item.get("task") or {}).get("url") or "")
        if "Automation%20Framework" not in task_url and "Automation Framework" not in task_url:
            continue
        items.append(item)
    return items


def running_builds() -> list[tuple[str, dict]]:
    found = []
    for path in job_paths():
        try:
            build = jenkins_get(
                path
                + "lastBuild/api/json?tree=building,timestamp,estimatedDuration,"
                "description,fullDisplayName,url,result,duration,"
                "actions[causes[userName],parameters[name,value]]"
            )
        except Exception:
            continue
        if build.get("building"):
            found.append((path, build))
    return found


def running_lines() -> list[str]:
    lines: list[str] = []
    for path, build in running_builds():
        lines.extend(describe_build(path, build))
        lines.append("")
    for item in queue_items():
        task = (item.get("task") or {}).get("name") or "Queued job"
        who = cause_name(item.get("actions") or [])
        lines.append(f"⏳ <b>{esc(task)}</b>")
        lines.append(esc(who) if who else "Queued")
        why = item.get("why") or ""
        if why:
            lines.append(esc(why))
        lines.append("")
    return lines


def status_html() -> str:
    lines = running_lines()
    if not lines:
        return "<b>Running builds</b>\n\nNothing is running."
    return "<b>Running builds</b>\n\n" + "\n".join(lines).strip()


def queue_html() -> str:
    items = queue_items()
    if not items:
        return "<b>Queue</b>\n\nNothing is waiting."
    lines = ["<b>Queue</b>", ""]
    for item in items:
        task = (item.get("task") or {}).get("name") or "Queued job"
        who = cause_name(item.get("actions") or [])
        lines.append(f"⏳ <b>{esc(task)}</b>")
        if who:
            lines.append(esc(who))
        why = item.get("why") or "Waiting"
        lines.append(esc(why))
        lines.append("")
    return "\n".join(lines).strip()


def stands_html() -> str:
    try:
        data = jenkins_get(
            "/computer/api/json?tree=computer[displayName,offline,idle,assignedLabels[name]]"
        )
    except Exception as exc:
        return f"<b>Stands</b>\n\nCould not read Jenkins agents: {esc(exc)}"
    lines = ["<b>Stands</b>", ""]
    shown = 0
    for node in data.get("computer") or []:
        labels = [item.get("name") or "" for item in node.get("assignedLabels") or []]
        name = node.get("displayName") or ""
        if name in {"Built-In Node", "master", "built-in"} and not any(label.startswith("test-") for label in labels):
            continue
        if node.get("offline"):
            state = "offline"
        elif node.get("idle"):
            state = "free"
        else:
            state = "busy"
        label = next((item for item in labels if item.startswith("test-")), name)
        lines.append(f"<b>{esc(label)}</b> · {state}")
        shown += 1
    if not shown:
        return "<b>Stands</b>\n\nNo lab agents are configured."
    return "\n".join(lines)


def mark_for(result: str) -> str:
    if result == "SUCCESS":
        return "✅"
    if result in {"FAILURE", "UNSTABLE", "ABORTED"}:
        return "❌"
    return "▶️"


def find_job(query: str) -> tuple[str, str] | None:
    jobs: list[tuple[str, str]] = []
    for path in job_paths():
        try:
            data = jenkins_get(path + "api/json?tree=name")
        except Exception:
            continue
        name = data.get("name") or ""
        if name:
            jobs.append((path, name))
    wanted = JOB_ALIASES.get(query.lower(), "")
    if wanted:
        for path, name in jobs:
            if name.lower() == wanted.lower():
                return path, name
    for path, name in jobs:
        if name.lower() == query.lower():
            return path, name
    matches = [(path, name) for path, name in jobs if query.lower() in name.lower()]
    if len(matches) == 1:
        return matches[0]
    return None


def firmware_of(path: str, description: str) -> str:
    match = re.search(r"fw=([0-9.]+)", description or "")
    if match:
        return match.group(1)
    try:
        data = jenkins_get(path + "lastCompletedBuild/api/json?tree=artifacts[fileName,relativePath]")
    except Exception:
        return ""
    for artifact in data.get("artifacts") or []:
        name = artifact.get("fileName") or ""
        relative = artifact.get("relativePath") or ""
        if not name.endswith(".html") or "Report" not in name:
            continue
        try:
            html = jenkins_text(path + "lastCompletedBuild/artifact/" + relative)
        except Exception:
            continue
        found = re.search(r"BTS FW ([^<]+)", html)
        if found:
            return found.group(1).strip()
    return ""


def last_card(path: str) -> str:
    try:
        build = jenkins_get(
            path
            + "lastCompletedBuild/api/json?tree=number,result,duration,fullDisplayName,"
            "url,description,actions[causes[userName],parameters[name,value]]"
        )
    except Exception:
        return "No finished build yet."
    result = build.get("result") or "UNKNOWN"
    took = span(int((build.get("duration") or 0) / 1000))
    who = cause_name(build.get("actions") or [])
    stand = stand_name(build.get("actions") or [])
    firmware = firmware_of(path, build.get("description") or "")
    lines = [
        f"{mark_for(result)} <b>{esc(build.get('fullDisplayName') or 'Build')}</b>",
        f"<code>{esc(result)}</code> · took {took}",
    ]
    meta = " · ".join(part for part in (who, stand) if part)
    if meta:
        lines.append(esc(meta))
    if firmware:
        lines.append(f"Firmware {esc(firmware)}")
    url = build.get("url") or ""
    if url:
        lines.append(f'<a href="{esc(url)}">Open build</a>')
    return "\n".join(lines)


def last_html(query: str) -> str:
    if query:
        found = find_job(query)
        if not found:
            names = ", ".join(sorted(set(JOB_ALIASES)))
            return f"No job matches <b>{esc(query)}</b>.\nTry {esc(names)}."
        return last_card(found[0])
    lines = ["<b>Latest finished</b>", ""]
    for path in job_paths():
        try:
            build = jenkins_get(
                path + "lastCompletedBuild/api/json?tree=result,duration,fullDisplayName"
            )
        except Exception:
            continue
        result = build.get("result") or "UNKNOWN"
        took = span(int((build.get("duration") or 0) / 1000))
        lines.append(f"{mark_for(result)} {esc(build.get('fullDisplayName') or 'Build')} · {took}")
    if len(lines) == 2:
        return "<b>Latest finished</b>\n\nNo finished builds yet."
    return "\n".join(lines)


def help_html() -> str:
    return "\n".join([
        "<b>Commands</b>",
        "",
        "/status — running builds, the stage, elapsed time, and time left",
        "/last — latest result of every job",
        "/last cpu — one job. Also l2, shaping, throughput, channel, regression, validation",
        "/queue — what is waiting, and why",
        "/stands — which agent is free, busy, or offline",
        "/link mahesh — send that Jenkins user's HTML report to this private chat",
    ])


def load_alerts() -> dict:
    if not ALERTS_PATH.is_file():
        return {"overrun": [], "offline": []}
    try:
        data = json.loads(ALERTS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"overrun": [], "offline": []}
    data.setdefault("overrun", [])
    data.setdefault("offline", [])
    return data


def save_alerts(data: dict) -> None:
    ALERTS_PATH.write_text(json.dumps(data), encoding="utf-8")


def notifies(name: str) -> bool:
    text = name or ""
    if "»" in text:
        text = text.split("»")[-1]
    return text.split("#")[0].strip() in NOTIFY_JOBS


def notify_group(text: str) -> None:
    if not GROUP_CHAT:
        return
    telegram("sendMessage", {
        "chat_id": GROUP_CHAT,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "text": text,
    })


def watch_alerts() -> None:
    alerts = load_alerts()
    changed = False
    now = time.time()
    for _path, build in running_builds():
        url = build.get("url") or build.get("fullDisplayName") or ""
        expected = expected_seconds(build.get("description") or "", int(build.get("estimatedDuration") or 0))
        started = float(build.get("timestamp") or 0) / 1000.0
        if not notifies(build.get("fullDisplayName") or ""):
            continue
        if not url or not expected or not started or url in alerts["overrun"]:
            continue
        elapsed = int(now - started)
        if elapsed <= expected:
            continue
        notify_group(
            "\n".join([
                f"⏱ <b>{esc(build.get('fullDisplayName') or 'Build')}</b> is past its estimate",
                f"Elapsed {span(elapsed)}",
                f"Estimate was {span(expected)}",
                f'<a href="{esc(build.get("url") or "")}">Open build</a>' if build.get("url") else "",
            ]).strip()
        )
        alerts["overrun"].append(url)
        changed = True
    for item in queue_items():
        item_id = str(item.get("id") or "")
        why = item.get("why") or ""
        if not item_id or item_id in alerts["offline"] or "offline" not in why.lower():
            continue
        task = (item.get("task") or {}).get("name") or "A build"
        if not notifies(task):
            continue
        notify_group(f"⏸ <b>{esc(task)}</b> is waiting\n{esc(why)}")
        alerts["offline"].append(item_id)
        changed = True
    if changed:
        save_alerts(alerts)


def read_user_chats() -> dict[str, str]:
    script = """
import com.cloudbees.plugins.credentials.domains.Domain
import com.cloudbees.plugins.credentials.SystemCredentialsProvider
def store = SystemCredentialsProvider.getInstance().getStore()
def cred = store.getCredentials(Domain.global()).find { it.id == 'telegram-user-chats' }
println cred == null ? '' : cred.secret.getPlainText()
"""
    raw = jenkins_script(script)
    found = {}
    for line in raw.splitlines():
        if "=" not in line or " " in line.strip().split("=", 1)[0]:
            continue
        for item in line.strip().split(","):
            if "=" not in item:
                continue
            key, value = item.split("=", 1)
            if key.strip() and value.strip().lstrip("-").isdigit():
                found[key.strip()] = value.strip()
    return found


def write_user_chats(chats: dict[str, str]) -> None:
    raw = ",".join(f"{key}={value}" for key, value in sorted(chats.items()))
    script = f"""
import com.cloudbees.plugins.credentials.CredentialsScope
import com.cloudbees.plugins.credentials.domains.Domain
import com.cloudbees.plugins.credentials.SystemCredentialsProvider
import org.jenkinsci.plugins.plaincredentials.impl.StringCredentialsImpl
import hudson.util.Secret
def store = SystemCredentialsProvider.getInstance().getStore()
def domain = Domain.global()
def id = 'telegram-user-chats'
store.getCredentials(domain).findAll {{ it.id == id }}.each {{ store.removeCredentials(domain, it) }}
store.addCredentials(domain, new StringCredentialsImpl(
    CredentialsScope.GLOBAL, id, 'Jenkins user id to Telegram chat',
    Secret.fromString({json.dumps(raw)})
))
println 'stored'
"""
    jenkins_script(script)


def link_user(jenkins_id: str, chat_id: int) -> str:
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,40}", jenkins_id):
        return "Send /link and the Jenkins user id, for example /link mahesh."
    chats = read_user_chats()
    chats[jenkins_id] = str(chat_id)
    write_user_chats(chats)
    return f"HTML reports for builds started by <b>{esc(jenkins_id)}</b> will come to this chat."


def mention(user: dict) -> str:
    name = user.get("first_name") or "there"
    username = user.get("username")
    user_id = user.get("id")
    if username:
        return f"@{username}"
    if user_id:
        return f'<a href="tg://user?id={user_id}">{esc(name)}</a>'
    return esc(name)


def address(chat: dict, user: dict, body: str) -> str:
    if (chat or {}).get("type") in {"group", "supergroup"}:
        return f"Hi {mention(user or {})},\n\n{body}"
    return body


def reply(chat_id: int, text: str) -> None:
    telegram("sendMessage", {
        "chat_id": chat_id,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "text": text[:4000],
    })


def command_of(text: str) -> str:
    token = (text or "").strip().split()
    if not token:
        return ""
    return token[0].split("@", 1)[0].lower()


def handle(message: dict) -> None:
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is None:
        return
    parts = (message.get("text") or "").strip().split()
    command = command_of(message.get("text") or "")
    body = ""
    if command == "/status":
        body = status_html()
    elif command == "/queue":
        body = queue_html()
    elif command == "/stands":
        body = stands_html()
    elif command == "/last":
        body = last_html(parts[1] if len(parts) > 1 else "")
    elif command == "/help":
        body = help_html()
    elif command == "/link":
        if chat.get("type") != "private":
            body = "Send /link in a private chat with the bot."
        else:
            argument = parts[1] if len(parts) > 1 else ""
            body = link_user(argument, int(chat_id))
    elif command == "/start":
        body = help_html()
    if body:
        reply(chat_id, address(chat, message.get("from") or {}, body))


def handle_callback(query: dict) -> None:
    query_id = query.get("id")
    if query_id:
        try:
            telegram("answerCallbackQuery", {"callback_query_id": query_id})
        except Exception as exc:
            print(f"callback answer failed: {exc}", flush=True)
    if (query.get("data") or "") != "status":
        return
    message = query.get("message") or {}
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    if chat_id is not None:
        reply(int(chat_id), address(chat, query.get("from") or {}, status_html()))


def register_commands() -> None:
    telegram("setMyCommands", {"commands": [
        {"command": "status", "description": "Running builds, stage, elapsed time, and time left"},
        {"command": "last", "description": "Latest finished build, or /last cpu"},
        {"command": "queue", "description": "Builds waiting, and why"},
        {"command": "stands", "description": "Which lab agent is free, busy, or offline"},
        {"command": "help", "description": "List the commands"},
        {"command": "link", "description": "Send your HTML reports to this private chat"},
    ]})


def poll() -> None:
    offset = 0
    if OFFSET_PATH.is_file():
        try:
            offset = int(OFFSET_PATH.read_text().strip() or "0")
        except ValueError:
            offset = 0
    while True:
        try:
            payload = {"timeout": 30}
            if offset:
                payload["offset"] = offset
            updates = telegram("getUpdates", payload)
        except Exception as exc:
            print(f"poll failed: {exc}", flush=True)
            time.sleep(5)
            continue
        try:
            watch_alerts()
        except Exception as exc:
            print(f"alert check failed: {exc}", flush=True)
        for item in updates.get("result") or []:
            offset = int(item.get("update_id") or offset) + 1
            callback = item.get("callback_query")
            message = item.get("message") or item.get("edited_message")
            try:
                if callback:
                    handle_callback(callback)
                elif message:
                    handle(message)
            except Exception as exc:
                print(f"handle failed: {exc}", flush=True)
        OFFSET_PATH.write_text(str(offset))


def main() -> None:
    import sys

    if "--once" in sys.argv:
        print(status_html())
        return
    register_commands()
    print("listening for /status", flush=True)
    poll()


if __name__ == "__main__":
    main()
