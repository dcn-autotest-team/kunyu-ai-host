"""Agenda-driven meeting host brain: transcript in, host lines out."""
import os
import queue
import threading
import time
from datetime import datetime
from pathlib import Path

import requests
from openai import OpenAI

from utils.logger import logger

SERVER = os.getenv("HOST_SERVER_URL", "http://127.0.0.1:8010")
LLM_BASE = os.getenv("MAGPIE_BASE_URL", "http://127.0.0.1:3425/v1")
LLM_MODEL = os.getenv("HOST_LLM_MODEL", "npu/deepseek-v41-flash-1017-w4a8")
TTS_VOICE = os.getenv("HOST_TTS_VOICE", "zh_female_lingling_uranus_bigtts")
MINUTES_DIR = Path(os.getenv("HOST_MINUTES_DIR", "meeting_host/minutes"))

DEFAULT_AGENDA = [
    {"title": "开场与议程说明", "minutes": 2},
    {"title": "项目进展同步", "minutes": 5},
    {"title": "风险确认", "minutes": 5},
    {"title": "下一步排期", "minutes": 3},
    {"title": "收尾", "minutes": 2},
]


def _agenda_from(value):
    if isinstance(value, list) and value:
        items = []
        for item in value:
            if isinstance(item, dict):
                title = str(item.get("title") or "").strip()
                minutes = int(item.get("minutes") or 5)
            else:
                title = str(item).strip()
                minutes = 5
            if title:
                items.append({"title": title, "minutes": max(1, minutes), "status": "pending"})
        if items:
            return items
    if isinstance(value, str) and value.strip():
        items = []
        for line in value.splitlines():
            if not line.strip():
                continue
            parts = line.split("|")
            title = parts[0].strip()
            minutes = int(parts[1]) if len(parts) > 1 and parts[1].strip().isdigit() else 5
            items.append({"title": title, "minutes": max(1, minutes), "status": "pending"})
        if items:
            return items
    return [dict(item, status="pending") for item in DEFAULT_AGENDA]


