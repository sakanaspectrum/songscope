from __future__ import annotations

import shutil
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import __version__, credentials, library, stem_learning
from .audio_analysis import ALLOWED_EXTENSIONS, MAX_UPLOAD, analyze_audio, demo_audio
from .cloud_review import CloudProfile, ReviewRequest, ReviewSubmission, public_endpoint, request_review

ROOT = Path(__file__).resolve().parent.parent
JOB_TTL = 7200


@dataclass
class Job:
    id: str
    directory: Path
    filename: str
    finished: float | None = None
    status: str = "queued"
    stage: str = "等待本地分析"
    progress: int = 0
    error: str | None = None
    review_error: str | None = None
    review_revision: int = 0
    result: dict | None = None
    source_separation: dict = field(default_factory=stem_learning.state)
    library_id: str | None = None

    def public(self):
        return {name: getattr(self, name) for name in
                ("id", "status", "stage", "progress", "error", "review_error", "review_revision", "result",
                 "source_separation", "library_id")}


@asynccontextmanager
async def lifespan(application: FastAPI):
    with tempfile.TemporaryDirectory(prefix="songscope-") as directory:
        application.state.directory = Path(directory)
        application.state.jobs = {}
        application.state.lock = threading.RLock()
        application.state.local_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="audio")
        application.state.cloud_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="review")
        application.state.stem_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="source-stems")
        try:
            yield
        finally:
            application.state.local_pool.shutdown(wait=True, cancel_futures=True)
            application.state.cloud_pool.shutdown(wait=True, cancel_futures=True)
            application.state.stem_pool.shutdown(wait=True, cancel_futures=True)


class RequestSizeLimitMiddleware:
    def __init__(self, app, limit: int):
        self.app, self.limit = app, limit

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] not in {"POST", "PUT", "PATCH"}:
            return await self.app(scope, receive, send)
        with tempfile.SpooledTemporaryFile(max_size=1024 * 1024) as body:
            total = 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                total += len(chunk)
                if total > self.limit:
                    response = JSONResponse({"detail": "上传文件不能超过 64 MiB。"}, status_code=413)
                    return await response(scope, receive, send)
                await run_in_threadpool(body.write, chunk)
                if not message.get("more_body", False):
                    break
            await run_in_threadpool(body.seek, 0)
            remaining = total

            async def replay():
                nonlocal remaining
                if remaining is None:
                    return await receive()
                chunk = await run_in_threadpool(body.read, min(1024 * 1024, remaining))
                remaining -= len(chunk)
                more = remaining > 0
                if not more:
                    remaining = None
                return {"type": "http.request", "body": chunk, "more_body": more}

            await self.app(scope, replay, send)


app = FastAPI(title="SongScope", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.add_middleware(RequestSizeLimitMiddleware, limit=MAX_UPLOAD + 1024 * 1024)
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])


@app.middleware("http")
async def local_safety(request: Request, call_next):
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        origin = request.headers.get("origin")
        if origin and origin != f"{request.url.scheme}://{request.headers.get('host')}":
            return JSONResponse({"detail": "只接受本页面发起的请求。"}, status_code=403)
        size = request.headers.get("content-length")
        if size and (not size.isdigit() or int(size) > MAX_UPLOAD + 1024 * 1024):
            return JSONResponse({"detail": "上传文件不能超过 64 MiB。"}, status_code=413)
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; media-src 'self' blob:; connect-src 'self'; "
        "object-src 'none'; frame-ancestors 'none'; base-uri 'none'"
    )
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def clean_expired():
    now = time.monotonic()
    expired = [key for key, job in app.state.jobs.items()
               if job.finished is not None and now - job.finished > JOB_TTL and job.status in {"ready", "failed"}
               and job.source_separation["status"] not in {"queued", "running"}]
    for key in expired:
        job = app.state.jobs.pop(key)
        shutil.rmtree(job.directory, ignore_errors=True)


def get_job(job_id: str) -> Job:
    job = app.state.jobs.get(job_id)
    if job is None:
        raise HTTPException(404, "分析任务不存在或已过期，请重新上传。")
    return job


