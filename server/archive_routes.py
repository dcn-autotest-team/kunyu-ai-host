"""#340 会议归档包：一场会的纪要/待办/资料/录屏打成一个 zip 流式下载。

    GET /api/host/minutes/archive?meeting_id=<id>

一次会议产物优先取「这一场」的纪要运行：先按 meeting_id 找有纪要的运行
（与 /api/host/minutes 的排序同源），没有纪要时退回最近一条会议记录，
仍不存在才 404。缺件不在包里静默省略：README.txt 与 meta.json 的
manifest 逐项写「存在/缺失 + 原因」，包本身照常 200。

zip 在临时目录里生成，再把临时文件分块写回 StreamResponse；大文件（录屏）
通过 ZipFile.write 从磁盘流式装入，不整包读进内存。临时目录在响应结束
（含客户端断开）后删除。
"""
from __future__ import annotations

import asyncio
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import time
import unicodedata
import zipfile
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from aiohttp import web

from host.minutes import actions as minute_actions
from host.minutes.meeting_titles import ID_RE as REGISTRY_ID_RE, read_title
from host.minutes.store import connect, resolve_db
from host.minutes.timebase import (
    display_cst, normalize_window, parse_stamp, sql_start_epoch, sql_stamp_epoch,
)
from server import deck_routes
from server.archive_ids import ArchiveIdError, archive_meeting_id
from utils.logger import logger
from utils.recording import find_recording, recording_name, recording_problem

ARCHIVE_DB = web.AppKey("archive_db", object)
ARCHIVE_DECKS = web.AppKey("archive_decks", str)
ARCHIVE_RECORDS = web.AppKey("archive_records", object)
ARCHIVE_REGISTRY = web.AppKey("archive_registry", object)
ARCHIVE_SLOT = web.AppKey("archive_slot", asyncio.Semaphore)

TITLE_MAX = 300
COMPONENT_MAX = 72          # 单个路径段字符上限（再按 UTF-8 字节兜底）
COMPONENT_BYTES = 180
CHUNK = 64 * 1024
_PDF_TIMEOUT = 45
_RECORDING_TIMEOUT = 5
_FRAME_MD5 = re.compile(
    rb"0,\s*-?\d+,\s*-?\d+,\s*\d+,\s*[1-9]\d*,\s*[0-9a-f]{32}(?=\s*(?:,|$))", re.I,
)

# 主闸（#482）无法核验/超时时的客户向原因；结构闸（#478）只在这种情况下兜底。
_RECORDING_UNAVAILABLE = "本次无法核验录屏，已跳过，请稍后重试"
# 由 minutes.md 产 PDF：pandoc + 至少一个引擎，缺一不可（#426）。
_PDF_ENGINES = ("pdflatex", "xelatex", "wkhtmltopdf", "weasyprint")
_CHROMIUM_ENGINES = ("chromium", "chromium-browser", "google-chrome",
                     "google-chrome-stable")
_ILLEGAL = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')
_RESERVED = frozenset({"CON", "PRN", "AUX", "NUL", *(
    f"{stem}{n}" for stem in ("COM", "LPT") for n in range(1, 10))})
_SESSION_ID = re.compile(r"[A-Za-z0-9_-]{8,64}")
_DECK_ID = deck_routes.DECK_ID
_SAFE_HEADERS = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"}


# ── 参数与文件名 ────────────────────────────────────────────────



def _truncate_bytes(text: str, limit: int) -> str:
    out, size = [], 0
    for ch in text:
        width = len(ch.encode("utf-8"))
        if size + width > limit:
            break
        out.append(ch)
        size += width
    return "".join(out)