class MeetingHost:
    def __init__(self, sessionid, agenda=None):
        self.sessionid = sessionid
        self.agenda = _agenda_from(agenda)
        self.state = "idle"
        self.current = 0
        self.transcript = []
        self.host_log = []
        self.partial = ""
        self.last_voice_at = time.time()
        self.last_host_at = 0.0
        self.last_prompt_at = 0.0
        self.prompt_count = 0   # 本轮议程已提示次数
        self.item_started_at = None
        self.started_at = None
        self.closed_at = None
        self.minutes_path = ""
        self.error = None
        self._speaking = False
        self._speaking_until = 0.0
        self._closing = False
        self._lock = threading.Lock()
        self._say_queue = queue.Queue()
        self._worker = threading.Thread(target=self._say_worker, name="host-say", daemon=True)
        self._worker.start()
        self._monitor = None

    # ── lifecycle ─────────────────────────────────────────────
    def start(self):
        self.started_at = time.time()
        self.item_started_at = self.started_at
        self.state = "discussing"
        self.agenda[0]["status"] = "active"
        titles = "、".join(a["title"] for a in self.agenda)
        opening = (
            f"各位好，我是本次会议的 AI 主持鲲语。今天有{len(self.agenda)}项议程：{titles}。"
            f"现在开始第一项：{self.agenda[0]['title']}，预计{self.agenda[0]['minutes']}分钟。"
        )
        self.speak(opening, kind="opening")
        self._monitor = threading.Thread(target=self._monitor_loop, name="host-monitor", daemon=True)
        self._monitor.start()

    def stop(self):
        if self.state != "closed":
            self.close_meeting()
        deadline = time.time() + 25
        while self._say_queue.unfinished_tasks > 0 and time.time() < deadline:
            time.sleep(0.2)
        while self._speaking and time.time() < deadline:
            time.sleep(0.2)
        if self._monitor:
            self._monitor.join(timeout=2)
        if self.state == "closed":
            self.write_minutes()

    # ── inputs ────────────────────────────────────────────────
    def on_delta(self, text):
        with self._lock:
            self.partial = text

    def on_final(self, text):
        text = (text or "").strip()
        if not text:
            return
        now = time.time()
        with self._lock:
            self.transcript.append({"t": round(now, 1), "text": text})
            self.partial = ""
            self.last_voice_at = now
            self.prompt_count = 0   # 有人说话，重置提示计数
        logger.info("[HOST] transcript: %s", text)

        stripped = text.rstrip("。.!！")
        if any(k in text for k in ("散会", "结束会议", "就到这", "会议结束")) or stripped.endswith("散"):
            self.close_meeting()
            return
        if any(k in text for k in ("下一项", "下一个议题", "进入下一项")):
            self.advance(reason="user")
            return
        if any(k in text for k in ("打断", "停一下", "先停", "等一下")):
            self.interrupt()
            return
        if any(k in text for k in ("还剩", "多久", "几分钟", "时间够", "时间到")):
            self.time_check()
            return
        if any(n in text for n in ("鲲语", "小鲲", "小克", "小氪", "小客", "小柯", "晓克", "主持人")) and any(
            k in text for k in ("吗", "怎么", "为什么", "多少", "是不是", "能不能", "请说", "介绍", "建议")
        ):
            self.answer_question(text)

    # ── host actions ──────────────────────────────────────────
    def speak(self, text, kind="host", interrupt=False):
        self._say_queue.put((text, kind, interrupt))

    def _say_worker(self):
        while True:
            text, kind, interrupt = self._say_queue.get()
            if text is None:
                break
            try:
                if interrupt:
                    self._post("/interrupt_talk", {"sessionid": self.sessionid})
                payload = {
                    "sessionid": self.sessionid,
                    "text": text,
                    "type": "echo",
                    "interrupt": bool(interrupt),
                    "tts": {"ref_file": TTS_VOICE},
                }
                self._post("/human", payload)
                now = time.time()
                with self._lock:
                    self.host_log.append({"t": round(now, 1), "kind": kind, "text": text})
                    self.last_host_at = now
                    self._speaking = True
                    self._speaking_until = now + 60
                logger.info("[HOST] say(%s): %s", kind, text)
                self._wait_speaking_done()
            except Exception as e:
                self.error = str(e)
                logger.exception("[HOST] speak failed:")
            finally:
                with self._lock:
                    self._speaking = False
                    self._speaking_until = 0.0
                self._say_queue.task_done()

    def _wait_speaking_done(self, timeout=60):
        """Wait for LiveTalking to finish the queued TTS/avatar speech."""
        time.sleep(2.5)  # SenseTime first chunk is ~1.9s
        start = time.time()
        seen_true = False
        false_count = 0
        while time.time() - start < timeout:
            speaking = False
            try:
                r = requests.post(
                    SERVER + "/is_speaking",
                    json={"sessionid": self.sessionid},
                    timeout=3,
                )
                speaking = bool(r.json().get("data"))
            except Exception:
                pass
            if speaking:
                seen_true = True
                false_count = 0
                with self._lock:
                    self.last_host_at = time.time()
            elif seen_true:
                false_count += 1
                if false_count >= 2:
                    return
            elif time.time() - start > 10:
                return
            time.sleep(0.5)

    def _post(self, path, payload):
        r = requests.post(SERVER + path, json=payload, timeout=10)
        if r.status_code != 200:
            raise RuntimeError(f"{path}: HTTP {r.status_code} {r.text[:200]}")

    def interrupt(self):
        try:
            self._post("/interrupt_talk", {"sessionid": self.sessionid})
            with self._lock:
                self._speaking = False
                self._speaking_until = 0.0
            self.speak("好，我先停一下。", kind="interrupt", interrupt=True)
        except Exception as e:
            logger.exception("[HOST] interrupt failed:")
            self.error = str(e)

    def time_check(self):
        elapsed = int((time.time() - (self.item_started_at or time.time())) / 60)
        item = self.agenda[self.current] if self.agenda else {"title": "", "minutes": 0}
        remain = max(0, int(item.get("minutes", 0)) - elapsed)
        self.speak(f"本项已经进行{elapsed}分钟，预计还剩{remain}分钟。", kind="time_check")

    def advance(self, reason="host"):
        with self._lock:
            if self.state != "discussing":
                return
            self.agenda[self.current]["status"] = "done"
            if self.current >= len(self.agenda) - 1:
                self.current = len(self.agenda)
            else:
                self.current += 1
                self.agenda[self.current]["status"] = "active"
                self.item_started_at = time.time()
        if self.current >= len(self.agenda):
            self.close_meeting()
            return
        item = self.agenda[self.current]
        prefix = "时间差不多了，" if reason == "time" else ""
        self.speak(
            f"{prefix}接下来进入第{self.current + 1}项：{item['title']}，预计{item['minutes']}分钟。",
            kind="advance",
        )

    def answer_question(self, question):
        try:
            context = "\n".join(f"- {x['text']}" for x in self.transcript[-10:])
            client = OpenAI(api_key="not-needed", base_url=LLM_BASE, timeout=20.0, max_retries=1)
            resp = client.chat.completions.create(
                model=LLM_MODEL,
                messages=[
                    {"role": "system", "content": "你是会议 AI 主持鲲语。根据会议记录，用简短、口语化的中文回答，先给结论，不超过80字；不知道就说不知道，不要编造。"},
                    {"role": "user", "content": f"会议记录：\n{context}\n\n问题：{question}"},
                ],
                max_tokens=160,
            )
            answer = (resp.choices[0].message.content or "").strip()
            if not answer:
                answer = "这个问题我先记下来，会后确认。"
        except Exception as e:
            logger.exception("[HOST] LLM answer failed:")
            self.error = str(e)
            answer = "这个问题我先记下来，会后确认。"
        self.speak(answer, kind="answer")

    def close_meeting(self):
        with self._lock:
            if self._closing or self.state == "closed":
                return
            self._closing = True
            self.state = "closing"
            if self.agenda and 0 <= self.current < len(self.agenda):
                self.agenda[self.current]["status"] = "done"
                for item in self.agenda[self.current + 1:]:
                    item["status"] = "skipped"
        self.speak("今天的会议到这里，我是鲲语，已经把结论和待办整理到纪要里。散会。", kind="closing")
        self.write_minutes()
        with self._lock:
            self.state = "closed"
            self.closed_at = time.time()

    def write_minutes(self):
        try:
            MINUTES_DIR.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            path = Path(self.minutes_path) if self.minutes_path else MINUTES_DIR / f"{ts}.md"
            lines = [f"# 会议纪要 {datetime.now().strftime('%Y-%m-%d %H:%M')}", "", "## 议程"]
            for i, item in enumerate(self.agenda, 1):
                lines.append(f"{i}. {item['title']}（{item['minutes']}分钟，{item['status']}）")
            lines += ["", "## 对话记录"]
            for x in self.transcript:
                lines.append(f"- {datetime.fromtimestamp(x['t']).strftime('%H:%M:%S')} {x['text']}")
            lines += ["", "## 主持人动作"]
            for x in self.host_log:
                lines.append(f"- {datetime.fromtimestamp(x['t']).strftime('%H:%M:%S')} [{x['kind']}] {x['text']}")
            decisions = [x["text"] for x in self.transcript if any(k in x["text"] for k in ("决定", "确认", "结论", "待办", "周三", "周五", "下周一"))]
            lines += ["", "## 结论与待办（待确认）"]
            lines += [f"- {d}" for d in decisions] or ["- 未识别到明确结论，请人工确认"]
            path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.minutes_path = str(path)
            logger.info("[HOST] minutes written: %s", path)
        except Exception as e:
            logger.exception("[HOST] write minutes failed:")
            self.error = str(e)

    # ── silence monitor ───────────────────────────────────────
    def _monitor_loop(self):
        while self.state not in ("closed", "closing"):
            time.sleep(2)
            if self.state != "discussing":
                continue
            now = time.time()
            silence = now - self.last_voice_at
            idle_host = now - self.last_host_at if self.last_host_at else 999
            item = self.agenda[self.current] if self.agenda else {"minutes": 5}
            item_elapsed = now - (self.item_started_at or now)
            if item_elapsed > item.get("minutes", 5) * 60 + 60:
                self.advance(reason="time")
            elif (silence > 12 and idle_host > 15 and self.prompt_count < 2
                  and now - self.last_prompt_at > (25 if self.prompt_count == 0 else 60)):
                self.last_prompt_at = now
                self.prompt_count += 1
                self.speak("这一项还有什么补充吗？没有的话我们进入下一项。", kind="prompt")

    # ── status ────────────────────────────────────────────────
    def is_speaking(self):
        with self._lock:
            return self._speaking

    def status(self):
        with self._lock:
            return {
                "state": self.state,
                "current": self.current,
                "agenda": [dict(x) for x in self.agenda],
                "transcript": self.transcript[-100:],
                "host_log": self.host_log[-60:],
                "partial": self.partial,
                "speaking": self._speaking,
                "started_at": self.started_at,
                "last_voice_at": self.last_voice_at,
                "minutes_path": self.minutes_path,
                "error": self.error,
            }