def run_local(job: Job, source: Path):
    def update(stage, progress):
        with app.state.lock:
            job.status, job.stage, job.progress = "analyzing", stage, progress
    try:
        result = analyze_audio(source, job.directory / "audio.wav", job.filename, update)
        result["audio_url"] = f"/api/audio/{job.id}"
        for stem in result["separation"]["stems"]:
            stem["audio_url"] = f"/api/stems/{job.id}/{stem['id']}"
        source.replace(job.directory / f"source{source.suffix.lower()}")
        with app.state.lock:
            job.result = result
            job.status, job.stage, job.progress = "ready", "本地分析完成", 100
    except ValueError as exc:
        with app.state.lock:
            job.status, job.stage, job.error = "failed", "分析未完成", str(exc)
    except Exception:
        with app.state.lock:
            job.status, job.stage, job.error = "failed", "分析未完成", "本地分析发生异常，请换一首歌曲或重启服务后重试。"
    finally:
        with app.state.lock:
            job.finished = time.monotonic()
        source.unlink(missing_ok=True)


def run_cloud(job: Job, settings: ReviewRequest):
    try:
        review, coverage = request_review(job.directory / "audio.wav", job.result, settings)
        with app.state.lock:
            job.result = {**job.result, "review": review, "coverage": coverage}
            job.stage = "云端片段评价完成"
    except ValueError as exc:
        with app.state.lock:
            message = str(exc).replace(settings.api_key.get_secret_value().strip(), "[密钥已隐藏]")
            job.review_error, job.stage = message, "云端评价失败，本地报告已保留"
    except Exception:
        with app.state.lock:
            job.review_error, job.stage = "云端评价发生异常，请检查模型设置后重试。", "云端评价失败，本地报告已保留"
    finally:
        with app.state.lock:
            job.status, job.progress = "ready", 100
            job.finished = time.monotonic()


@app.get("/api/health")
def health():
    return {"status": "ok", "name": "SongScope", "version": __version__, "cloud_configured": False,
            "separation": "HPSS：谐波/打击成分，不是人声/伴奏分轨"}


def saved_profile() -> CloudProfile | None:
    if not credentials.available():
        raise HTTPException(503, "此系统不支持 Windows 凭据保存，请使用单次密钥。")
    try:
        profile = credentials.load_profile()
        return CloudProfile.model_validate(profile) if profile is not None else None
    except (RuntimeError, ValueError):
        raise HTTPException(503, "无法读取已保存的云端配置，请重新保存或使用单次密钥。") from None


def profile_status(profile: CloudProfile | None):
    return {"available": credentials.available(), "saved": profile is not None,
            "profile": profile.model_dump(exclude={"api_key"}) if profile is not None else None}


@app.get("/api/cloud-profile")
def cloud_profile_status():
    return profile_status(saved_profile()) if credentials.available() else profile_status(None)


@app.post("/api/cloud-profile")
async def save_cloud_profile(request: Request):
    try:
        profile = CloudProfile.model_validate(await request.json())
        if profile.provider in {"qwen", "openai"}:
            profile.base_url = public_endpoint(profile.base_url.strip())
            if profile.base_url.endswith("/chat/completions"):
                raise ValueError("Base URL 包含接口路径")
    except (ValueError, ValidationError):
        raise HTTPException(400, "请填写有效的服务、模型、密钥及公网 HTTPS Base URL。") from None
    stored = profile.model_dump(exclude={"api_key"})
    stored["api_key"] = profile.api_key.get_secret_value()
    try:
        credentials.save_profile(stored)
    except RuntimeError:
        raise HTTPException(503, "Windows 凭据保存失败，请使用单次密钥；未回退到明文保存。") from None
    finally:
        stored.clear()
    return profile_status(profile)


@app.delete("/api/cloud-profile")
def delete_cloud_profile():
    try:
        credentials.delete_profile()
    except RuntimeError:
        raise HTTPException(503, "无法删除 Windows 中的云端凭据，请稍后重试。") from None
    return profile_status(None)


@app.get("/api/demo")
def demo():
    return Response(demo_audio(), media_type="audio/wav", headers={"Content-Disposition": 'inline; filename="songscope-demo.wav"'})


