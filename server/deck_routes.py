"""Internal slide conversion. Only flattened pages leave the per-job sandbox."""
import asyncio
import hashlib
import json
import os
import platform
import re
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path

from aiohttp import web

from utils.logger import logger

MAX_INPUT = 32 * 1024**2
MAX_PAGES = 50
ROOT = Path(__file__).resolve().parents[1] / "meeting_host" / "presentations"
DECK_ID = re.compile(r"[0-9a-f]{32}")
# 原文 sha256：同名同页数的两份副本靠它确认是不是同一份误传（#301）。
SHA256 = re.compile(r"[0-9a-f]{64}")


async def _stderr_head(stream):
    # Converters may be noisy. Drain the pipe, but keep only enough to classify
    # a missing tool or blocked sandbox. Never send file metadata/stderr to UI.
    head = bytearray()
    while chunk := await stream.read(8192):
        head.extend(chunk[:max(0, 2048 - len(head))])
    return bytes(head)


class _ConverterExit(ValueError):
    """Converter ran and failed; unlike sandbox/timeouts this is worth one retry."""

    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


def _linux_arch():
    """Multiarch triplet used for the sandbox bind. os.uname() is Linux-only (#440)."""
    return (platform.machine() or "unknown") + "-linux-gnu"


async def _run(job, argv, timeout):
    overlay = Path(os.getenv("KUNYU_IMPRESS_ROOT", str(Path.home()/".local/share/kunyu-impress-7.3")))
    cmd = ["bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
           "--ro-bind", "/usr/bin", "/usr/bin", "--ro-bind", "/usr/share", "/usr/share", "--symlink", "usr/bin", "/bin", "--symlink", "usr/lib", "/lib",
           "--ro-bind", "/etc/fonts", "/etc/fonts", "--ro-bind-try", "/etc/libreoffice", "/etc/libreoffice",
           "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp", "--bind", str(job), "/work",
           "--chdir", "/work", "--setenv", "HOME", "/tmp", "--setenv", "PATH", "/usr/bin",
           "--setenv", "LANG", "C.UTF-8", "--setenv", "SAL_USE_VCLPLUGIN", "svp"]
    arch = _linux_arch()
    cmd.extend(["--ro-bind", "/usr/lib/"+arch, "/usr/lib/"+arch, "--ro-bind", "/usr/lib/locale", "/usr/lib/locale"])
    for loader in Path("/usr/lib").glob("ld-linux*.so*"):
        cmd.extend(["--ro-bind", str(loader.resolve()), str(loader)])
    if Path("/lib64").exists():
        cmd.extend(["--ro-bind", "/lib64", "/lib64"])
    # Poppler is installed by the OS. Its PDF inspection and rasterisation
    # must not depend on Impress, nor load the private Office bundle's libs.
    office = argv[0] == "/usr/lib/libreoffice/program/soffice"
    phase = "impress" if office else ("pdfinfo" if argv[0] == "pdfinfo" else "raster")
    bundle = overlay / "usr/lib/libreoffice"
    entrypoints = [bundle / "program" / name for name in ("soffice", "soffice.bin")]
    complete = (office and all(path.is_file() and os.access(path, os.X_OK) for path in entrypoints)
                and (overlay / "etc/libreoffice").is_dir() and (overlay / "usr/lib" / arch).is_dir())
    if complete:
        cmd.extend(["--ro-bind", str(overlay/"usr/lib/libreoffice"), "/usr/lib/libreoffice",
                    "--ro-bind", str(overlay/"etc/libreoffice"), "/etc/libreoffice",
                    "--ro-bind", str(overlay/"usr/lib"/arch), "/deps",
                    "--setenv", "LD_LIBRARY_PATH", "/deps:/usr/lib/libreoffice/program"])
    elif office:
        if overlay.exists():
            logger.warning("[DECK] phase=impress reason=incomplete_overlay fallback=system")
        cmd.extend(["--ro-bind-try", "/usr/lib/libreoffice", "/usr/lib/libreoffice"])

    cmd += ["--cap-drop", "ALL", "--", "/usr/bin/prlimit", "--cpu=65", "--as=2147483648",
            "--fsize=134217728", "--nofile=256", "--", *argv]
    try:
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
    except FileNotFoundError:
        logger.warning("[DECK] phase=%s reason=sandbox_missing", phase)
        raise ValueError("服务器缺少文稿转换沙箱，请联系管理员。") from None
    try:
        out, diagnostic, _ = await asyncio.wait_for(
            asyncio.gather(proc.stdout.read(), _stderr_head(proc.stderr), proc.wait()), timeout)
    except asyncio.TimeoutError:
        logger.warning("[DECK] phase=%s reason=timeout", phase)
        raise ValueError("文稿转换超时，请拆分文件后重试。") from None
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        sandbox_failure = diagnostic.startswith(b"bwrap:")
        missing = b"prlimit:" in diagnostic and b"No such file" in diagnostic
        if sandbox_failure or missing:
            reason = "tool_missing"
            if sandbox_failure:
                low = diagnostic.lower()
                if b"namespace" in low or b"netlink_route" in low:
                    reason = "sandbox_namespace"
                elif b"mount" in low or b"stat source" in low:
                    reason = "sandbox_mount"
                else:
                    reason = "sandbox_start"
            logger.warning("[DECK] phase=%s reason=%s", phase, reason)
            raise ValueError("服务器的文稿转换环境未就绪，请联系管理员检查沙箱、LibreOffice 和 Poppler。")
        # Do not log stderr, document names, paths or document contents.
        logger.warning("[DECK] phase=%s reason=converter_exit status=%d", phase, proc.returncode)
        if b"incorrect password" in diagnostic.lower():
            raise ValueError("PDF 已设置打开密码，请上传无需密码的副本。")
        raise _ConverterExit("转换器未能读取文件，请检查文件或导出 PDF 再试。", proc.returncode)
    return out


