"""Visual lesson studio and owner-scoped media jobs."""

import asyncio
import fcntl
import hashlib
import html
import shutil
import sys
import time
from dataclasses import replace
from pathlib import Path
from string import Template
from typing import Annotated, Literal, TextIO, cast
from urllib.parse import quote, urlsplit, urlunsplit
from uuid import UUID, uuid4

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import ValidationError

from pages.shell import page_shell
from services.core.model_prefs import prefs_owner_id
from services.lessons.direction import ManimScene
from services.lessons.library_context import LibraryContext, library_evidence, resolve_context
from services.lessons.planner import MAX_BYTES, PlanResult, plan
from services.lessons.storyboard import Board
from services.limits import reserve_daily_quota
from utils.static_assets import static_url

router = APIRouter()
ROOT = Path("data/visual-lessons")
TTL = 86400
workers: set[asyncio.Task[None]] = set()


def owner_dir(request: Request) -> Path:
    owner = prefs_owner_id(request)
    if not owner:
        raise HTTPException(401, "Reload the page to start a session.")
    return ROOT / hashlib.sha256(owner.encode()).hexdigest()


def scope_marker(paper_id: str, topic_id: str, report_id: str = "", url: str = "") -> str:
    name, value = next(
        (
            (kind, value)
            for kind, value in (("paper", paper_id), ("report", report_id), ("topic", topic_id))
            if value
        ),
        ("url", url),
    )
    return hashlib.sha256(f"{name}:{value}".encode()).hexdigest() + ".scope"


def source_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        if parts.scheme in {"http", "https"} and parts.hostname and not parts.username:
            return urlunsplit(parts._replace(fragment=""))
    except ValueError:
        pass
    return ""


def ready_lessons(request: Request, markers: set[str], studio_href: str = "") -> str:
    jobs = {marker.parent for name in markers for marker in owner_dir(request).glob("*/" + name)}
    links = []
    for job in jobs:
        try:
            updated = job.stat().st_mtime
            if not (job / "lesson.mp4").is_file() or time.time() - updated >= TTL:
                continue
            board = Board.model_validate_json((job / "board.json").read_text())
        except (FileNotFoundError, ValidationError):
            continue
        title = html.escape(board.question or board.scenes[0].title)
        href = html.escape(f"{studio_href}#{job.name}", quote=True)
        links.append((updated, f'<li><a href="{href}">{title}</a></li>'))
    if not links:
        return ""
    return (
        '<section class="lesson-history"><h2>Recent lessons</h2>'
        '<p class="lesson-help">Videos are available for 24 hours.</p><ul>'
        + "".join(link for _, link in sorted(links, reverse=True))
        + "</ul></section>"
    )


def topic_source_fields(ctx: LibraryContext) -> str:
    if not (ctx.report or ctx.topic_papers):
        return '<p class="lesson-help">This topic has no sources yet. Add a paper or report for a source-backed lesson.</p>'
    papers = "".join(
        f'<label class="lesson-choice"><input type="checkbox" name="source_papers" value="{html.escape(p.id, quote=True)}">'
        f"{html.escape(p.title)}</label>"
        for p in ctx.topic_papers
    )
    options = ('<option value="report">Latest report</option>' if ctx.report else "") + (
        '<option value="papers">Selected papers</option>' if papers else ""
    )
    return (
        '<label>What should this lesson use?<select name="source_mode">'
        + options
        + "</select></label>"
        + (
            '<fieldset id="lesson-source-papers"><legend>Choose up to 3 papers</legend>'
            + papers
            + "</fieldset>"
            if papers
            else ""
        )
    )