@app.post("/api/analyze", status_code=202)
async def analyze(request: Request, file: UploadFile = File(...)):
    form = await request.form()
    if len(form.multi_items()) != 1:
        raise HTTPException(400, "一次仅接受一个名为 file 的音频文件字段。")
    filename = (file.filename or "audio").replace("\\", "/").split("/")[-1][:180]
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        await file.close()
        raise HTTPException(400, "请选择 MP3、WAV、FLAC、OGG、M4A 或 AAC 音频文件。")
    with app.state.lock:
        clean_expired()
        if len(app.state.jobs) >= 12:
            await file.close()
            raise HTTPException(429, "当前已保留 12 个任务，请重启服务清空记录，或待任务过期后重试。")
        running = sum(job.status in {"queued", "analyzing"} for job in app.state.jobs.values())
        if running >= 2:
            await file.close()
            raise HTTPException(429, "已有音频正在分析，请等待完成后再上传。")
        job_id = uuid.uuid4().hex
        directory = app.state.directory / job_id
        directory.mkdir()
        job = Job(job_id, directory, filename)
        app.state.jobs[job_id] = job
    source = directory / f"upload{suffix}"
    try:
        total = 0
        with source.open("wb") as handle:
            while chunk := await file.read(1024 * 1024):
                total += len(chunk)
                if total > MAX_UPLOAD:
                    raise HTTPException(413, "上传文件不能超过 64 MiB。")
                handle.write(chunk)
        if total == 0:
            raise HTTPException(400, "文件为空，请重新选择。")
    except BaseException:
        with app.state.lock:
            app.state.jobs.pop(job_id, None)
        shutil.rmtree(directory, ignore_errors=True)
        raise
    finally:
        await file.close()
    app.state.local_pool.submit(run_local, job, source)
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}")
def status(job_id: str):
    with app.state.lock:
        clean_expired()
        return get_job(job_id).public()


@app.get("/api/audio/{job_id}")
def audio(job_id: str):
    with app.state.lock:
        job = get_job(job_id)
        target = job.directory / "audio.wav"
        if job.result is None or not target.is_file():
            raise HTTPException(404, "音频尚未准备好。")
    return FileResponse(target, media_type="audio/wav")


@app.get("/api/stems/{job_id}/{kind}")
def stem_audio(job_id: str, kind: str):
    if kind not in {"harmonic", "percussive"}:
        raise HTTPException(404, "该音轨不存在。")
    with app.state.lock:
        job = get_job(job_id)
        target = job.directory / f"{kind}.wav"
        if job.result is None or job.result["separation"]["status"] != "ready" or not target.is_file():
            raise HTTPException(404, "分离音轨尚不可用。")
    return FileResponse(target, media_type="audio/wav")


@app.post("/api/review/{job_id}", status_code=202)
async def review(job_id: str, request: Request):
    try:
        submission = ReviewSubmission.model_validate(await request.json())
        key = submission.api_key
        if submission.use_saved_key:
            try:
                profile = saved_profile()
            except HTTPException:
                raise HTTPException(409, "无法读取已保存密钥，本次评价未提交；请重新保存配置或填写单次密钥。") from None
            if profile is None:
                raise HTTPException(400, "没有已保存的密钥，请先保存配置或填写单次密钥。")
            same_endpoint = (submission.provider == "gemini" or
                             submission.base_url.strip().rstrip("/") == profile.base_url.strip().rstrip("/"))
            if submission.provider != profile.provider or not same_endpoint:
                raise HTTPException(400, "已保存密钥与当前服务或地址不匹配；不会将密钥发送至新地址。")
            key = profile.api_key
        settings = ReviewRequest(**submission.model_dump(exclude={"api_key", "use_saved_key"}), api_key=key)
    except (ValidationError, ValueError):
        raise HTTPException(400, "请填写有效的服务、模型名和 API Key，并确认允许上传片段。") from None
    with app.state.lock:
        clean_expired()
        job = get_job(job_id)
        if job.status != "ready" or job.result is None:
            raise HTTPException(409, "请先等待本地分析或上一轮云端评价完成。")
        job.status, job.stage, job.progress = "reviewing", "云端模型正在试听采样片段，通常需要几十秒", 30
        job.review_error = None
        job.review_revision += 1
    app.state.cloud_pool.submit(run_cloud, job, settings)
    return {"job_id": job_id}


def run_source_separation(job: Job):
    started = time.monotonic()
    with app.state.lock:
        job.source_separation = stem_learning.state("running", "正在本机分离四轨，请稍候。")
    try:
        result = stem_learning.run_separation(ROOT, job.directory, job.id, job.result["duration"])
    except Exception:
        result = stem_learning.state("failed", "本地分离失败，请检查环境、显存和音频后手动重试；未调用云端。",
                                     elapsed_seconds=round(time.monotonic() - started, 2))
    with app.state.lock:
        job.source_separation = result
        # Refresh retention without modifying analysis/cloud-review state.
        job.finished = time.monotonic()


@app.get("/api/separation-capability")
def separation_capability():
    return stem_learning.capability(ROOT)


@app.get("/api/source-separation/{job_id}")
def source_separation_status(job_id: str):
    with app.state.lock:
        return get_job(job_id).source_separation


