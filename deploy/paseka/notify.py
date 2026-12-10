"""Publish one Paseka owner-inbox event about a finished run (RUN_DIR, RUN_STATUS from on_finish_command).

Runs with the Paseka hive interpreter (it imports ``hive.delivery``). Environment:
PASEKA_HIVE_DIR (default ~/.local/share/paseka/hive/current), PASEKA_INBOX_SOCKET (default
/run/user/<uid>/paseka/inbox.sock), PASEKA_INBOX_KEY_FILE (default ~/.local/state/paseka/inbox/producer.key),
NOTIFY_EVENT_PREFIX (default "mastermind"), NOTIFY_SOURCE (default "mastermind-recorder"),
NOTIFY_DRY_RUN=1 prints the event instead of delivering it.
"""
import json
import os
import sys
import time

HOME = os.path.expanduser("~")
TEXT = {
    "sent": "отчёт отправлен в чат",
    "done": "отчёт готов, но в чат не отправлен (live=false или ошибка отправки)",
    "no-link": "в событии календаря нет ссылки Meet, запись не велась",
    "record-failed": "бот не смог войти в созвон или ничего не записал",
    "process-failed": "запись есть, но расшифровка/отчёт упали",
}


def payload(run: str, status: str) -> tuple[str, dict]:
    date = os.path.basename(run.rstrip("/")) or time.strftime("%Y-%m-%d")
    prefix = os.environ.get("NOTIFY_EVENT_PREFIX", "mastermind")
    title = os.environ.get("NOTIFY_TITLE", "Мастермайнд")
    unit = os.environ.get("NOTIFY_UNIT", "mastermind-recorder")
    body = {"source": os.environ.get("NOTIFY_SOURCE", "mastermind-recorder"), "state": status, "run_dir": run,
            "result_line": f"{title} {date}: {TEXT.get(status, status)}. "
                           f"Логи: journalctl --user -u {unit}; папка {run}."}
    for name in ("report.txt", "outbox.txt"):
        p = os.path.join(run, name)
        if os.path.isfile(p):
            with open(p, encoding="utf-8") as f:
                body["report_excerpt"] = f.read()[:3000]
            break
    return f"{prefix}:{date}:{status}", body


def main() -> int:
    run, status = os.environ.get("RUN_DIR", ""), os.environ.get("RUN_STATUS", "unknown")
    event_id, body = payload(run, status)
    if os.environ.get("NOTIFY_DRY_RUN") == "1":
        print("notify: dry run", event_id, json.dumps(body, ensure_ascii=False)[:500])
        return 0
    sys.path.insert(0, os.environ.get("PASEKA_HIVE_DIR", f"{HOME}/.local/share/paseka/hive/current"))
    from hive.delivery import Event, Paseka

    ev = Event("task_result", event_id, json.dumps(body, ensure_ascii=False), time.time())
    try:
        Paseka({"inbox_socket": os.environ.get("PASEKA_INBOX_SOCKET", f"/run/user/{os.getuid()}/paseka/inbox.sock"),
                "inbox_producer_key_file": os.environ.get("PASEKA_INBOX_KEY_FILE",
                                                          f"{HOME}/.local/state/paseka/inbox/producer.key"),
                }).deliver(ev)
    except Exception as e:  # noqa: BLE001
        print("notify: failed", e)
        return 1
    print("notify: published", ev.id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