async def _to_pdf(job, ext, profile="lo"):
    pdf = job/"input.pdf"
    if pdf.exists() or pdf.is_symlink():
        pdf.unlink()
    # Use the command wrapper to initialize a private LibreOffice profile.
    await _run(job, ["/usr/lib/libreoffice/program/soffice", "-env:UserInstallation=file:///tmp/"+profile,
                     "--headless", "--convert-to", "pdf:impress_pdf_Export", "--outdir", "/work",
                     "/work/input"+ext], 70)


async def convert(job, ext):
    if ext != ".pdf":
        retried = False
        try:
            await _to_pdf(job, ext)
        except _ConverterExit as error:
            # 150 saw soffice SIGABRT (status 134). One identical retry with a
            # fresh job/profile is the only automatic mitigation; never loosen
            # the sandbox or raise its limits for it.
            logger.warning("[DECK] phase=impress reason=retry status=%s", error.status)
            retried = True
            await _to_pdf(job, ext, "lo-retry")
        if not retried and not (job/"input.pdf").is_file():
            logger.warning("[DECK] phase=impress reason=no_pdf retry=1")
            await _to_pdf(job, ext, "lo-retry")
    pdf = job/"input.pdf"
    if pdf.is_symlink() or not pdf.is_file():
        logger.warning("[DECK] phase=impress reason=no_pdf")
        raise ValueError("未生成 PDF，请检查演示文稿。")
    meta = await _run(job, ["pdfinfo", "input.pdf"], 10)
    match = re.search(rb"(?m)^Pages:\s+(\d+)\s*$", meta)
    if not match or not 1 <= int(match[1]) <= MAX_PAGES:
        raise ValueError("每份演示文稿支持 1–50 页。")
    count = int(match[1])
    await _run(job, ["pdftoppm", "-scale-to", "1440", "-jpeg", "-jpegopt", "quality=86",
                     "input.pdf", "slide"], 70)
    images = sorted(job.glob("slide-*.jpg"), key=lambda p:int(p.stem.split("-")[-1]))
    if len(images) != count or any(p.is_symlink() or not p.is_file() for p in images):
        raise ValueError("页面转换不完整，未导入。")
    return images


async def _disk(fn, *args):
    # Cancelling to_thread does not stop a running filesystem operation. Drain it
    # before leaving the lock or closing its upload file / temporary directory.
    task = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()
        raise


def _library_full(root):
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return (sum(p.stat().st_size for p in root.glob("*/*.jpg")) > 2*1024**3
            or len(list(root.glob("*/meta.json"))) >= 200)


def _prepare_pages(dest, pages, entry):
    dest.mkdir()
    for i, path in enumerate(pages, 1):
        shutil.copyfile(path, dest/f"{i}.jpg")
    (dest/"meta.json").write_text(json.dumps(entry, ensure_ascii=False))