@app.post("/api/source-separation/{job_id}")
def start_source_separation(job_id: str):
    with app.state.lock:
        job = get_job(job_id)
        if job.result is None:
            raise HTTPException(409, "请先完成本地分析。")
        if job.source_separation["status"] in {"queued", "running", "ready"}:
            return job.source_separation
        available = stem_learning.capability(ROOT)
        if available["status"] == "unavailable":
            job.source_separation = available
            return available
        try:
            stem_learning.source_file(job.directory)
        except ValueError:
            job.source_separation = stem_learning.state("unavailable", "原始上传音频不可用，请重新上传。")
            return job.source_separation
        if sum(j.source_separation["status"] in {"queued", "running"} for j in app.state.jobs.values()) >= 2:
            raise HTTPException(429, "已有两个分离任务排队或运行，请稍后重试。")
        queued = stem_learning.state("queued", "等待本地四轨分离。")
        job.source_separation = queued
        try:
            app.state.stem_pool.submit(run_source_separation, job)
        except RuntimeError:
            job.source_separation = stem_learning.state("failed", "分离服务暂不可用，请手动重试。")
            return job.source_separation
        return queued


@app.get("/api/source-audio/{job_id}/{kind}")
def source_audio(job_id: str, kind: str):
    if kind not in stem_learning.KINDS:
        raise HTTPException(404, "该音轨不存在。")
    with app.state.lock:
        job = get_job(job_id)
        if job.source_separation["status"] != "ready":
            raise HTTPException(404, "分离音轨尚不可用。")
        try:
            target = stem_learning.safe_file(job.directory, f"source_stems/{kind}.wav")
        except ValueError:
            raise HTTPException(404, "分离音轨尚不可用。") from None
    return FileResponse(target, media_type="audio/wav")


def library_directory():
    return Path(getattr(app.state, "library_directory", ROOT / "artifacts" / "library"))


@app.get("/api/library")
def library_projects():
    with app.state.lock:
        return {"projects": library.list_projects(library_directory())}


def save_library_job(job_id, notebook):
    with app.state.lock:
        job = get_job(job_id)
        if (job.result is None or job.status != "ready"
                or job.source_separation["status"] in {"queued", "running"}):
            raise HTTPException(409, "请等待分析、分离及云评完成后再保存。")
        try:
            return library.save(library_directory(), job, notebook)
        except library.LibraryFull as exc:
            raise HTTPException(409, str(exc)) from None
        except (ValueError, TypeError, KeyError):
            raise HTTPException(400, "笔记或存档格式无效，请检查学习主题及片段时间范围。") from None
        except OSError:
            raise HTTPException(503, "本地存档保存失败，请检查磁盘空间及访问权限。") from None


@app.post("/api/library/{job_id}")
async def save_library_project(job_id: str, request: Request):
    try:
        library.identifier(job_id)
        payload = await request.json()
        if not isinstance(payload, dict) or set(payload) != {"notebook"}:
            raise ValueError("未知字段")
        library.encode(payload)  # Reject NaN and Infinity before any disk write.
    except (ValueError, TypeError):
        raise HTTPException(400, "仅接受 notebook 对象，不允许未知字段或非有限数字。") from None
    return await run_in_threadpool(save_library_job, job_id, payload["notebook"])


@app.post("/api/library/{library_id}/open")
async def open_library_project(library_id: str, request: Request):
    if await request.body():
        try:
            if await request.json() != {}:
                raise ValueError("未知字段")
        except ValueError:
            raise HTTPException(400, "打开存档不接受额外字段。") from None
    return await run_in_threadpool(restore_library_project, library_id)


def restore_library_project(library_id: str):
    try:
        library.identifier(library_id)
    except ValueError:
        raise HTTPException(400, "存档 ID 无效。") from None
    with app.state.lock:
        clean_expired()
        if len(app.state.jobs) >= 12:
            raise HTTPException(429, "当前临时任务已满，请稍后再打开存档。")
        job_id = uuid.uuid4().hex
        directory = app.state.directory / job_id
        directory.mkdir()
        job = Job(job_id, directory, "")
        try:
            notebook = library.restore(library_directory(), library_id, job)
        except (ValueError, OSError, TypeError, KeyError):
            shutil.rmtree(directory, ignore_errors=True)
            raise HTTPException(404, "本地存档不存在、音频缺失或内容无效。") from None
        job.finished = time.monotonic()
        app.state.jobs[job_id] = job
        return {"job_id": job_id, "notebook": notebook}


@app.post("/api/shutdown")
def shutdown(request: Request):
    event = getattr(request.app.state, "shutdown_event", None)
    if event is None:
        raise HTTPException(409, "当前服务不是由桌面启动器运行，不能从页面停止。")
    event.set()
    return {"status": "stopping"}


app.mount("/", StaticFiles(directory=ROOT / "static", html=True, check_dir=False), name="static")