def sanitize_component(value, fallback="item", max_chars=COMPONENT_MAX) -> str:
    """一个路径段的安全名：去控制/Windows 非法字符、`..`、保留设备名、超长。

    中文按原样保留（zip 用 UTF-8 名字）；这里只管「不会变成目录跳转或
    解压失败的名字」，不改写业务含义。
    """
    text = unicodedata.normalize("NFKC", str(value or ""))
    text = "".join(
        "_" if (_ILLEGAL.match(ch) or unicodedata.category(ch) in {"Cc", "Cf", "Cs"})
        else ch for ch in text)
    text = re.sub(r"\s+", " ", text)
    text = re.sub(r"[.]{2,}", ".", text)
    text = text.strip(" .")
    if not text:
        text = fallback
    stem = text.split(".", 1)[0].strip().upper()
    if stem in _RESERVED:
        text = "_" + text
    if len(text) > max_chars:
        head, dot, tail = text.rpartition(".")
        if dot and 0 < len(tail) <= 8:
            text = _truncate_bytes(head, max_chars - len(tail) - 1) + "." + tail
        else:
            text = text[:max_chars]
    return _truncate_bytes(text, COMPONENT_BYTES) or fallback


def unique_component(name: str, used: set) -> str:
    """重名（含大小写差异）时在扩展名前加 -2/-3…，并登记到 used。"""
    base, _, ext = name.rpartition(".")
    stem, suffix = (base, "." + ext) if base and ext else (name, "")
    candidate, index = name, 2
    while candidate.casefold() in used:
        candidate = f"{stem}-{index}{suffix}"
        index += 1
    used.add(candidate.casefold())
    return candidate


def assert_safe_arcname(name: str) -> str:
    """zip 内路径断言：相对路径、无 `..`、无反斜杠、无绝对前缀。"""
    if not name or name.startswith("/") or "\\" in name:
        raise ValueError(f"unsafe archive path: {name!r}")
    parts = name.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise ValueError(f"unsafe archive path: {name!r}")
    return name


def _download_name(title: str, day: str) -> tuple[str, str]:
    """(文件名, ASCII 兜底名)。中文名走 RFC 5987 的 filename*。"""
    name = sanitize_component(f"{day}_{title or '会议归档'}", "会议归档", 60)
    if not name.lower().endswith(".zip"):
        name += ".zip"
    ascii_title = unicodedata.normalize("NFKD", str(title or "")).encode(
        "ascii", "ignore").decode()
    if not any(ch.isalpha() for ch in ascii_title):
        ascii_title = "meeting-archive"
    ascii_stem = sanitize_component(f"{day}_{ascii_title}", "meeting-archive", 60)
    return name, ascii_stem + ".zip"


# ── 读取会议产物 ────────────────────────────────────────────────

def _when(value):
    """ISO 串或旧数据里的 Unix 时间戳串 → datetime；解析不了返回 None。"""
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        if raw.replace(".", "", 1).isdigit():
            return datetime.fromtimestamp(float(raw))
        return datetime.fromisoformat(raw)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _meeting_date(row) -> str:
    for key in ("ended_at", "started_at", "updated_at"):
        value = row.get(key)
        if not parse_stamp(value):
            continue
        text = display_cst(value)
        if text:
            return text[:10]
    return datetime.now().strftime("%Y-%m-%d")


def _registry_iso(value):
    """注册表时间：epoch 毫秒 → ISO；ISO/秒级旧值走 _when。"""
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 1e11:
        try:
            return datetime.fromtimestamp(value / 1000).isoformat(timespec="seconds")
        except (ValueError, OSError, OverflowError):
            return None
    text = str(value or "").strip()
    if text.isdigit() and len(text) > 11:
        try:
            return datetime.fromtimestamp(int(text) / 1000).isoformat(timespec="seconds")
        except (ValueError, OSError, OverflowError):
            return None
    when = _when(value)
    return when.isoformat(timespec="seconds") if when else None


