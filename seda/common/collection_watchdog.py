"""Detached collection-step observer. Only activity and final status cross the pipe."""

import json
import mmap
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Thread
import time
import uuid


class Watchdog:
    def __init__(self, process, heartbeat):
        self.process = process
        self.heartbeat = heartbeat
        self.last_pulse = 0.0

    @classmethod
    def start(cls, retailer, scope, product, stage):
        if (os.name != "nt" or retailer != "casas_bahia" or scope != "ALL"
                or os.getenv("SEDA_CASAS_ALL_WATCHDOG") != "1"):
            return None
        heartbeat = None
        try:
            name = "seda_watch_" + uuid.uuid4().hex
            heartbeat = mmap.mmap(-1, 1, tagname=name)
            process = subprocess.Popen(
                [sys.executable, "-m", __name__, product, stage, name],
                cwd=Path(__file__).resolve().parents[2], stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, bufsize=0,
                close_fds=True, creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP,
            )
            return cls(process, heartbeat)
        except Exception:
            if heartbeat is not None:
                heartbeat.close()
            return None

    def write(self, event, value=""):
        try:
            packet = (json.dumps([event, value], ensure_ascii=True) + "\n").encode("ascii")
            return self.process.stdin.write(packet) == len(packet)
        except (OSError, ValueError):
            return False

    def activity(self):
        now = time.monotonic()
        if now - self.last_pulse >= 10:
            self.last_pulse = now
            # Local memory only. A slow or suspended observer cannot block live logging.
            self.heartbeat[0] = (self.heartbeat[0] + 1) % 256

    def close(self):
        try:
            self.process.stdin.close()
        except OSError:
            pass
        self.heartbeat.close()


def observe(stream, product, stage, timeout, notify, heartbeat):
    events = Queue()

    def read_events():
        try:
            for line in stream:
                events.put(json.loads(line))
        finally:
            events.put(("eof", ""))

    Thread(target=read_events, daemon=True).start()
    delayed = False
    last_activity = time.monotonic()
    pulse = heartbeat[0]
    while True:
        try:
            event, value = events.get(timeout=min(5, timeout))
        except Empty:
            now = time.monotonic()
            current = heartbeat[0]
            if current != pulse:
                pulse = current
                last_activity = now
                delayed = False
            elif not delayed and now - last_activity >= timeout:
                notify(product, stage, "진행 지연", f"{timeout / 60:g}분간 새 수집 로그 없음")
                delayed = True
            continue
        if event == "progress":
            stage = value
            last_activity = time.monotonic()
            delayed = False
        elif event == "done":
            return
        elif event == "stop":
            stage, reason = value
            notify(product, stage, "수집 중단", reason)
            return
        elif event == "eof":
            notify(product, stage, "수집 중단", "수집 제어 프로세스 종료 · 단계 완료 기록 없음")
            return


def main():
    from seda.common.telegram_alerts import send_collection_notice

    def notify(product, stage, title, reason):
        def log(message):
            log_path = os.getenv("SEDA_RUN_LOG_FILE")
            if log_path:
                with open(log_path, "a", encoding="utf-8") as handle:
                    handle.write(f"{message} watchdog {product} {stage} {title}\n")

        send_collection_notice("ALL", "casas_bahia", product, stage, reason, log, title)

    try:
        minutes = max(1, int(os.getenv("SEDA_WATCHDOG_IDLE_MINUTES", "30")))
    except ValueError:
        minutes = 30
    with mmap.mmap(-1, 1, tagname=sys.argv[3]) as heartbeat:
        observe(sys.stdin.buffer, sys.argv[1], sys.argv[2], minutes * 60, notify, heartbeat)


if __name__ == "__main__":
    main()
