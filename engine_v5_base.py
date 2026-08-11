import os, re, json, base64, html, io, shutil
from pathlib import Path

import pymupdf as fitz

APP_NAME = 'PDF → CBT HTML Generator'
WATERMARK = 'CREATED BY @UNHINGEDASPIRAND'
CONTACT_URL = 'https://t.me/unhingedaspirand'


def b64_file(path):
    mime = 'image/png' if str(path).lower().endswith('.png') else 'image/jpeg'
    return f'data:{mime};base64,' + base64.b64encode(Path(path).read_bytes()).decode('ascii')


def clean_text(s):
    s = s.replace('\u00a0', ' ')
    s = re.sub(r'\s+', ' ', s)
    s = re.sub(r'Space for Rough Work.*?(?=\d+\.|$)', ' ', s, flags=re.I)
    s = re.sub(r'Sarvam Career Institute.*?(?=\d+\.|$)', ' ', s, flags=re.I)
    return s.strip()


def filter_language(text, language='English'):
    """Keep the requested language from bilingual extracted PDF text.
    English mode removes Devanagari-only lines and strips Devanagari characters
    when English/Hindi are interleaved on the same extracted line. Hindi mode does
    the inverse. Both preserves the source text.
    """
    if language == 'Both':
        return clean_text(text)
    lines = text.replace('\r', '').split('\n')
    out = []
    devan = re.compile(r'[\u0900-\u097F]')
    latin = re.compile(r'[A-Za-z]')
    for line in lines:
        line = line.strip()
        if not line:
            continue
        d = len(devan.findall(line))
        l = len(latin.findall(line))
        if language == 'English':
            if d and not l:
                continue
            if d and l:
                line = devan.sub(' ', line)
                line = re.sub(r'\s+', ' ', line).strip()
            # Keep formula/number-only lines if they are likely part of an English
            # question, but discard Hindi residue.
            if line:
                out.append(line)
        else:
            if l and not d:
                continue
            if d and l:
                # Prefer the Devanagari portion for Hindi mode.
                keep = ''.join(ch if (devan.match(ch) or ch.isdigit() or ch.isspace() or ch in '.,:;()[]{}+-=/<>%°×÷²³⁴⁵₀₁₂₃₄₅₆₇₈₉' ) else ' ' for ch in line)
                line = re.sub(r'\s+', ' ', keep).strip()
            if line:
                out.append(line)
    return clean_text('\n'.join(out))


def parse_answer_key(doc, max_q=500):
    """Parse compact coaching/NTA-style answer keys from any PDF.

    Supports layouts such as:
      Q. 1 2 3 ...\nA. 2 1 1 ...
    and token-per-line versions produced by PDF text extraction.
    """
    pairs = {}
    for page in doc:
        text = page.get_text('text')
        if not re.search(r'\b(?:answer\s*key|ans\.?|a\.)\b', text, re.I):
            continue
        lines = [re.sub(r'\s+', ' ', x.strip()) for x in text.splitlines() if x.strip()]
        i = 0
        while i < len(lines):
            line = lines[i]
            # A question-number row can be `Q.` or `Que.` with numbers on the same line,
            # or the PDF extractor may put Q. on one line and each number on its own line.
            if re.fullmatch(r'(?:Q|Que)\.?', line, re.I) or re.match(r'^(?:Q|Que)\.\s*\d', line, re.I):
                qnums = [int(x) for x in re.findall(r'\b\d{1,3}\b', line)]
                j = i + 1
                while j < len(lines) and not re.match(r'^(?:A|Ans|Answer)\.?\s*$', lines[j], re.I) and not re.match(r'^(?:A|Ans|Answer)\.\s*\d', lines[j], re.I):
                    # Stop if another Q marker starts unexpectedly.
                    if re.match(r'^(?:Q|Que)\.?\s*$', lines[j], re.I):
                        break
                    vals = re.findall(r'\b\d{1,3}\b', lines[j])
                    if vals:
                        qnums.extend(int(x) for x in vals)
                    j += 1
                if j < len(lines) and re.match(r'^(?:A|Ans|Answer)\.?', lines[j], re.I):
                    ans = [int(x) for x in re.findall(r'(?<!\d)[1-4](?!\d)', lines[j])]
                    k = j + 1
                    while k < len(lines) and len(ans) < len(qnums):
                        if re.match(r'^(?:Q|Que)\.?\s*$', lines[k], re.I) or re.match(r'^(?:Q|Que)\.\s*\d', lines[k], re.I):
                            break
                        vals = re.findall(r'(?<!\d)[1-4](?!\d)', lines[k])
                        if vals:
                            ans.extend(int(x) for x in vals)
                        k += 1
                    if qnums and len(qnums) == len(ans):
                        for q, a in zip(qnums, ans):
                            if 1 <= q <= max_q and 1 <= a <= 4:
                                pairs[q] = a
                    i = max(k, i + 1)
                    continue
            i += 1
    return pairs