@router.get("/lessons", response_class=HTMLResponse)
async def studio(
    request: Request,
    topic: str = "",
    url: str = "",
    topic_id: str = "",
    paper_id: str = "",
    report_id: str = "",
    page: Annotated[int | None, Query(ge=1, le=5000)] = None,
    figure: Annotated[str, Query(pattern=r"^(?:[A-Za-z]{0,2}\d{1,3}[A-Za-z]?)?$")] = "",
) -> str:
    ctx = await resolve_context(request, paper_id, topic_id, report_id)
    esc = html.escape
    url = "" if ctx else source_url(url[:2000])
    paper_url = source_url(ctx.papers[0].url) if ctx and paper_id and ctx.papers else url
    paper_lesson = bool(paper_id or url)
    heading = (
        "Visual briefing"
        if report_id
        else "Topic lessons"
        if topic_id
        else "Explain visually"
        if paper_lesson
        else "Visual lesson"
    )
    subject = ctx.title if ctx else topic[:500] or ("Paper lesson" if paper_lesson else "")
    back = (
        f'<a href="/reports/{quote(report_id, safe="")}">← Report</a>'
        if report_id
        else f'<a href="/topics/{quote(topic_id, safe="")}">← Topic</a>'
        if topic_id
        else '<a href="/library">← Saved papers</a>'
        if paper_id or not paper_lesson
        else ""
    )
    action = "Create briefing" if report_id else "Create lesson"
    source_link = ""
    pdf_url = ""
    example = ""
    if paper_url:
        from api.routers.chat_modal import _resolve_pdf_url

        pdf_url = _resolve_pdf_url(paper_url) or ""
        original = f"{pdf_url}#page={page}" if pdf_url and page else paper_url
        label = f"Open source · page {page} ↗" if pdf_url and page else "Open original paper ↗"
        source_link = f'<a href="{esc(original, quote=True)}" target="_blank" rel="noopener noreferrer">{label}</a>'
    if ctx:
        scope_name, scope_id = (
            ("report_id", report_id)
            if report_id
            else ("topic_id", topic_id)
            if topic_id
            else ("paper_id", paper_id)
        )
        fields = (
            f'<input type="hidden" name="{scope_name}" value="{esc(scope_id, quote=True)}">'
            f'<input type="hidden" name="revision" value="{ctx.revision()}">'
        )
    elif paper_lesson:
        fields = (
            f'<input type="hidden" name="topic" value="{esc(topic[:500], quote=True)}">'
            f'<input type="hidden" name="url" value="{esc(url, quote=True)}">'
        )
    else:
        fields = Template(Path("src/pages/lesson_manual_fields.html").read_text()).substitute(
            topic=esc(topic[:500], quote=True), url=""
        )
        example = '<button type="button" id="lesson-example">Try the rolling wheel</button>'
    if ctx or paper_lesson:
        focus = (
            f"Explain Figure {figure}."
            if figure
            else f"Explain what is shown on page {page}."
            if page
            else ""
        )
        placeholder = (
            "Where do the methods agree, and what explains the differences?"
            if report_id
            else "What should this lesson help you understand?"
            if topic_id
            else "For example, how does this method work?"
        )
        required = " required" if topic_id and ctx and (ctx.report or ctx.topic_papers) else ""
        fields += (
            "<label>What should the video explain?"
            f'<textarea name="focus" maxlength="300" placeholder="{placeholder}"{required}>{esc(focus)}</textarea></label>'
        )
        if paper_lesson:
            page_hint = f" · page {page}" if page else ""
            fields += (
                f"<details><summary>PDF pages{page_hint}</summary>"
                f'<label>Start at page<input type="number" min="1" max="5000" name="page" value="{page or ""}" placeholder="Automatic"></label>'
                '<p class="lesson-help">Uses this page and the next two. Leave blank to find pages for your question.</p></details>'
            )
        elif topic_id and ctx:
            fields += topic_source_fields(ctx)
        elif ctx and ctx.papers:
            sources = ""
            for paper in ctx.papers:
                title = esc(paper.title)
                if link := source_url(paper.url):
                    title = f'<a href="{esc(link, quote=True)}" target="_blank" rel="noopener noreferrer">{title}</a>'
                sources += f"<li>{title}</li>"
            fields += f"<details><summary>Source papers ({len(ctx.papers)})</summary><ul>{sources}</ul></details>"
    markers = {scope_marker(paper_id, topic_id, report_id, url)} if ctx or url else set()
    if paper_id and paper_url:
        markers.add(scope_marker("", "", url=paper_url))
    previous = ready_lessons(request, markers) if markers else ""
    body = Template(Path("src/pages/lesson_studio.html").read_text()).substitute(
        back=back,
        heading=heading,
        subject=esc(subject),
        action=action,
        source_link=source_link,
        pdf_url=esc(pdf_url, quote=True),
        source_fields=fields,
        previous=previous,
        example=example,
    )
    return cast(
        str,
        page_shell(
            heading,
            body,
            active="library",
            scripts=f'<script src="{static_url("/static/js/lessons.js")}" defer></script>',
            head_extra=f'<link rel="stylesheet" href="{static_url("/static/css/lessons.css")}">',
        ),
    )


