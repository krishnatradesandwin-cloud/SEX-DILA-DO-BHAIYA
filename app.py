import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, File, Form, UploadFile, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from starlette.background import BackgroundTask

# Reuse the v5 parsing/generation logic. The web layer only handles uploads,
# validation, concurrency and delivery of the generated self-contained HTML.
import engine_v5_base as engine

APP_TITLE = "Free PDF → CBT Generator"
MAX_FILE_MB = int(os.getenv("MAX_FILE_MB", "25"))
MAX_CONCURRENT_JOBS = int(os.getenv("MAX_CONCURRENT_JOBS", "1"))

# A tiny non-queued admission controller. When the instance is already working,
# new users get a clean 429 instead of piling up and exhausting Render's memory.
import threading
job_lock = threading.BoundedSemaphore(MAX_CONCURRENT_JOBS)

app = FastAPI(title=APP_TITLE, docs_url=None, redoc_url=None)

BASE_DIR = Path(__file__).resolve().parent
app.mount("/static", StaticFiles(directory=BASE_DIR / "static"), name="static")


def safe_name(name: str) -> str:
    stem = Path(name or "test").stem
    stem = re.sub(r"[^A-Za-z0-9._ -]+", "", stem).strip() or "test"
    return stem[:80]


async def save_upload(upload: UploadFile, destination: Path):
    total = 0
    with destination.open("wb") as f:
        while True:
            chunk = await upload.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_FILE_MB * 1024 * 1024:
                raise HTTPException(413, f"File is too large. Maximum allowed size is {MAX_FILE_MB} MB.")
            f.write(chunk)
    # Basic PDF signature validation. It is not a malware scanner, merely a
    # cheap guard against accidentally uploading arbitrary files.
    with destination.open("rb") as f:
        if f.read(5) != b"%PDF-":
            raise HTTPException(400, "The uploaded file does not appear to be a valid PDF.")
    return total


def cleanup(path: Path):
    try:
        shutil.rmtree(path, ignore_errors=True)
    except Exception:
        pass


@app.get("/", response_class=HTMLResponse)
def home():
    return (BASE_DIR / "templates" / "index.html").read_text(encoding="utf-8")


@app.get("/health")
def health():
    return {"status": "ok", "busy": job_lock._value == 0, "max_file_mb": MAX_FILE_MB}


@app.post("/api/generate")
async def generate_cbt(
    question_pdf: UploadFile = File(...),
    mode: str = Form("separate"),
    answer_key_pdf: Optional[UploadFile] = File(None),
    language: str = Form("English"),
    duration: int = Form(180),
    positive: int = Form(4),
    negative: int = Form(1),
):
    if mode not in {"same", "separate"}:
        raise HTTPException(400, "Invalid answer-key mode.")
    if language not in {"English", "Hindi", "Both"}:
        raise HTTPException(400, "Invalid language selection.")
    if not (1 <= duration <= 600):
        raise HTTPException(400, "Duration must be between 1 and 600 minutes.")
    if not (0 <= positive <= 100):
        raise HTTPException(400, "Correct marks must be between 0 and 100.")
    if not (0 <= negative <= 100):
        raise HTTPException(400, "Negative marks must be between 0 and 100.")
    if mode == "separate" and answer_key_pdf is None:
        raise HTTPException(400, "Please upload the separate answer-key PDF.")

    if not job_lock.acquire(blocking=False):
        raise HTTPException(429, "The generator is currently processing another test. Please try again in a moment.")

    work = Path(tempfile.mkdtemp(prefix="pdf2cbt_"))
    try:
        q_path = work / "question_paper.pdf"
        await save_upload(question_pdf, q_path)
        if mode == "same":
            k_path = q_path
        else:
            k_path = work / "answer_key.pdf"
            await save_upload(answer_key_pdf, k_path)

        output = work / "generated_CBT.html"
        try:
            nq, na, _ = engine.generate(
                q_path,
                k_path,
                output,
                duration=duration,
                positive=positive,
                negative=negative,
                language=language,
            )
        except Exception as exc:
            raise HTTPException(422, str(exc))

        if not output.exists():
            raise HTTPException(500, "The CBT file was not generated.")

        filename = safe_name(question_pdf.filename) + "_CBT.html"
        headers = {
            "X-Questions-Detected": str(nq),
            "X-Answer-Key-Entries": str(na),
            "X-Generator": "PDF2CBT-v5",
        }
        return FileResponse(
            output,
            media_type="text/html; charset=utf-8",
            filename=filename,
            headers=headers,
            background=BackgroundTask(lambda: cleanup(work)),
        )
    except HTTPException:
        cleanup(work)
        raise
    except Exception as exc:
        cleanup(work)
        raise HTTPException(500, f"Unexpected generation error: {exc}")
    finally:
        job_lock.release()