def question_starts(page):
    starts = []
    for w in page.get_text('words'):
        token = w[4].strip()
        m = re.fullmatch(r'(\d{1,3})\.', token)
        if m:
            q = int(m.group(1))
            if 1 <= q <= 500:
                starts.append((q, w[0], w[1], w[2], w[3]))
    # Remove duplicate detections at the same position.
    out = {}
    for item in starts:
        out[(item[0], round(item[1]), round(item[2]))] = item
    return list(out.values())


def intersect(a, b):
    x0,y0,x1,y1=a; X0,Y0,X1,Y1=b
    return max(0, min(x1,X1)-max(x0,X0)) * max(0, min(y1,Y1)-max(y0,Y0)) > 0


def make_crop(page, rect, out_path, scale=1.7):
    r = fitz.Rect(rect)
    pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), clip=r, alpha=False)
    pix.save(str(out_path))


def parse_questions(doc, answer_key, out_dir, max_q=500, language="English"):
    """Extract questions while preferring the real MCQ occurrence over booklet instructions.

    Coaching PDFs often contain an English/Hindi instruction page whose numbered items
    are also written as `1.`, `2.`, ... .  The old parser kept the first occurrence of
    each number, so instruction item 1 became Question 1.  Here we collect every
    candidate and score it, strongly preferring regions containing four MCQ option
    markers. This lets the later, genuine Question 1 replace the instruction item.
    """
    candidates = {}
    for pi, page in enumerate(doc):
        starts = question_starts(page)
        if not starts:
            continue
        W, H = page.rect.width, page.rect.height
        mid = W / 2
        cols = {'L': [], 'R': []}
        for s in starts:
            cols['L' if s[1] < mid else 'R'].append(s)

        for colname, arr in cols.items():
            arr.sort(key=lambda z: z[2])
            for idx, s in enumerate(arr):
                q, x0, y0, x1, y1 = s
                if q not in answer_key:
                    continue

                cx0 = 22 if colname == 'L' else mid + 2
                cx1 = mid - 3 if colname == 'L' else W - 22
                bottom = (arr[idx + 1][2] - 5) if idx + 1 < len(arr) else H - 45
                top = max(0, y0 - 4)
                bottom = min(H - 25, max(top + 25, bottom))
                rect = (cx0, top, cx1, bottom)

                raw = page.get_text('text', clip=fitz.Rect(rect))
                text = filter_language(raw, language)
                text = re.sub(r'^' + re.escape(str(q)) + r'\.\s*', '', text)
                text = re.sub(r'Sarvam Career Institute.*$', '', text, flags=re.I).strip()

                # Extract MCQ options. Four markers are the strongest signal that this
                # is a real question rather than an instruction/identity form.
                opts = []
                positions = [m.start() for m in re.finditer(r'\([1-4]\)\s*', text)]
                if positions:
                    stem = text[:positions[0]].strip()
                    for j, pos in enumerate(positions):
                        endpos = positions[j + 1] if j + 1 < len(positions) else len(text)
                        val = text[pos:endpos].strip()
                        val = re.sub(r'^\([1-4]\)\s*', '', val).strip()
                        opts.append(val)
                else:
                    stem = text

                drawing_count = 0
                try:
                    for d in page.get_drawings():
                        if intersect(d['rect'], rect):
                            drawing_count += 1
                except Exception:
                    pass
                image_count = 0
                try:
                    for im in page.get_images(full=True):
                        for rr in page.get_image_rects(im[0]):
                            if intersect(rr, rect):
                                image_count += 1
                except Exception:
                    pass
                visual = image_count > 0

                # Score candidate quality. Four options is decisive. Real questions
                # generally have a substantial stem and appear after the instruction
                # pages, while instruction lines have no option markers.
                option_count = min(len(opts), 4)
                score = option_count * 1000
                score += min(len(stem), 1200) / 10
                if pi >= 1:
                    score += 25
                if visual:
                    score += 15
                if len(opts) >= 4:
                    score += 200

                candidates.setdefault(q, []).append({
                    'score': score,
                    'id': q,
                    'subject': ('Physics' if q <= 45 else 'Chemistry' if q <= 90 else 'Biology'),
                    'stem': stem,
                    'options': opts[:4],
                    'answer': answer_key.get(q),
                    'visual': None,
                    'source_page': pi + 1,
                    'source_rect': [round(v, 1) for v in rect],
                    '_page': pi,
                    '_rect': rect,
                    '_visual': visual,
                })

    found = {}
    Path(out_dir).mkdir(parents=True, exist_ok=True)
    for q, items in candidates.items():
        # Prefer the earliest strong MCQ occurrence. This avoids later answer-key /
        # matching-table numbers such as a standalone `5.` being mistaken for Q5.
        strong = [x for x in items if len(x['options']) >= 4]
        pool = strong if strong else items
        best = min(pool, key=lambda x: (x['_page'], -x['score']))
        rect = best.pop('_rect')
        page = doc[best.pop('_page')]
        visual = best.pop('_visual')
        crop_name = f'q{q:03d}.png'
        crop_path = Path(out_dir) / crop_name
        make_crop(page, rect, crop_path)
        best['visual'] = b64_file(crop_path) if visual else None
        found[q] = best

    return [found[k] for k in sorted(found)]