def _registry_meeting(meeting_id: str, registry_root: Path):
    """注册表记录也算「会议存在」：没有纪要/录屏时只带 meta + README。"""
    if not REGISTRY_ID_RE.fullmatch(meeting_id):
        return None
    try:
        record = json.loads((registry_root / f"{meeting_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(record, dict):
        return None
    return {
        "meeting_key": "", "meeting_id": meeting_id,
        "title": read_title(meeting_id, registry_root),
        "status": str(record.get("state") or ""),
        "started_at": _registry_iso(record.get("started_at")),
        "ended_at": _registry_iso(record.get("ended_at")),
        "updated_at": _registry_iso(record.get("updated_at")),
        "doc_json": None, "markdown": None, "md_name": None, "generated_at": None,
    }


def find_meeting(db_path, meeting_id: str, registry_root: Path = None):
    """有纪要的运行 > 最近一条会议记录 > 注册表记录；都没有返回 None。"""
    conn = connect(resolve_db(db_path))
    try:
        row = conn.execute(
            "SELECT m.meeting_key, m.meeting_id, m.title, m.status, m.started_at, "
            "m.ended_at, m.updated_at, m.created_at, d.doc_json, d.markdown, "
            "d.md_name, d.generated_at "
            "FROM meetings m JOIN minutes_docs d ON d.meeting_key=m.meeting_key "
            "WHERE m.meeting_id=? AND d.md_name IS NOT NULL AND d.md_name<>'' "
            "ORDER BY COALESCE("
            f"{sql_stamp_epoch('m.ended_at')}, {sql_stamp_epoch('d.generated_at')},"
            f" {sql_start_epoch('m.started_at', 'm.ended_at', 'm.created_at')},"
            f" {sql_stamp_epoch('m.updated_at')}) DESC, m.meeting_key DESC LIMIT 1",
            (meeting_id,),
        ).fetchone()
        if row:
            return dict(row)
        row = conn.execute(
            "SELECT meeting_key, meeting_id, title, status, started_at, ended_at, "
            "updated_at, created_at FROM meetings WHERE meeting_id=? "
            f"ORDER BY COALESCE({sql_stamp_epoch('ended_at')}, "
            f"{sql_stamp_epoch('updated_at')}) DESC, meeting_key DESC LIMIT 1",
            (meeting_id,),
        ).fetchone()
        if row:
            return dict(row)
        return _registry_meeting(meeting_id, registry_root) if registry_root else None
    finally:
        conn.close()


def _registry_root(app: web.Application, override) -> Path:
    if override:
        return Path(override)
    registry = app.get("meeting_registry")
    root = getattr(registry, "root", None) if registry is not None else None
    if root is not None:
        return Path(root)
    return Path(os.getenv("KUNYU_MEETINGS_ROOT", "meeting_host/meetings"))


def _program_session(meeting_id: str, registry_root: Path):
    """本场注册表里的 program_session_id；非法/缺失一律 None。"""
    if not REGISTRY_ID_RE.fullmatch(meeting_id):
        return None
    try:
        record = json.loads((registry_root / f"{meeting_id}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pid = record.get("program_session_id") if isinstance(record, dict) else None
    return pid if isinstance(pid, str) and _SESSION_ID.fullmatch(pid) else None


def _recording(meeting_id: str, registry_root: Path, records_root) -> tuple:
    pid = _program_session(meeting_id, registry_root)
    if not pid:
        return None, "本场没有关联的录屏记录"
    if records_root is None:
        path = find_recording(pid)
    else:
        path = Path(records_root) / recording_name(pid)
        try:
            info = path.lstat()
            if not path.is_file() or path.is_symlink() or info.st_size <= 0:
                path = None
        except OSError:
            path = None
    if path is None:
        return None, "录屏未完成、失败或已被清理"
    return path, ""


def _probe_recording(path: Path) -> tuple[float | None, str]:
    """按 MP4 首个可解码展示帧核验；没有时长元数据不等于空录制。"""
    unavailable = _RECORDING_UNAVAILABLE
    no_frame = "录屏未能读取有效画面"
    deadline = time.monotonic() + _RECORDING_TIMEOUT
    local_mp4 = ["-protocol_whitelist", "file", "-f", "mov"]
    source = str(path.absolute())

    def run(args):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(args[0], _RECORDING_TIMEOUT)
        return subprocess.run(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=remaining)

    try:
        # 常规录屏只读开头；V 不计封面。无帧时，前几个包可能是剪辑的预卷，
        # 不能用固定包数断定没有可展示视频。
        result = run([
            "ffprobe", "-v", "error", *local_mp4, "-threads", "1",
            "-select_streams", "V:0", "-read_intervals", "%+#4", "-count_frames",
            "-show_entries", "stream=nb_read_frames,duration:format=duration",
            "-of", "json", source,
        ])
        if result.returncode < 0:
            return None, unavailable
        if result.returncode > 0:
            return None, "录屏文件本次未能读取，已跳过"
        info = json.loads(result.stdout)
        streams = info["streams"]
        if not isinstance(streams, list):
            return None, unavailable
        stream = streams[0] if streams else {}
        durations = []
        for section in (info.get("format", {}), stream):
            try:
                seconds = float(section.get("duration"))
            except (TypeError, ValueError):
                continue
            if math.isfinite(seconds) and seconds >= 0:
                durations.append(seconds)
        duration = next((seconds for seconds in durations if seconds > 0), None)
        if not streams:
            if durations == [0]:
                return None, "录制未产生有效内容（0 秒）"
            return None, "录屏没有视频画面"
        frames = stream.get("nb_read_frames")
        if frames in (None, "N/A") or int(frames) <= 0:
            result = run([
                "ffmpeg", "-v", "error", "-nostdin", *local_mp4, "-threads", "1",
                "-i", source, "-map", "0:V:0", "-frames:v", "1",
                "-filter_threads", "1", "-threads", "1", "-an",
                "-f", "framemd5", "-hash", "md5", "pipe:1",
            ])
            if result.returncode < 0:
                return None, unavailable
            rows = [line for line in map(bytes.strip, result.stdout.splitlines())
                    if line and not line.startswith(b"#")]
            if result.returncode or not rows:
                return None, no_frame
            if not _FRAME_MD5.match(rows[0]):
                return None, unavailable
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError):
        return None, unavailable
    return duration, ""


def _meeting_decks(meeting_key: str, db_path, decks_root: Path) -> list:
    """本场编导记录绑定的文稿：plan cue.deck.id 优先，再回退 program.deck_id。"""
    conn = connect(resolve_db(db_path))
    try:
        row = conn.execute(
            "SELECT plan_json, program_json FROM meeting_director WHERE meeting_key=?",
            (meeting_key,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return []
    found = []
    for column in ("plan_json", "program_json"):
        raw = row[column]
        if not raw:
            continue
        try:
            data = json.loads(raw)
        except (TypeError, ValueError):
            continue
        ids = []
        if column == "plan_json" and isinstance(data, dict):
            cues = data.get("cues")
            ids = [cue.get("deck", {}).get("id") for cue in cues or ()
                   if isinstance(cue, dict) and isinstance(cue.get("deck"), dict)]
        if column == "program_json" and isinstance(data, dict):
            ids = [data.get("deck_id")]
        for deck_id in ids:
            if isinstance(deck_id, str) and _DECK_ID.fullmatch(deck_id) and deck_id not in found:
                found.append(deck_id)
    out = []
    for deck_id in found:
        folder = decks_root / deck_id
        try:
            meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        pages = meta.get("pages") if isinstance(meta, dict) else None
        if (not isinstance(pages, int) or isinstance(pages, bool)
                or not 1 <= pages <= deck_routes.MAX_PAGES):
            continue
        title = meta.get("title")
        out.append({"id": deck_id, "title": title.strip()[:160]
                    if isinstance(title, str) else "", "pages": pages})
    return out


def _deck_pages(deck, decks_root: Path):
    folder = decks_root / deck["id"]
    for number in range(1, deck["pages"] + 1):
        path = folder / f"{number}.jpg"
        try:
            if path.is_file() and not path.is_symlink() and path.stat().st_size > 0:
                yield number, path
        except OSError:
            continue


def pdf_capability():
    """当前能否由 minutes.md 产 PDF：(pandoc, 引擎名, 引擎路径) 或 None。

    只有 pandoc、没有任何引擎时视为「不具备能力」。每次归档请求探测一次、
    不缓存：装好引擎后无需改代码或重启，下次归档就能出 PDF（#426）。
    """
    pandoc = shutil.which("pandoc")
    if not pandoc:
        return None
    for engine in _PDF_ENGINES + _CHROMIUM_ENGINES:
        path = shutil.which(engine)
        if path:
            return pandoc, engine, path
    return None


def _tool_error(step: str, proc) -> str:
    """内部失败原因（只进服务端日志）：步骤 + 工具 stderr 首行。"""
    head = (proc.stderr or proc.stdout or "").strip().splitlines()
    return f"{step}: {(head[0] if head else '未知错误')[:200]}"


def _has_pdf(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(5) == b"%PDF-"
    except OSError:
        return False


def _sanitize_pdf_html(text: str) -> str:
    """Drop active/remote elements that pandoc may emit from markdown."""
    text = re.sub(
        r"(?is)<(script|iframe|object|embed|link|img|video|audio|source)\b[^>]*>.*?</\1\s*>",
        "", text)
    text = re.sub(
        r"(?is)<(script|iframe|object|embed|link|img|video|audio|source)\b[^>]*/?>",
        "", text)
    return text


def _render_pdf(md_path: Path, out_path: Path, capability) -> tuple:
    """minutes.md → minutes.pdf；返回 (是否成功, 内部失败原因)。

    内部原因只用于日志，不写进 zip / 响应头（#426）。Chromium 家族由
    pandoc 先转 HTML，再用无头浏览器打印，其余引擎交给 pandoc 直接调用。
    """
    pandoc, engine, engine_path = capability
    out_path.unlink(missing_ok=True)
    try:
        if engine in _CHROMIUM_ENGINES:
            html_path = out_path.with_suffix(".html")
            proc = subprocess.run(
                [pandoc, str(md_path), "-f", "markdown-raw_html-raw_tex",
                 "-t", "html5", "--standalone", "-o", str(html_path)],
                capture_output=True, text=True, timeout=_PDF_TIMEOUT,
            )
            if proc.returncode != 0 or not html_path.is_file():
                return False, _tool_error("pandoc html5", proc)
            html_path.write_text(
                _sanitize_pdf_html(html_path.read_text(encoding="utf-8", errors="replace")),
                encoding="utf-8")
            with tempfile.TemporaryDirectory(prefix="archive-chromium-") as profile:
                proc = subprocess.run(
                    [engine_path, "--headless", "--disable-gpu", "--no-sandbox",
                     "--disable-javascript", "--disable-background-networking",
                     "--disable-component-update", "--disable-sync",
                     "--disable-default-apps", "--disable-extensions",
                     "--no-first-run", f"--user-data-dir={profile}",
                     f"--print-to-pdf={out_path}", html_path.as_uri()],
                    capture_output=True, text=True, timeout=_PDF_TIMEOUT,
                )
        else:
            proc = subprocess.run(
                [pandoc, str(md_path), "-f", "markdown-raw_html-raw_tex",
                 "-o", str(out_path), "--standalone",
                 f"--pdf-engine={engine}"],
                capture_output=True, text=True, timeout=_PDF_TIMEOUT,
            )
    except (OSError, subprocess.SubprocessError) as exc:
        out_path.unlink(missing_ok=True)
        return False, f"{engine} 调用失败：{type(exc).__name__}: {exc}"
    if proc.returncode != 0 or not _has_pdf(out_path):
        out_path.unlink(missing_ok=True)
        return False, _tool_error(f"{engine} 未产出 PDF", proc)
    return True, ""


# ── 打包 ────────────────────────────────────────────────────────

def _readme(title, meeting_id, meeting_key, exported_at, manifest, material_note="",
            pdf_note="", recording_duration=None) -> str:
    present = sum(1 for item in manifest if item["status"] == "present")
    lines = [
        f"会议归档包 — {title or '（未命名会议）'}",
        f"meeting_id: {meeting_id}",
        f"meeting_key: {meeting_key}",
        f"导出时间: {exported_at}",
        f"包内清单（{len(manifest)} 项：{present} 存在，{len(manifest) - present} 缺失）",
        "",
    ]
    for item in manifest:
        if item["status"] == "present":
            size = f"{item['bytes']:,} bytes" if item.get("bytes") is not None else "本文件"
            if item["path"] == "recording.mp4" and recording_duration is not None:
                size = f"{recording_duration:g} 秒 · {size}"
            lines.append(f"[存在] {item['path']:<20} {size}")
        else:
            lines.append(f"[缺失] {item['path']:<20} — 原因：{item['reason']}")
    lines.append("")
    if material_note:
        lines.append(f"资料：{material_note}")
    if pdf_note:
        lines.append(pdf_note)
    lines.append("说明：缺失项不会阻断下载；本包仍可直接留存。")
    return "\n".join(lines) + "\n"


def build_archive(meeting_id: str, row, *, db_path, decks_root: Path,
                  records_root, registry_root: Path, workdir: Path) -> dict:
    """把一场会写进 workdir/archive.zip，返回清单与下载名。同步函数，供线程池调用。

    包内所有身份字段（meta/README/响应头）回填 **row 的实际 meeting_id**，
    不回声请求参数：调用方据此核对「拿到的是不是自己要的那场会」（#427）。
    """
    served_id = str(row.get("meeting_id") or meeting_id)
    title = str(row.get("title") or "").strip()[:TITLE_MAX]
    if not title:
        title = read_title(served_id, registry_root)
    meeting_key = str(row.get("meeting_key") or "")
    exported_at = datetime.now().isoformat(timespec="seconds")
    manifest = []
    file_entries = []  # (arcname, payload(Path|str), compression)

    def add_text(path: str, text: str, compression=zipfile.ZIP_DEFLATED, status="present",
                 reason=""):
        manifest.append({"path": path, "status": status,
                         "bytes": None if status != "present" else len(text.encode("utf-8")),
                         "reason": reason or None})
        if status == "present":
            file_entries.append((assert_safe_arcname(path), text, compression))

    def add_file(path: str, source: Path, compression=zipfile.ZIP_STORED,
                 status="present", reason=""):
        size = None
        if status == "present":
            try:
                size = source.stat().st_size
            except OSError:
                status, reason = "missing", "文件在打包时不可读"
        manifest.append({"path": path, "status": status, "bytes": size,
                         "reason": reason or None})
        if status == "present":
            file_entries.append((assert_safe_arcname(path), source, compression))

    # meta.json 先占一条；自身大小在压缩包里由 zipinfo 提供，这里留空。
    manifest.append({"path": "meta.json", "status": "present", "bytes": None,
                     "reason": None})

    markdown = str(row.get("markdown") or "") if row.get("md_name") else ""
    pdf_note = ""
    if markdown.strip():
        add_text("minutes.md", markdown)
    else:
        add_text("minutes.md", "", status="missing", reason="本场尚未生成会议纪要")

    # minutes.pdf 只在「有纪要且工具链真的具备」时进清单：缺引擎是能力限制，
    # 不算缺件、不虚增 X-Archive-Missing-Items（#426）。
    capability = pdf_capability() if markdown.strip() else None
    if not markdown.strip():
        pass  # 没有纪要就没有 PDF；来源缺失已由 minutes.md 的缺件说明
    elif capability is None:
        pdf_note = ("纪要说明：本包提供 Markdown 格式的会议纪要；"
                    "如需 PDF 版，可在系统内导出。")
    else:
        md_path = workdir / "minutes.md"
        md_path.write_text(markdown, encoding="utf-8")
        out_path = workdir / "minutes.pdf"
        ok, detail = _render_pdf(md_path, out_path, capability)
        if ok:
            add_file("minutes.pdf", out_path)
        else:
            logger.warning("[ARCHIVE] archive_pdf_render_failed meeting_id=%s reason=%s",
                           served_id[:8], detail)
            add_text("minutes.pdf", "", status="missing",
                     reason="PDF 版纪要本次未能生成，包内已提供 Markdown 版")

    actions = []
    if row.get("md_name") and row.get("doc_json"):
        try:
            doc = json.loads(row["doc_json"] or "{}")
        except (TypeError, ValueError):
            doc = {}
        if isinstance(doc, dict):
            actions = minute_actions.effective_actions(doc)
    if row.get("md_name"):
        add_text("todos.csv", minute_actions.render_actions_csv(actions))
    else:
        add_text("todos.csv", "", status="missing",
                 reason="本场尚未生成会议纪要，暂无待办清单")

    decks = _meeting_decks(meeting_key, db_path, decks_root) if meeting_key else []
    pages = []
    used_names = set()
    for deck in decks:
        for number, path in _deck_pages(deck, decks_root):
            label = sanitize_component(deck["title"] or "", f"deck-{deck['id'][:8]}", 60)
            pages.append((f"materials/{unique_component(f'{label}-p{number:02d}.jpg', used_names)}",
                          path))
    if pages:
        for arcname, path in pages:
            add_file(arcname, path)
    else:
        reason = ("本场未附演示文稿" if not decks else "演示文稿页图本次未能读取")
        add_text("materials/", "", status="missing", reason=reason)

    recording, reason = _recording(served_id, registry_root, records_root)
    duration = None
    if recording is not None:
        duration, reason = _probe_recording(recording)
        if reason == _RECORDING_UNAVAILABLE:
            # 主闸通过即放行（#482：可解码帧即有效，含 mvhd 时长=0 的剪辑）。
            # 只有工具缺失/超时导致无法核验时，才用纯 stdlib 结构闸兜底：
            # 结构明确不合格 → 本场录屏未正常生成；结构正常 → 保留主闸原因。
            problem = recording_problem(recording)
            if problem is not None:
                code, detail = problem
                logger.warning(
                    "[ARCHIVE] archive_recording_invalid meeting_id=%s code=%s detail=%s",
                    served_id[:8], code, detail)
                duration, reason = None, "本场录屏未正常生成"
    if reason:
        add_text("recording.mp4", "", status="missing", reason=reason)
    else:
        add_file("recording.mp4", recording)

    manifest.append({"path": "README.txt", "status": "present", "bytes": None,
                     "reason": None})
    material_note = (f"{len(decks)} 个文稿 / {len(pages)} 页"
                     "（原始 PPT/PDF 未留存，包内为已渲染页图）") if decks else ""
    readme = _readme(title, served_id, meeting_key, exported_at, manifest,
                     material_note, pdf_note, duration)
    pre_start, pre_end = normalize_window(
        row.get("started_at"), row.get("ended_at"), row.get("created_at"))
    meta = {
        "meeting_id": served_id,
        "meeting_key": meeting_key,
        "title": title,
        "status": row.get("status") or "",
        "started_at": display_cst(pre_start) if pre_start else row.get("started_at"),
        "ended_at": display_cst(pre_end) if pre_end else row.get("ended_at"),
        "exported_at": exported_at,
        "minutes_file": row.get("md_name") or "",
        "materials": {"decks": len(decks), "pages": len(pages),
                      "format": "rendered-jpg" if pages else ""},
        "actions": len(actions),
        "manifest": manifest,
    }

    zip_path = workdir / "archive.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED,
                         allowZip64=True) as zf:
        zf.writestr("meta.json", json.dumps(meta, ensure_ascii=False, indent=2))
        for arcname, payload, compression in file_entries:
            if isinstance(payload, Path):
                zf.write(payload, arcname, compress_type=compression)
            else:
                zf.writestr(arcname, payload, compress_type=compression)
        zf.writestr("README.txt", readme, compress_type=zipfile.ZIP_DEFLATED)

    day = _meeting_date(row)
    filename, ascii_name = _download_name(title, day)
    missing = sum(1 for item in manifest if item["status"] == "missing")
    return {"path": zip_path, "size": zip_path.stat().st_size, "filename": filename,
            "ascii_name": ascii_name, "manifest": manifest, "missing": missing,
            "readme": readme, "meeting_id": served_id}


# ── HTTP ────────────────────────────────────────────────────────

def _error(status, code, message):
    return web.json_response({"code": code, "message": message}, status=status,
                             headers=_SAFE_HEADERS)


async def meeting_archive(request: web.Request) -> web.StreamResponse:
    try:
        meeting_id = archive_meeting_id(request.query.get("meeting_id"))
    except ArchiveIdError as exc:
        return _error(400, exc.code, str(exc))
    db_path = request.app.get(ARCHIVE_DB)
    decks_root = Path(request.app[ARCHIVE_DECKS])
    records_root = request.app.get(ARCHIVE_RECORDS)
    registry_root = _registry_root(request.app, request.app.get(ARCHIVE_REGISTRY))
    try:
        row = await asyncio.to_thread(find_meeting, db_path, meeting_id, registry_root)
    except Exception:
        logger.exception("[ARCHIVE] meeting lookup failed")
        return _error(500, "internal", "读取会议归档失败")
    if not row:
        return _error(404, "not_found", "找不到这场会议的归档来源")

    slot = request.app[ARCHIVE_SLOT]
    if slot.locked():
        return _error(429, "busy", "正在生成另一个归档包，请稍后重试")
    workdir = Path(await asyncio.to_thread(tempfile.mkdtemp, prefix="kunyu-archive-"))
    try:
        try:
            async with slot:
                result = await asyncio.to_thread(
                    build_archive, meeting_id, row, db_path=db_path,
                    decks_root=decks_root, records_root=records_root,
                    registry_root=registry_root, workdir=workdir,
                )
        except Exception:
            logger.exception("[ARCHIVE] build failed meeting_id=%s", meeting_id)
            return _error(500, "internal", "生成会议归档失败")
        headers = {
            **_SAFE_HEADERS,
            "Content-Type": "application/zip",
            "Content-Length": str(result["size"]),
            "Content-Disposition": (
                f'attachment; filename="{result["ascii_name"]}"; '
                f"filename*=UTF-8''{quote(result['filename'], safe='')}"
            ),
            "X-Archive-Meeting-Id": result["meeting_id"],
            "X-Archive-Missing-Items": str(result["missing"]),
        }
        response = web.StreamResponse(status=200, headers=headers)
        await response.prepare(request)
        with open(result["path"], "rb") as fh:
            loop = asyncio.get_running_loop()
            while chunk := await loop.run_in_executor(None, fh.read, CHUNK):
                await response.write(chunk)
        await response.write_eof()
        return response
    finally:
        await asyncio.to_thread(shutil.rmtree, workdir, True)


def setup_archive_routes(app: web.Application, *, db_path=None, decks_root=None,
                         records_root=None, registry_root=None) -> None:
    """注册归档包接口；参数供测试/隔离实例指定临时数据目录。"""
    app[ARCHIVE_DB] = db_path
    app[ARCHIVE_DECKS] = str(decks_root or deck_routes.ROOT)
    app[ARCHIVE_RECORDS] = str(records_root) if records_root else None
    app[ARCHIVE_REGISTRY] = str(registry_root) if registry_root else None
    app.setdefault(ARCHIVE_SLOT, asyncio.Semaphore(1))
    app.router.add_get("/api/host/minutes/archive", meeting_archive, allow_head=False)