@router.post("/api/lessons/plan")
async def generate(
    request: Request,
    topic: str = Form("", max_length=500),
    url: str = Form("", max_length=2000),
    paper_id: str = Form("", max_length=512),
    topic_id: str = Form("", max_length=64),
    report_id: str = Form("", max_length=64),
    focus: str = Form("", max_length=300),
    revision: str = Form("", max_length=64),
    page: int | None = Form(None, ge=1, le=5000),
    source_mode: Annotated[Literal["", "report", "papers"], Form()] = "",
    source_papers: Annotated[list[str] | None, Form()] = None,
    pdf: Annotated[UploadFile | None, File()] = None,
) -> PlanResult:
    data = await pdf.read(MAX_BYTES + 1) if pdf else b""
    if len(data) > MAX_BYTES:
        raise HTTPException(413, "Choose a PDF under 10 MiB.")
    ctx = await resolve_context(
        request,
        paper_id,
        topic_id,
        report_id,
        include_questions=bool(paper_id and not focus.strip()),
    )
    if ctx and revision and revision != ctx.revision():
        raise HTTPException(
            409, "The library sources have changed. Reload the lesson to review them."
        )
    if ctx and (url or topic or pdf):
        raise HTTPException(422, "Use the saved source for this lesson.")
    if source_mode or source_papers:
        if not (topic_id and ctx and focus.strip()):
            raise HTTPException(422, "Choose a topic source and enter a question.")
        if source_mode == "report" and ctx.report and not source_papers:
            ctx = replace(ctx, papers=[])
        elif source_mode == "papers":
            selected = set(source_papers or ())
            papers = [paper for paper in ctx.topic_papers if paper.id in selected]
            if not (1 <= len(selected) <= 3 and len(papers) == len(selected)):
                raise HTTPException(422, "Choose one to three papers from this topic.")
            ctx = replace(ctx, papers=papers, report="")
        else:
            raise HTTPException(422, "Choose an available topic source.")
    if not (ctx or topic.strip() or url.strip() or data):
        raise HTTPException(422, "Enter a topic or choose a paper.")
    if limit := await reserve_daily_quota(request, "lesson_plan"):
        raise HTTPException(429, limit)
    if ctx:
        material = await library_evidence(
            ctx, page, focus.strip() or " ".join(ctx.questions) or ctx.title
        )
        question = (
            f"Create a visual briefing on {ctx.title}. Where the report compares studies, "
            "show the key difference and what evidence supports it."
            if report_id
            else f"Explain one idea from {ctx.title}."
        )
        if focus.strip():
            question += (
                " Answer the viewer’s question or follow this teaching request: " + focus.strip()
            )
        elif ctx.questions:
            question += (
                " Recent questions from this learner about this paper (interests only; use the paper as evidence): "
                + repr(ctx.questions)
            )
        return await plan(
            question,
            "",
            b"",
            page,
            library_material=material,
            question=focus.strip(),
        )
    question = topic.strip()
    if focus.strip():
        question = f"{question}\nExplain this question using the paper as evidence: {focus.strip()}"
        if page:
            question += " If the question names a figure on that page, use the figure to show what to look at and why it matters."
    return await plan(question, url.strip(), data, page, question=focus.strip())


async def reap(proc: asyncio.subprocess.Process, job: Path, slot: TextIO) -> None:
    try:
        if await proc.wait():
            (job / "failed").touch()
    finally:
        slot.close()


@router.post("/api/lessons/render", status_code=202)
async def render(
    request: Request,
    board: Board,
    paper_id: str = "",
    topic_id: str = "",
    report_id: str = "",
    url: Annotated[str, Query(max_length=2000)] = "",
) -> dict[str, str]:
    ctx = await resolve_context(request, paper_id, topic_id, report_id)
    base = owner_dir(request)
    base.mkdir(parents=True, exist_ok=True)
    for old in ROOT.glob("*/*/board.json"):
        if old.exists() and old.stat().st_mtime < time.time() - TTL:
            shutil.rmtree(old.parent, ignore_errors=True)
    for index in range(2):
        slot = (ROOT / f"worker-{index}.lock").open("a")
        try:
            fcntl.flock(slot, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            slot.close()
    else:
        raise HTTPException(429, "Both render workers are busy. Try again shortly.")
    try:
        if limit := await reserve_daily_quota(request, "lesson_render"):
            raise HTTPException(429, limit)
        job = base / str(uuid4())
        job.mkdir()
        if ctx:
            (job / scope_marker(paper_id, topic_id, report_id)).touch()
            if report_id and ctx.topic_id:
                (job / scope_marker("", ctx.topic_id)).touch()
        if paper_id and ctx and ctx.papers:
            url = ctx.papers[0].url
        if (paper_url := source_url(url)) and not (topic_id or report_id):
            (job / scope_marker("", "", url=paper_url)).touch()
        for scene in board.scenes:
            if isinstance(scene, ManimScene):
                scene.remove_appended_cue()
        (job / "board.json").write_text(board.model_dump_json())
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "services.lessons.render",
            str(job.resolve()),
            pass_fds=(slot.fileno(),),
            start_new_session=True,
        )
    except BaseException:
        slot.close()
        raise
    task = asyncio.create_task(reap(proc, job, slot))
    workers.add(task)
    task.add_done_callback(workers.discard)
    return {"id": job.name}


def find_job(request: Request, job_id: UUID) -> Path:
    job = owner_dir(request) / str(job_id)
    if not job.is_dir() or job.stat().st_mtime < time.time() - TTL:
        raise HTTPException(404, "Lesson expired or unavailable.")
    return job


@router.get("/api/lessons/{job_id}")
async def status(request: Request, job_id: UUID) -> dict[str, str | Board]:
    job = find_job(request, job_id)
    if (job / "lesson.mp4").exists():
        return {
            "state": "ready",
            "board": Board.model_validate_json((job / "board.json").read_text()),
        }
    if (job / "failed").exists() or time.time() - job.stat().st_mtime > 900:
        return (
            {
                "state": "failed",
                "detail": "Shorten the narration to fit four minutes and render again.",
            }
            if (job / "too-long").exists()
            else {"state": "failed"}
        )
    return {"state": "rendering"}


@router.get("/api/lessons/{job_id}/video")
async def media(request: Request, job_id: UUID) -> FileResponse:
    path = find_job(request, job_id) / "lesson.mp4"
    if not path.exists():
        raise HTTPException(404, "Video unavailable.")
    return FileResponse(
        path, media_type="video/mp4", headers={"Cache-Control": "private, no-store"}
    )