def _iso_utc(stamp=None):
    moment = datetime.now(timezone.utc) if stamp is None else datetime.fromtimestamp(stamp, timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _deck_entry(meta_path):
    """One meta.json -> public list entry. None for anything unusable.
    Directory name is the deck id the image route serves; meta never leaks paths."""
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    pages = meta.get("pages")
    if not isinstance(pages, int) or not 1 <= pages <= MAX_PAGES:
        return None
    title = meta.get("title")
    created = meta.get("created_at")
    if not isinstance(created, str) or not created.strip():
        try:
            created = _iso_utc(meta_path.stat().st_mtime)
        except OSError:
            return None
    entry = {"id": meta_path.parent.name, "title": title[:160] if isinstance(title, str) else "",
             "pages": pages, "created_at": created.strip()[:64]}
    # #301: title+pages alone cannot tell two copies apart. sha256 exists only
    # for decks imported after this change; library listing always adds bytes.
    digest = meta.get("sha256")
    if isinstance(digest, str) and SHA256.fullmatch(digest):
        entry["sha256"] = digest
    # Future cue linkage is optional: pass it through only when the meta has it.
    for key in ("cueId", "cueTitle", "speaker", "rundownId"):
        value = meta.get(key)
        if isinstance(value, str) and value:
            entry[key] = value[:160]
    return entry


def _deck_bytes(directory):
    """Flattened page bytes on disk: one stable field for every deck, old or new."""
    total = 0
    try:
        for path in directory.glob("*.jpg"):
            try:
                total += path.stat().st_size
            except OSError:
                continue
    except OSError:
        return 0
    return total


def _scan_decks(root):
    """Library listing for GET /api/show/decks; bad entries are skipped, never fatal."""
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    entries = []
    for meta_path in root.glob("*/meta.json"):
        if not DECK_ID.fullmatch(meta_path.parent.name):
            continue
        entry = _deck_entry(meta_path)
        if entry is not None:
            entries.append(entry)
    entries.sort(key=lambda e: (e["created_at"], e["id"]), reverse=True)
    entries = entries[:200]
    for entry in entries:
        entry["bytes"] = _deck_bytes(root/entry["id"])
    return entries


def _find_deck_by_hash(root, digest):
    """Same source bytes already in the library -> its entry, else None."""
    for meta_path in root.glob("*/meta.json"):
        if not DECK_ID.fullmatch(meta_path.parent.name):
            continue
        entry = _deck_entry(meta_path)
        if entry is not None and entry.get("sha256") == digest:
            entry["bytes"] = _deck_bytes(meta_path.parent)
            return entry
    return None


def _remove_deck(root, deck):
    """Remove files and index entry. Rename first so a concurrent listing never
    sees half a deck; a leftover trash dir from a failed purge is dropped here
    (the delete handler serialises deletes, so no other delete is in flight)."""
    for stale in root.glob(".trash-*"):
        shutil.rmtree(stale, ignore_errors=True)
    source = root/deck
    if source.is_symlink() or not source.is_dir():
        return False
    trash = root/(".trash-"+deck)
    try:
        source.rename(trash)
    except OSError:
        return False
    try:
        shutil.rmtree(trash)
    except OSError:
        # The library entry is already gone; only the payload is left behind and
        # the next delete purges .trash-* again.
        logger.warning("[DECK] phase=delete reason=rmtree_failed deck=%s", deck)
    return True


def _deck_view(root, deck):
    """(entry with bytes) for an existing deck directory, else None."""
    folder = root/deck
    entry = _deck_entry(folder/"meta.json")
    if entry is None:
        return None
    entry["bytes"] = _deck_bytes(folder)
    return entry


def setup_deck_routes(app, authorized, root=None, deck_in_use=None,
                      deck_live_in_use=None):
    """deck_in_use(deck_id) -> list of human-readable reasons the deck is live.

    Injected by the show routes so deleting a deck that is on air, waiting to
    go on air, or bound to the current rundown is refused instead of leaving a
    dangling reference (#301). None keeps the library standalone.
    ``deck_live_in_use`` is evaluated on the event loop (in-memory ShowState
    sample); ``deck_in_use`` stays in ``_disk`` worker-thread I/O (SQLite).
    """
    root = ROOT if root is None else root
    lock = asyncio.Lock()
    delete_lock = asyncio.Lock()

    async def upload(req):
        if not authorized(req):
            raise web.HTTPUnauthorized()
        if req.headers.get("Origin", f"{req.scheme}://{req.host}") != f"{req.scheme}://{req.host}":
            raise web.HTTPForbidden()
        if lock.locked():
            return web.json_response({"message":"正在转换其他文稿，请稍后重试。"},status=429)
        # 该接口只接受 multipart 文件上传；JSON 客户端错误应是 415，而不是让
        # aiohttp 的 multipart 断言落成 500 + traceback（#567）。
        if (req.content_type or "").split(";")[0].strip().lower() != "multipart/form-data":
            return web.json_response(
                {"code": "unsupported_media_type",
                 "message": "文稿上传请使用 multipart/form-data（表单字段 file）"},
                status=415,
            )
        async with lock:
            if await _disk(_library_full, root):
                return web.json_response({"message":"文稿库空间已满，请联系管理员归档。"},status=507)
            try:
                with tempfile.TemporaryDirectory() as tmp:
                    job = Path(tmp)
                    part = await (await req.multipart()).next()
                    ext = Path((part.filename if part else "") or "").suffix.lower()
                    if ext not in (".ppt",".pptx",".pdf"):
                        raise ValueError("请选择 PPT、PPTX 或 PDF。")
                    size = 0
                    digest = hashlib.sha256()
                    with (job/("input"+ext)).open("xb") as out:
                        while chunk := await part.read_chunk(128 * 1024):
                            size += len(chunk)
                            if size > MAX_INPUT:
                                raise ValueError("单个文件不得超过 32 MB。")
                            digest.update(chunk)
                            await _disk(out.write, chunk)
                    if size == 0:
                        raise ValueError("文件为空，请重新选择。")
                    # Same source bytes already imported: refuse instead of
                    # silently stacking another indistinguishable copy (#301).
                    existing = await _disk(_find_deck_by_hash, root, digest.hexdigest())
                    if existing is not None:
                        return web.json_response({
                            "code":"duplicate",
                            "message":"同一份文件已在文稿库中（%s · %s），请先删除旧稿再上传。"
                                      % (existing.get("title") or "未命名",
                                         existing.get("created_at") or "-"),
                            "deck":existing},status=409)
                    pages = await convert(job, ext)
                    deck = uuid.uuid4().hex
                    entry = {"id":deck,"title":Path(part.filename).stem[:160],"pages":len(pages),
                             "created_at":_iso_utc(),"sha256":digest.hexdigest()}
                    with tempfile.TemporaryDirectory(dir=root) as staging:
                        dest = Path(staging)/"pages"
                        await _disk(_prepare_pages, dest, pages, entry)
                        # Publish atomically, only after all copies finish and the
                        # request is still active. A cancelled import leaves no deck.
                        dest.rename(root/deck)
                    entry["bytes"] = await _disk(_deck_bytes, root/deck)
                    return web.json_response(entry,status=201)
            except (ValueError, asyncio.TimeoutError, OSError) as e:
                msg = str(e) if isinstance(e,ValueError) else "转换超时或本机转换器不可用。"
                return web.json_response({"message":msg},status=422)
            except AssertionError:
                # 请求声明 multipart 但内容不可解析：客户端错误，不写 traceback。
                return web.json_response(
                    {"message": "请求体不是有效的 multipart 表单。"}, status=400)

    async def image(req):
        deck = req.match_info["deck"]
        page = req.match_info["page"]
        if not DECK_ID.fullmatch(deck) or not re.fullmatch(r"[1-9][0-9]?",page):
            raise web.HTTPNotFound()
        path = root/deck/(page+".jpg")
        if not path.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(path,headers={"Cache-Control":"private, max-age=3600","X-Content-Type-Options":"nosniff"})

    async def decks_list(req):
        if not authorized(req):
            raise web.HTTPUnauthorized()
        try:
            entries = await _disk(_scan_decks, root)
        except OSError:
            # A single unreadable meta is skipped in the scan; a broken library
            # directory still yields an empty list instead of a 500.
            logger.warning("[DECK] phase=list reason=scan_failed")
            entries = []
        return web.json_response({"decks":entries},
                                 headers={"Cache-Control":"no-store","X-Content-Type-Options":"nosniff"})


    async def delete(req):
        if not authorized(req):
            raise web.HTTPUnauthorized()
        deck = req.match_info["deck"]
        entry = await _disk(_deck_view, root, deck) if DECK_ID.fullmatch(deck) else None
        if entry is None:
            return web.json_response(
                {"code":"not_found","message":"找不到这份演示文稿，可能已被删除。"},status=404)
        reasons = []
        if deck_live_in_use is not None or deck_in_use is not None:
            try:
                if deck_live_in_use is not None:
                    reasons.extend(str(item)[:80] for item in (deck_live_in_use(deck) or ()))
                if deck_in_use is not None:
                    reasons.extend(str(item)[:80] for item in (await _disk(deck_in_use, deck) or ()))
                reasons = reasons[:5]
            except Exception:  # noqa: BLE001 - fail closed: never delete blind
                logger.exception("[DECK] phase=delete reason=reference_check_failed deck=%s", deck)
                return web.json_response(
                    {"code":"unavailable",
                     "message":"暂时无法确认该文稿是否正在使用，请稍后重试。"},status=503)
        if reasons:
            return web.json_response({
                "code":"in_use",
                "message":"该文稿仍在使用（%s），请先撤下或切换后再删除。" % "、".join(reasons),
                "reasons":reasons},status=409)
        async with delete_lock:
            # Serialised: two deletes of the same id cannot both rename the dir.
            if not await _disk(_remove_deck, root, deck):
                return web.json_response(
                    {"code":"not_found","message":"找不到这份演示文稿，可能已被删除。"},status=404)
        logger.info("[DECK] phase=delete deck=%s", deck)
        return web.json_response({"code":0,"deleted":entry},
                                 headers={"Cache-Control":"no-store"})

    app.router.add_post("/api/show/decks",upload)
    # GET 必须显式注册：根静态目录 add_static('/') 是前缀资源，aiohttp 在
    # 「路径命中但方法不允许」后会继续匹配后续资源，未注册的 GET 会被静态处理器吞成 404。
    app.router.add_get("/api/show/decks",decks_list)
    app.router.add_get("/api/show/decks/{deck}/{page}.jpg",image)
    # 删除按 id；DELETE /api/show/decks（无 id）仍 405。
    async def update(req):
        if not authorized(req):
            raise web.HTTPUnauthorized()
        deck = req.match_info["deck"]
        if not DECK_ID.fullmatch(deck):
            return web.json_response({"code":"not_found","message":"找不到这份演示文稿。"},status=404)
        try:
            payload = await req.json()
        except Exception:
            return web.json_response({"code":"bad_request","message":"请求格式不正确。"},status=400)
        if not isinstance(payload, dict):
            return web.json_response({"code":"bad_request","message":"请求格式不正确。"},status=400)
        title = None
        if "title" in payload:
            raw_title = " ".join(str(payload.get("title") or "").strip().split())[:120]
            if not raw_title:
                return web.json_response({"code":"bad_request","message":"标题不能为空。"},status=400)
            title = raw_title
        speaker = None
        if "speaker" in payload:
            raw_speaker = payload.get("speaker")
            if raw_speaker is None:
                raw_speaker = ""
            if not isinstance(raw_speaker, str):
                return web.json_response(
                    {"code":"bad_request","message":"讲者需为文本。"},status=400)
            speaker = " ".join(raw_speaker.split())[:80]
        if title is None and speaker is None:
            return web.json_response({"code":"bad_request","message":"标题不能为空。"},status=400)
        def _rename():
            meta = root / deck / "meta.json"
            if not meta.is_file():
                return None
            data = json.loads(meta.read_text(encoding="utf-8"))
            if title is not None:
                data["title"] = title
            if speaker is not None:
                data["speaker"] = speaker
            tmp = meta.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, meta)
            return _deck_entry(meta)
        async with delete_lock:
            entry = await _disk(_rename)
        if entry is None:
            return web.json_response({"code":"not_found","message":"找不到这份演示文稿，可能已被删除。"},status=404)
        logger.info("[DECK] phase=update deck=%s title=%s speaker=%s", deck,
                    title if title is not None else "-",
                    "set" if speaker else ("empty" if speaker is not None else "-"))
        return web.json_response({"code":0,"deck":entry},headers={"Cache-Control":"no-store"})

    app.router.add_patch("/api/show/decks/{deck}",update)
    app.router.add_delete("/api/show/decks/{deck}",delete)
