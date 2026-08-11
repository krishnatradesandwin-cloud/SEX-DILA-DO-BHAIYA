# PDF → CBT Generator — Web Edition

This is the web version of the **v5 PDF → CBT engine**. It keeps the same core parser and generated CBT behavior, but replaces the desktop Tkinter UI with a browser UI suitable for GitHub + Render.

## Included
- Same-PDF answer-key mode
- Separate Question Paper + Answer Key mode
- English / Hindi / Both
- Duration, correct marks, negative marks
- MCQ extraction with instruction-page filtering
- Answer-key mapping
- Diagram/image fallback from the original PDF question region
- Generated NTA-style navigation with Mark for Review / Answered + Review
- Generated CBT dark/light mode
- Large low-opacity watermark: `CREATED BY @UNHINGEDASPIRAND`
- Generated CBT Contact Owner button: `https://t.me/UnhingedAspirand`
- Login-free website
- No permanent upload storage
- Non-queued admission control. `MAX_CONCURRENT_JOBS=1` means one generation at a time; additional requests receive HTTP 429 instead of being queued.
- 25 MB per uploaded PDF by default

## Local run

Windows:

```bat
python -m venv .venv
.venv\\Scripts\\activate
pip install -r requirements.txt
uvicorn app:app --reload
```

Then open `http://127.0.0.1:8000`.

## GitHub → Render

Push the repository contents to GitHub. On Render, create a **Web Service** from the repository. The included `render.yaml` can also be used as a Blueprint.

Build command:

```text
pip install -r requirements.txt
```

Start command:

```text
uvicorn app:app --host 0.0.0.0 --port $PORT
```

Environment variables:

```text
MAX_FILE_MB=25
MAX_CONCURRENT_JOBS=1
```

### Why concurrency is deliberately low

PDF parsing and HTML generation can be memory-heavy, especially when question visuals are embedded as base64. On a small/free instance it is safer to reject new jobs while one is running than to let several large PDFs queue and exhaust memory. Increase `MAX_CONCURRENT_JOBS` only after measuring real workload.

## Privacy

The app writes uploads to a temporary working directory only while generating the requested HTML. It does not create a user account, database record, or persistent upload library. Temporary files are removed after the response or after an error.

## Important parser note

The web layer is intentionally thin. The extraction logic is the same v5 engine rather than a second, different parser. This means improvements made to the v5 parser can be ported into `engine_v5_base.py` without redesigning the website.