def html_template(test_title, questions, duration=180, positive=4, negative=1):
    data = json.dumps(questions, ensure_ascii=False).replace('</script>', '<\\/script>')
    title = html.escape(test_title)
    return f'''<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title} | CBT</title>
<style>
:root{{--bg:#f4f7fb;--card:#fff;--ink:#162033;--muted:#687386;--line:#dce3ee;--accent:#315efb;--green:#16a36a;--red:#e04d5b;--purple:#7655d6;--orange:#f39a27;--shadow:0 10px 30px rgba(30,50,80,.08)}}[data-theme=dark]{{--bg:#0b1020;--card:#121a2b;--ink:#edf2ff;--muted:#9ca8bf;--line:#29364e;--accent:#6685ff;--shadow:0 10px 30px rgba(0,0,0,.35)}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);font-family:Inter,system-ui,-apple-system,Segoe UI,Arial;color:var(--ink)}}
header{{position:sticky;top:0;z-index:10;background:#fff;border-bottom:1px solid var(--line);padding:12px 18px;display:flex;align-items:center;gap:14px;box-shadow:0 3px 14px rgba(0,0,0,.05)}}
.brand{{font-weight:800;font-size:18px;flex:1}}.sub{{font-size:12px;color:var(--muted)}}.topbtn{{background:var(--card);color:var(--ink);border:1px solid var(--line);padding:9px 11px;border-radius:10px}}.contact{{text-decoration:none;display:inline-block;background:#229ed9;color:#fff;padding:9px 12px;border-radius:10px;font-weight:750;font-size:12px}}.timer{{font-weight:800;padding:10px 14px;border-radius:12px;background:#111827;color:white;min-width:92px;text-align:center}}
.wrap{{max-width:1180px;margin:18px auto;padding:0 14px;display:grid;grid-template-columns:minmax(0,1fr) 320px;gap:16px}}.card{{background:var(--card);border:1px solid var(--line);border-radius:16px;box-shadow:var(--shadow)}}
.qcard{{padding:22px;min-height:580px}}.meta{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}}.pill{{padding:6px 9px;border-radius:999px;background:#eef2ff;color:#3546a8;font-size:12px;font-weight:700}}h2{{font-size:20px;line-height:1.55;margin:10px 0 18px}}.qtext{{font-size:17px;line-height:1.65;white-space:normal}}.visual{{display:block;max-width:100%;max-height:420px;margin:16px auto;border:1px solid var(--line);border-radius:10px;background:#fff}}
.opt{{display:flex;gap:12px;align-items:flex-start;border:1px solid var(--line);padding:14px;border-radius:12px;margin:10px 0;cursor:pointer;background:#fff;transition:.15s}}.opt:hover{{border-color:#9bb0ff;background:#f8faff}}.opt.selected{{border-color:var(--accent);background:#eef2ff}}.letter{{width:30px;height:30px;border-radius:50%;display:grid;place-items:center;background:#edf0f5;font-weight:800;flex:none}}.selected .letter{{background:var(--accent);color:#fff}}
.actions{{display:flex;gap:8px;flex-wrap:wrap;margin-top:20px;padding-top:16px;border-top:1px solid var(--line)}}button{{border:0;border-radius:10px;padding:10px 13px;font-weight:750;cursor:pointer}}.primary{{background:var(--accent);color:#fff}}.secondary{{background:#edf1f7;color:#263247}}.reviewBtn{{background:var(--purple);color:#fff}}.danger{{background:#ffe9ec;color:#b32235}}.submit{{background:var(--green);color:#fff}}
.side{{padding:14px;position:sticky;top:80px;height:max-content}}.legend{{display:grid;grid-template-columns:1fr 1fr;gap:8px;font-size:12px;margin-bottom:12px}}.legend span{{display:flex;align-items:center;gap:6px}}.dot{{width:18px;height:18px;border-radius:6px;display:inline-block;border:1px solid #cfd6e2}}.n{{background:#fff}}.a{{background:#21ae70;color:#fff}}.r{{background:#7655d6;color:#fff;border-radius:50%}}.ar{{background:#7655d6;color:#fff;border-radius:50%;box-shadow:inset 0 -4px 0 #21ae70}}
.palette{{display:grid;grid-template-columns:repeat(8,1fr);gap:6px}}.num{{padding:8px 0;text-align:center;border-radius:8px;background:#fff;border:1px solid #ccd4e2;font-size:12px;font-weight:700;cursor:pointer}}.num.visited{{background:#f0f2f6}}.num.answered{{background:#21ae70;color:#fff;border-color:#21ae70}}.num.review{{background:#7655d6;color:#fff;border-color:#7655d6;border-radius:50%}}.num.answered.review{{border-radius:50%;box-shadow:inset 0 -5px 0 #21ae70}}
.watermark{{position:fixed;left:50%;top:52%;transform:translate(-50%,-50%) rotate(-24deg);font-size:clamp(34px,6vw,86px);letter-spacing:2px;color:var(--ink);opacity:.075;pointer-events:none;font-weight:900;white-space:nowrap;z-index:20}}body[data-theme=dark] .watermark{{opacity:.06}}
.modal{{position:fixed;inset:0;background:rgba(12,18,30,.55);display:none;align-items:center;justify-content:center;padding:18px;z-index:30}}.modal.show{{display:flex}}.modalbox{{max-width:850px;max-height:88vh;overflow:auto;background:#fff;border-radius:18px;padding:24px;width:100%}}.stats{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px}}.stat{{padding:14px;border:1px solid var(--line);border-radius:12px}}.stat b{{font-size:24px;display:block}}
@media(max-width:900px){{.wrap{{grid-template-columns:1fr}}.side{{position:static}}.palette{{grid-template-columns:repeat(10,1fr)}}}}
</style></head><body data-theme="light">
<header><div style="flex:1"><div class="brand">{title}</div><div class="sub">CBT Practice Engine · {len(questions)} questions</div></div><button class="topbtn" onclick="toggleTheme()" id="themeBtn">☾ Dark</button><a class="contact" href="https://t.me/unhingedaspirand" target="_blank" rel="noopener">Contact Owner</a><div class="timer" id="timer">03:00:00</div></header>
<div class="wrap"><main class="card qcard" id="questionCard"></main><aside class="card side"><div style="font-weight:800;margin-bottom:10px">Question Palette</div><div class="legend"><span><i class="dot n"></i>Not answered</span><span><i class="dot a"></i>Answered</span><span><i class="dot r"></i>Review</span><span><i class="dot ar"></i>Answered + review</span></div><div class="palette" id="palette"></div><div style="margin-top:14px"><button class="submit" style="width:100%" onclick="submitTest()">SUBMIT TEST</button></div></aside></div>
<div class="watermark">{WATERMARK}</div><div class="modal" id="modal"><div class="modalbox" id="result"></div></div>
<script>
function applyTheme(t){{document.body.dataset.theme=t;localStorage.setItem('cbt-theme',t);document.getElementById('themeBtn').textContent=t==='dark'?'☀ Light':'☾ Dark'}}
function toggleTheme(){{applyTheme(document.body.dataset.theme==='dark'?'light':'dark')}}
applyTheme(localStorage.getItem('cbt-theme')||'light');
const questions={data};
const positive={positive}, negative={negative}, duration={duration}*60;
let current=0, remaining=duration, answers=Array(questions.length).fill(null), review=Array(questions.length).fill(false), visited=Array(questions.length).fill(false), submitted=false;
function esc(s){{return String(s??'').replace(/[&<>"']/g,m=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[m]))}}
function renderPalette(){{const p=document.getElementById('palette');p.innerHTML=questions.map((q,i)=>`<button class="num ${{visited[i]?'visited ':''}}${{answers[i]!==null?'answered ':''}}${{review[i]?'review ':''}}${{review[i]&&answers[i]!==null?'answered':''}}" onclick="go(${{i}})">${{i+1}}</button>`).join('')}}
function render(){{visited[current]=true;const q=questions[current];let opts=q.options||[];let optHtml=opts.map((o,i)=>`<div class="opt ${{answers[current]===i?'selected':''}}" onclick="selectOpt(${{i}})"><span class="letter">${{String.fromCharCode(65+i)}}</span><div>${{esc(o)}}</div></div>`).join('');
let visual=q.visual?`<img class="visual" src="${{q.visual}}" alt="Original question visual">`:'';
document.getElementById('questionCard').innerHTML=`<div class="meta"><span class="pill">${{esc(q.subject)}}</span><span class="pill">Question ${{q.id}}</span>${{review[current]?'<span class="pill" style="background:#efe8ff;color:#6844c6">Marked for Review</span>':''}}</div><h2>${{esc(q.stem)}}</h2>${{visual}}<div>${{optHtml||'<div style="color:#b42318">Options could not be extracted cleanly. The original question image is shown above/below when available.</div>'}}</div><div class="actions"><button class="secondary" onclick="clearAns()">CLEAR</button><button class="reviewBtn" onclick="markNext()">MARK FOR REVIEW & NEXT</button><button class="primary" onclick="saveNext()">SAVE & NEXT</button><button class="secondary" onclick="prev()">&lt;&lt; BACK</button><button class="secondary" onclick="next()">NEXT &gt;&gt;</button></div>`;renderPalette();}}
function selectOpt(i){{answers[current]=i;render()}}function clearAns(){{answers[current]=null;render()}}function markNext(){{review[current]=true;next()}}function saveNext(){{review[current]=false;next()}}function go(i){{current=i;render()}}function next(){{if(current<questions.length-1)current++;render()}}function prev(){{if(current>0)current--;render()}}
function submitTest(auto=false){{if(submitted)return;submitted=true;clearInterval(window.clock);let correct=0,wrong=0,un=0;questions.forEach((q,i)=>{{if(answers[i]===null)un++;else if(answers[i]===q.answer-1)correct++;else wrong++;}});let score=correct*positive-wrong*negative;let acc=(correct+wrong)?(correct/(correct+wrong)*100):0;document.getElementById('result').innerHTML=`<h2>Test Submitted</h2><div class="stats"><div class="stat"><b>${{score}}</b>Score</div><div class="stat"><b>${{correct}}</b>Correct</div><div class="stat"><b>${{wrong}}</b>Wrong</div><div class="stat"><b>${{un}}</b>Unattempted</div></div><p>Accuracy: <b>${{acc.toFixed(1)}}%</b></p><div style="display:flex;gap:8px"><button class="primary" onclick="showReview()">VIEW ANSWERS</button><button class="secondary" onclick="location.reload()">RETAKE</button></div><div id="reviewList" style="margin-top:16px"></div>`;document.getElementById('modal').classList.add('show');}}
function showReview(){{let out='';questions.forEach((q,i)=>{{let ua=answers[i]===null?'Unattempted':answers[i]===q.answer-1?'Correct':'Wrong';out+=`<div style="border-top:1px solid #ddd;padding:12px 0"><b>Q${{q.id}}</b> · ${{ua}}<div>${{esc(q.stem)}}</div><div>Correct: <b>${{q.answer?String.fromCharCode(64+q.answer):'Not detected'}}</b></div></div>`}});document.getElementById('reviewList').innerHTML=out}}
function tick(){{remaining--;if(remaining<=0){{remaining=0;submitTest(true)}}let h=Math.floor(remaining/3600),m=Math.floor((remaining%3600)/60),s=remaining%60;document.getElementById('timer').textContent=[h,m,s].map(x=>String(x).padStart(2,'0')).join(':')}}
window.clock=setInterval(tick,1000);render();
</script></body></html>'''


