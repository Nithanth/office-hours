"""Resolve the current owner's saved source again at each lesson entry point."""

import hashlib
import json
from dataclasses import dataclass
from typing import Any

from bs4 import BeautifulSoup
from fastapi import HTTPException, Request

from services.core.model_prefs import prefs_owner_id
from services.lessons.planner import evidence
from services.persistence.database import database_available, session_scope
from services.persistence.repositories import (
    get_report,
    get_saved_paper,
    get_topic,
    list_topic_papers,
    list_topic_reports,
    recent_paper_questions,
)


@dataclass(frozen=True)
class Paper:
    title: str
    url: str
    id: str = ""


@dataclass(frozen=True)
class LibraryContext:
    title: str
    papers: list[Paper]
    report: str = ""
    questions: tuple[str, ...] = ()
    report_label: str = "Topic report"
    topic_id: str = ""
    topic_papers: tuple[Paper, ...] = ()

    def revision(self) -> str:
        sources = [
            (paper.title, paper.url, paper.id)
            for paper in (self.topic_papers or self.papers)
        ]
        snapshot = json.dumps([self.title, sources, self.report]).encode()
        return hashlib.sha256(snapshot).hexdigest()


async def resolve_context(
    request: Request,
    paper_id: str,
    topic_id: str,
    report_id: str = "",
    *,
    include_questions: bool = False,
) -> LibraryContext | None:
    if not (paper_id or topic_id or report_id):
        return None
    if sum(bool(key) for key in (paper_id, topic_id, report_id)) > 1:
        raise HTTPException(422, "Choose one saved paper, report, or topic.")
    if not database_available():
        raise HTTPException(503, "The library is unavailable.")
    owner = prefs_owner_id(request)
    if not owner:
        raise HTTPException(401, "Reload to start a session.")
    async for db in session_scope():
        if report_id:
            report_row = await get_report(db, user_id=owner, report_id=report_id)
            if not report_row:
                raise HTTPException(404, "Saved report not found.")
            await db.refresh(report_row, ["papers"])
            body = report_row.report_text or BeautifulSoup(
                report_row.report_html or "", "html.parser"
            ).get_text(" ", strip=True)
            papers = [
                Paper(r.title, r.url or r.paper_id) for r in report_row.papers[:3]
            ]
            if not body.strip() and not papers:
                raise HTTPException(422, "This report has no readable sources.")
            return LibraryContext(
                report_row.title or report_row.original_query,
                papers,
                body[:14000],
                report_label="Saved report",
                topic_id=report_row.topic_id or "",
            )
        if paper_id:
            saved = await get_saved_paper(db, owner_id=owner, paper_id=paper_id)
            if not saved:
                raise HTTPException(404, "Saved paper not found.")
            questions = (
                await recent_paper_questions(db, owner_id=owner, paper_id=paper_id)
                if include_questions
                else []
            )
            return LibraryContext(
                saved.title,
                [Paper(saved.title, saved.url or saved.paper_id)],
                questions=tuple(questions),
            )
        topic = await get_topic(db, owner_id=owner, topic_id=topic_id)
        if not topic:
            raise HTTPException(404, "Topic not found.")
        reports = await list_topic_reports(db, topic_id=topic_id, limit=1)
        report = ""
        if reports:
            latest = reports[0]
            report = (
                latest.report_text
                or BeautifulSoup(latest.report_html or "", "html.parser").get_text(
                    " ", strip=True
                )
            )[:10000]
        rows = await list_topic_papers(db, topic_id=topic_id)
        topic_papers = tuple(
            Paper(r.title, r.url or r.paper_id, str(r.id)) for r in reversed(rows)
        )
        return LibraryContext(
            topic.title,
            list(topic_papers[:3]),
            report,
            topic_id=topic_id,
            topic_papers=topic_papers,
        )
    raise HTTPException(503, "The library is unavailable.")


async def library_evidence(
    context: LibraryContext, first: int | None, question: str = ""
) -> tuple[list[dict[str, Any]], list[str], dict[str, str]]:
    content: list[dict[str, Any]] = []
    refs: list[str] = []
    images: dict[str, str] = {}
    if context.report:
        refs.append(context.report_label)
        content.append(
            {"type": "text", "text": context.report_label + "\n" + context.report}
        )
    for i, paper in enumerate(context.papers, 1):
        parts: list[dict[str, Any]] = []
        labels: list[str] = []
        if paper.url:
            try:
                parts, labels = await evidence(
                    paper.url, b"", first, question or paper.title
                )
            except HTTPException as exc:
                if exc.status_code != 422:
                    raise
        if not parts:
            continue
        prefix = f"{i}. {paper.title[:48]} · "
        refs.extend(prefix + label for label in labels)
        content.append(
            {
                "type": "text",
                "text": "Paper: "
                + paper.title
                + "\nSource labels: "
                + ", ".join(prefix + label for label in labels),
            }
        )
        pictures = [p["image_url"]["url"] for p in parts if p["type"] == "image_url"]
        for label, picture in zip(labels, pictures, strict=False):
            images[prefix + label] = picture
        for part in parts:
            if part["type"] == "text" and "\n" in part["text"]:
                heading, body = part["text"].split("\n", 1)
                if heading in labels:
                    part = {"type": "text", "text": prefix + heading + "\n" + body}
            content.append(part)
    if not refs:
        if context.papers:
            raise HTTPException(
                422,
                "No readable source text was available. Check the paper link or choose a different starting page.",
            )
        refs.append("Saved topic overview")
        content.append({"type": "text", "text": "Topic title only: " + context.title})
    return content, refs, images