def generate(question_pdf, answer_key_pdf, output_html, duration=180, positive=4, negative=1, language="English"):
    """Generate CBT from a question PDF and a separately supplied answer-key PDF."""
    question_pdf = Path(question_pdf)
    answer_key_pdf = Path(answer_key_pdf)
    out_path = Path(output_html)
    work = out_path.parent / (out_path.stem + '_assets')
    if work.exists(): shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    qdoc = fitz.open(question_pdf)
    kdoc = fitz.open(answer_key_pdf)
    ans = parse_answer_key(kdoc)
    if not ans:
        raise RuntimeError('Could not detect an answer key in the selected answer-key PDF.')

    questions = parse_questions(qdoc, ans, work, language=language)
    questions = [q for q in questions if q['id'] in ans]
    if not questions:
        raise RuntimeError('No MCQ questions were detected in the selected question paper.')

    # Keep only the contiguous/expected question range when possible. This prevents
    # random numbered instructions or footer artifacts from becoming extra questions.
    ids = [q['id'] for q in questions]
    max_id = max(ids)
    expected = set(range(1, max_id + 1))
    missing = sorted(expected - set(ids))
    if missing and len(missing) <= 5:
        raise RuntimeError(f'Question extraction is incomplete. Missing question(s): {missing}')

    title = question_pdf.stem.replace('_', ' ').strip()
    html_text = html_template(title, questions, duration, positive, negative)
    out_path.write_text(html_text, encoding='utf-8')
    return len(questions), len(ans), str(out_path)

