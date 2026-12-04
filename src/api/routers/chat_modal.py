"""Chat-modal router.

Serves `/chat-modal` which returns fully-hydrated HTML for the paper-chat UI
modal.  The endpoint embeds prior conversation history, hides a paper-ID
input, and rewrites HTMX attributes so the front-end can immediately stream
messages via SSE.
"""

import asyncio
import html
import re
import time
import urllib.parse
from collections.abc import AsyncIterator
from uuid import uuid4

import aiohttp
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from loguru import logger
from starlette.background import BackgroundTask

from api.deps import get_paper_service  # lightweight helper, no heavy imports
from config import config as app_config
from pages.controls import button_attrs, field_attrs
from services.chat.chat_components import ChatBubble, ChatModal, ChatStarters
from services.paper.open_access import is_paywall, open_copy_candidates
from utils.safe_fetch import (
    ResponseTooLargeError,
    UnsafeURLError,
    is_safe_url,
    open_get,
    safe_session,
    text_capped,
)
from utils.static_assets import static_url

router: APIRouter = APIRouter()


async def _warm_paper_cache(paper_id: str) -> None:
    """Start full-text extraction + vector indexing for *paper_id*.

    Runs as a response ``BackgroundTask`` when a chat surface opens so the
    first message doesn't wait on the PDF download/extract pipeline.
    """
    if not paper_id or paper_id == "global":
        return
    try:
        paper_service = get_paper_service()
        if paper_service:
            await paper_service.get_paper_content_from_id(paper_id)
    except Exception as exc:  # noqa: BLE001 - prefetch must never break requests
        logger.debug("chat_warm_failed", paper_id=paper_id, error=str(exc))


# ---------------------------------------------------------------------------
# Shared SSRF-safe session (reuses TCP connections across proxy requests)
# ---------------------------------------------------------------------------
_PROXY_SESSION: aiohttp.ClientSession | None = None
_PROXY_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=30)
_PDF_PROXY_MAX_BYTES = app_config.MAX_PDF_MB * 2 * 1024 * 1024
_HTML_PROXY_MAX_BYTES = 10 * 1024 * 1024
_UPSTREAM_ERRORS = (aiohttp.ClientError, asyncio.TimeoutError)


def _get_proxy_session() -> aiohttp.ClientSession:
    global _PROXY_SESSION
    if _PROXY_SESSION is None or _PROXY_SESSION.closed:
        _PROXY_SESSION = safe_session(timeout=_PROXY_TIMEOUT)
    return _PROXY_SESSION


# ---------------------------------------------------------------------------
# SSRF protection: only allow proxying to known academic / research domains
# ---------------------------------------------------------------------------
_ALLOWED_PROXY_DOMAINS: set[str] = {
    "arxiv.org",
    "ar5iv.org",
    "ar5iv.labs.arxiv.org",
    "export.arxiv.org",
    "doi.org",
    "dx.doi.org",
    "semanticscholar.org",
    "api.semanticscholar.org",
    "scholar.google.com",
    "pubmed.ncbi.nlm.nih.gov",
    "ncbi.nlm.nih.gov",
    "biorxiv.org",
    "medrxiv.org",
    "openreview.net",
    "aclanthology.org",
    "proceedings.mlr.press",
    "papers.neurips.cc",
    "dl.acm.org",
    "ieee.org",
    "ieeexplore.ieee.org",
    "link.springer.com",
    "nature.com",
    "science.org",
    "sciencedirect.com",
    "wiley.com",
    "onlinelibrary.wiley.com",
    "plos.org",
    "journals.plos.org",
    "oup.com",
    "academic.oup.com",
    "cell.com",
    "ssrn.com",
    "papers.ssrn.com",
    "nber.org",
    "researchgate.net",
    # Exa's publication index returns exa.ai/library/* links as the canonical
    # paper URL; its pages are server-rendered so the proxy renders the paper.
    "exa.ai",
}


def _is_url_allowed(url: str) -> bool:
    """Validate that *url* targets an allowed domain (SSRF protection)."""
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or ""
        host = host.lower().rstrip(".")

        if not is_safe_url(url):
            return False

        # Check if host matches or is a subdomain of an allowed domain
        for allowed in _ALLOWED_PROXY_DOMAINS:
            if host == allowed or host.endswith("." + allowed):
                return True
        return False
    except Exception:
        return False


def _is_public_http_url(url: str) -> bool:
    """Looser check for the PDF proxy: any public http(s) host.

    The PDF endpoint blindly streams bytes back — it doesn't inject or
    rewrite content — so the SSRF risk is hitting internal services, not
    content injection. This is the cheap syntactic gate; DNS answers and
    every redirect hop are vetted again at fetch time by ``utils.safe_fetch``.
    """
    safe: bool = is_safe_url(url)
    return safe


@router.get("/chat-modal", response_class=HTMLResponse)
@router.post("/chat-modal", response_class=HTMLResponse)
async def chat_modal(
    request: Request,
    paper_id: str = Query(..., description="ID of the paper to chat about"),
    title: str | None = Query(None, description="(Optional) Paper title to display"),
    paper_url: str | None = Query(None, description="(Optional) Paper URL for link"),
    audience_type: str
    | None = Query(None, description="(Optional) Audience type key from toolbar"),
    model_key: str | None = Query(None, description="(Optional) Selected model key"),
    report_id: str | None = Query(None, description="(Optional) saved report id"),
    topic_id: str | None = Query(None, description="(Optional) topic id"),
    paper_ids: str | None = None,
) -> HTMLResponse:  # noqa: D401 - pydantic description fine
    """Return a fully-formed chat modal for *paper_id*.

    The modal contains a chat log container, a textarea form that posts to `/chat`,
    and is pre-wired for SSE streaming from `/chat/stream`.
    """

    start_ts = time.perf_counter()
    from services.chat.topic_scope import scoped_topic_key, validate_topic_subset

    if request.method == "POST":
        # Large subtopics belong in the request body, not an oversized URL.
        raw_ids = (await request.form()).get("paper_ids")
        if not isinstance(raw_ids, str):
            raise HTTPException(400, "Choose a valid paper selection.")
        paper_ids = raw_ids
    selected_ids = await validate_topic_subset(request, topic_id, paper_ids)

    # Best-effort metadata fetch; failures fall back to bare modal.
    try:
        paper_service = get_paper_service()
    except Exception:  # noqa: BLE001 – avoid hard failure on optional metadata
        paper_service = None

    paper = None

    # Single declaration to satisfy type checker; will be updated later.
    link_url: str | None = None

    # Special un-grounded assistant modal
    if paper_id == "global":
        modal_title = "Research Assistant"
    else:
        # Attempt metadata for nicer header — skip non-paper ids ('topic',
        # 'topic:*') which have no single-paper metadata.
        if paper_service and paper_id != "topic" and not paper_id.startswith("topic:"):
            try:
                paper = await paper_service.load_metadata(paper_id)
            except Exception as exc:  # noqa: BLE001 - best effort
                logger.warning(
                    f"chat_modal: metadata lookup failed for {paper_id}: {exc}"
                )

    # Default title if no metadata is found
    if paper_id != "global":
        modal_title = (
            "Chat about this topic"
            if paper_id == "topic" or paper_id.startswith("topic:")
            else paper_id
        )

    if title:
        modal_title = html.escape(title)

    provided_url = paper_url

    # If caller didn't provide title, try service lookup
    if not title and paper and (svc_title := paper.get("title")):
        link_url = paper.get("url")
        modal_title = html.escape(svc_title)

    # Determine final link_url precedence: caller > service > None
    if provided_url:
        link_url = provided_url

    # ------------------------------------------------------------------
    # If caller supplied a direct PDF link, delegate to the two-pane viewer
    # so the document and chat appear side-by-side. Non-PDFs keep the
    # original single-modal flow.
    # ------------------------------------------------------------------
    if link_url and link_url.lower().endswith(".pdf"):
        return await viewer_modal(
            request=request,
            paper_id=paper_id,
            url=link_url,
            audience_type=audience_type,
            model_key=model_key,
            title=modal_title,
        )

    modal_id = f"modal-{uuid4().hex[:8]}"
    # Use short random id for HTML-safe selector; paperId may contain / and :
    chat_log_id = f"chat-log-{uuid4().hex[:8]}"

    # Topic chats share state per topic, falling back to per-report.
    history_key = (
        f"topic:{topic_id}"
        if topic_id
        else (f"topic:{report_id}" if paper_id == "topic" and report_id else paper_id)
    )
    history_key = scoped_topic_key(history_key, selected_ids)

    # ----------------- Retrieve prior conversation (if any) -----------------
    try:
        from services.chat.chat_state import (
            ChatMessage,
            get_chat_state,
        )  # local import avoids heavy dep

        session_id = getattr(request.state, "session_id", "anon")
        if selected_ids is not None:
            get_chat_state(session_id).paper_cache.setdefault(history_key, {})[
                "topic_paper_ids"
            ] = selected_ids
        history = get_chat_state(session_id).get_conversation(history_key)
        if not history and selected_ids is None:
            # In-memory state is empty (new session/restart) — hydrate from
            # the persisted thread so reopening a chat restores it.
            from services.core.model_prefs import prefs_owner_id

            user_id = prefs_owner_id(request)
            if user_id:
                from services.persistence.database import (
                    database_available,
                    session_scope,
                )
                from services.persistence.repositories import (
                    get_chat_thread_messages,
                )

                if database_available():
                    persisted = []
                    async for db_session in session_scope():
                        rows = await get_chat_thread_messages(
                            db_session,
                            user_id=user_id,
                            report_id=report_id,
                            paper_id=(
                                history_key.split(":", 1)[0]
                                if history_key.startswith("topic:")
                                else paper_id
                            ),
                            topic_id=topic_id,
                        )
                        persisted = [
                            ChatMessage(role=r.role, content=r.content) for r in rows
                        ]
                    for m in persisted:
                        get_chat_state(session_id).append(history_key, m)
                    history = persisted
    except Exception:  # noqa: BLE001 - fallback silently
        history = []

    # Build modal component
    modal_html = str(
        ChatModal(
            modal_id=modal_id,
            title=modal_title,
            chat_log_id=chat_log_id,
            paper_id=paper_id,
            chat_key=history_key,
            history=(ChatBubble(msg.content, msg.role) for msg in history),
        )
    )

    # Inject hidden paper_id input and fix HX attribute names for HTMX
    hidden_input = f"<input type='hidden' id='hidden-paper-id' name='paper_id' value='{paper_id}'/>"
    hidden_aud = (
        f"<input type='hidden' id='hidden-audience-type' name='audience_type' value='{html.escape(audience_type)}'/>"
        if audience_type
        else ""
    )
    hidden_model = (
        f"<input type='hidden' id='hidden-model-key' name='model_key' value='{html.escape(model_key)}'/>"
        if model_key
        else ""
    )
    hidden_report = (
        f"<input type='hidden' id='hidden-report-id' name='report_id' value='{html.escape(report_id)}'/>"
        if report_id
        else ""
    )
    hidden_topic = (
        f"<input type='hidden' id='hidden-topic-id' name='topic_id' value='{html.escape(topic_id)}'/>"
        if topic_id
        else ""
    )
    modal_html = modal_html.replace(
        "<textarea",
        hidden_input
        + hidden_aud
        + hidden_model
        + hidden_report
        + hidden_topic
        + (
            f"<input type='hidden' name='paper_ids' value='{html.escape(paper_ids or '', quote=True)}'/>"
            if selected_ids is not None
            else ""
        )
        + "<textarea",
    )

    # Replace underscored HX attributes with hyphenated versions expected by HTMX
    modal_html = (
        modal_html.replace("hx_post=", "hx-post=")
        .replace("hx_target=", "hx-target=")
        .replace("hx_swap=", "hx-swap=")
        .replace("hx_on_click=", "hx-on:click=")
        .replace("hx_on=", "hx-on=")
    )
    # Add hx-include for hidden paper field on the chat form
    modal_html = modal_html.replace(
        'hx-post="/chat"',
        'hx-post="/chat" hx-include="#hidden-paper-id,#hidden-audience-type,#hidden-model-key,#hidden-report-id,#hidden-topic-id"',
    )

    # If we have a URL, make the H2 title a hyperlink in the rendered HTML
    if link_url:
        modal_html = modal_html.replace(
            f">{modal_title}</h2>",
            f'><a href="{html.escape(link_url)}" target="_blank" rel="noopener noreferrer">{modal_title}</a></h2>',
        )

    dur_ms = int((time.perf_counter() - start_ts) * 1000)
    logger.info("chat_modal_ready", paper_id=paper_id, duration_ms=dur_ms)

    return HTMLResponse(
        content=modal_html, background=BackgroundTask(_warm_paper_cache, paper_id)
    )


@router.get("/chat-panel", response_class=HTMLResponse)
async def chat_panel(
    request: Request,
    paper_id: str = Query(..., description="Paper ID"),
    audience_type: str | None = Query(None),
    model_key: str | None = Query(None),
    no_history: bool = Query(
        False, description="When true, omit prior chat and disable transcript cache"
    ),
    report_id: str | None = Query(None, description="(Optional) saved report id"),
) -> HTMLResponse:  # noqa: D401
    """Return *inline* chat fragment (no modal shell) for embedding.

    Designed for the right-hand column of the document viewer. Provides:
    • chat log div with prior history
    • textarea form that streams to `/chat` via HTMX
    """

    # Generate lightweight IDs so multiple panels can coexist in DOM (unlikely)
    chat_log_id = f"chat-log-{uuid4().hex[:8]}"
    form_id = f"{chat_log_id}-form"

    # Load prior history (best-effort)
    from services.chat.chat_state import (
        get_chat_state,
    )  # local import avoids heavier top-level dep

    session_id = getattr(request.state, "session_id", "anon")
    chat_state = get_chat_state(session_id)

    # Topic chats share state per report: "topic:{report_id}"
    history_key = (
        f"topic:{report_id}" if paper_id == "topic" and report_id else paper_id
    )

    hist = [] if no_history else chat_state.get_conversation(history_key)

    # If no in-memory history, attempt to load from on-disk cache once.
    if not hist and not no_history:
        try:
            from services.chat.chat_history_cache import ChatHistoryCache as _CHC

            loaded = _CHC.load(session_id, history_key)
            if loaded:
                from services.chat.chat_state import ChatMessage  # local import

                conv = [ChatMessage(**d) for d in loaded]
                for m in conv:
                    chat_state.append(history_key, m)
                hist = conv
        except Exception:  # noqa: BLE001
            pass

    # Last resort for signed-in users: hydrate from the persisted DB thread.
    if not hist and not no_history:
        try:
            from services.core.model_prefs import prefs_owner_id

            user_id = prefs_owner_id(request)
            if user_id:
                from services.persistence.database import (
                    database_available,
                    session_scope,
                )
                from services.persistence.repositories import (
                    get_chat_thread_messages,
                )

                if database_available():
                    thread_paper_id = (
                        history_key.split(":", 1)[0]
                        if history_key.startswith("topic:")
                        else history_key
                    )
                    async for db_session in session_scope():
                        rows = await get_chat_thread_messages(
                            db_session,
                            user_id=user_id,
                            report_id=report_id,
                            paper_id=thread_paper_id,
                        )
                        from services.chat.chat_state import ChatMessage

                        for r in rows:
                            m = ChatMessage(role=r.role, content=r.content)
                            chat_state.append(history_key, m)
                            hist.append(m)
        except Exception:  # noqa: BLE001
            pass

    history_html = "".join(str(ChatBubble(m.content, m.role)) for m in hist)

    hidden_inputs = (
        f"<input type='hidden' name='paper_id' value='{html.escape(paper_id)}'/>"
        + (
            f"<input type='hidden' name='audience_type' value='{html.escape(audience_type)}'/>"
            if audience_type
            else ""
        )
        + (
            f"<input type='hidden' name='model_key' value='{html.escape(model_key)}'/>"
            if model_key
            else ""
        )
        + (
            f"<input type='hidden' name='report_id' value='{html.escape(report_id)}'/>"
            if report_id
            else ""
        )
    )

    chat_placeholder = (
        "Ask about this topic…"
        if paper_id == "topic" or paper_id.startswith("topic:")
        else "Ask about this paper…"
    )
    cache_attrs = (
        ""
        if no_history
        else f'data-chat-pid="{html.escape(paper_id)}" data-chat-key="{html.escape(history_key)}"'
    )
    panel_html = f"""
<div class=\"chat-panel\" style=\"display:flex;flex-direction:column;height:100%;\">
  <div id=\"{chat_log_id}\" class=\"chat-log-container modal-body\" {cache_attrs} style=\"flex:1 1 auto;overflow-y:auto;\">{history_html}</div>
  {ChatStarters(paper_id, form_id)}
  <div class=\"oh-snippet-tray\"></div>
  <form id=\"{form_id}\" hx-post=\"/chat\" hx-target=\"#{chat_log_id}\" hx-swap=\"beforeend\" method=\"POST\" style=\"display:flex;gap:6px;margin-top:6px;\">
    {hidden_inputs}
    <textarea {field_attrs()} aria-label=\"Message\" name=\"message\" rows=\"3\" placeholder=\"{chat_placeholder}\" style=\"flex:1;\"></textarea>
    <button {button_attrs('send-btn', variant='primary', size='sm', icon_label='Send message')} type=\"submit\" >→</button>
  </form>
</div>
"""

    return HTMLResponse(
        content=panel_html, background=BackgroundTask(_warm_paper_cache, paper_id)
    )


# ---------------------------------------------------------------------------
# PDF proxy: streams a remote PDF so it is same-origin for pdf.js, bypassing CORS
# ---------------------------------------------------------------------------
@router.get("/pdf-proxy", response_class=StreamingResponse)
async def pdf_proxy(
    request: Request, url: str = Query(..., description="Remote PDF URL")
) -> StreamingResponse:  # noqa: D401
    """Stream *url* so the browser treats the PDF as same-origin.

    Supports Range requests so pdf.js can fetch partial chunks. pdf.js loads
    it same-origin, so no CORS header is sent (cross-site pages can't read it).
    """

    # Basic validation – only allow http(s)
    if not url.lower().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Invalid URL scheme")

    # SSRF protection: any public http(s) host is fine for a blind byte
    # stream — papers come from far more domains than the academic
    # allowlist covers, and the old hard-403 made the viewer unusable.
    if not _is_public_http_url(url):
        raise HTTPException(status_code=403, detail="Domain not allowed for proxying")

    # Forward Range / If-Modified-Since so seeking & caching still work
    # identity keeps Content-Length/Content-Range consistent with the bytes
    # we relay (aiohttp would otherwise transparently decompress).
    fwd_headers: dict[str, str] = {"Accept-Encoding": "identity"}
    for h in ("range", "if-modified-since", "if-none-match"):
        if h in request.headers:
            fwd_headers[h] = request.headers[h]

    try:
        upstream = await open_get(_get_proxy_session(), url, headers=fwd_headers)
    except UnsafeURLError as exc:
        logger.info("pdf_proxy_blocked", url=url, reason=str(exc))
        raise HTTPException(
            status_code=403, detail="Domain not allowed for proxying"
        ) from exc
    except _UPSTREAM_ERRORS as exc:
        raise HTTPException(status_code=502, detail="Upstream fetch failed") from exc

    declared = upstream.content_length
    if declared is not None and declared > _PDF_PROXY_MAX_BYTES:
        upstream.release()
        raise HTTPException(status_code=413, detail="Document too large to proxy")

    # Prepare response headers – copy selective safe ones
    resp_headers = {
        "Content-Type": upstream.headers.get("Content-Type", "application/pdf"),
        "Accept-Ranges": upstream.headers.get("Accept-Ranges", "bytes"),
    }
    for h in ("Content-Length", "Content-Range"):
        if upstream.headers.get(h):
            resp_headers[h] = upstream.headers[h]
    # Unknown-length bodies may be aborted at the cap, so never let caches keep them
    resp_headers["Cache-Control"] = (
        "public, max-age=86400" if declared is not None else "no-store"
    )

    async def _body() -> AsyncIterator[bytes]:
        sent = 0
        async for chunk in upstream.content.iter_chunked(64 * 1024):
            sent += len(chunk)
            if sent > _PDF_PROXY_MAX_BYTES:
                logger.info("pdf_proxy_aborted", url=url, cap=_PDF_PROXY_MAX_BYTES)
                # Abort the connection so the client sees a failed transfer, not a
                # complete-looking truncated PDF
                raise ResponseTooLargeError(
                    f"body exceeded {_PDF_PROXY_MAX_BYTES} bytes"
                )
            yield chunk

    # Release the upstream response when streaming finishes (session is pooled)
    async def _cleanup() -> None:
        upstream.release()

    return StreamingResponse(
        _body(),
        status_code=upstream.status,
        headers=resp_headers,
        background=BackgroundTask(_cleanup),
    )


# ---------------------------------------------------------------------------
# HTML proxy: fetches remote pages, strips XFO/CSP and injects <base> so they
# can be embedded side-by-side with chat.
# ---------------------------------------------------------------------------
@router.get("/html-proxy", response_class=HTMLResponse)
async def html_proxy(
    request: Request,
    url: str = Query(..., description="Remote HTML URL"),
    title: str = "",
) -> HTMLResponse:  # noqa: D401
    """Return *url*'s contents with frame-blocking headers removed.

    We download the page server-side, inject a <base> element so relative links
    resolve, and stream it back from our own origin - making it iframe-able in
    the viewer.
    """

    if not url.lower().startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="Invalid URL scheme")

    # SSRF protection: only proxy to allowed academic domains
    if not _is_url_allowed(url):
        raise HTTPException(status_code=403, detail="Domain not allowed for proxying")

    # The allowlist gates the first hop only (doi.org etc. redirect to
    # arbitrary publishers); every hop is still held to public addresses.
    try:
        upstream = await open_get(_get_proxy_session(), url)
    except UnsafeURLError as exc:
        logger.info("html_proxy_blocked", url=url, reason=str(exc))
        raise HTTPException(
            status_code=403, detail="Domain not allowed for proxying"
        ) from exc
    except _UPSTREAM_ERRORS as exc:
        logger.debug("html_source_failed", error=str(exc))
        return await open_copy_pane(request, url=url, title=title)

    try:
        text: str = await text_capped(upstream, _HTML_PROXY_MAX_BYTES)
    except ResponseTooLargeError as exc:
        raise HTTPException(status_code=413, detail="Page too large to proxy") from exc
    except _UPSTREAM_ERRORS as exc:
        logger.debug("html_source_failed", error=str(exc))
        return await open_copy_pane(request, url=url, title=title)
    finally:
        upstream.release()
    if upstream.status >= 400 or is_paywall(text, max_chars=2000, is_html=True):
        return await open_copy_pane(request, url=url, title=title)
    content_type = upstream.headers.get("Content-Type", "text/html")

    # Remove frame-blocking meta CSP/XFO tags to allow embedding
    text = re.sub(
        r"<meta[^>]+http-equiv=[\"']?(?:content-security-policy|x-frame-options)[\"']?[^>]*>",
        "",
        text,
        flags=re.IGNORECASE,
    )

    # Compute base href for relative resources.
    try:
        parsed = urllib.parse.urlparse(str(upstream.url))
        base_href = urllib.parse.urlunparse(parsed._replace(fragment=""))

        if "<base" not in text.lower():
            base_tag = '<base href="' + html.escape(base_href, quote=True) + '">'
            if "<head" in text.lower():
                text = re.sub(
                    r"(<head[^>]*>)",
                    lambda match: match.group(1) + base_tag,
                    text,
                    count=1,
                    flags=re.IGNORECASE,
                )
            else:
                text = base_tag + text
    except Exception:  # noqa: BLE001 – best-effort only
        pass

    return HTMLResponse(
        content=text,
        media_type=content_type.split(";")[0],
        headers={
            "Cache-Control": "public, max-age=3600",
            "X-Frame-Options": "SAMEORIGIN",
            # Remote HTML is rendered in a sandboxed iframe; block scripts at
            # the response layer too so it cannot execute under our origin.
            "Content-Security-Policy": (
                "frame-ancestors 'self'; "
                "frame-src 'self' https: data:; "
                "default-src 'self' https: data: blob:; "
                "style-src 'self' 'unsafe-inline' https:; "
                "font-src 'self' https: data:; "
                "img-src 'self' data: https:; "
                "script-src 'none'; "
                "connect-src 'self' https:;"
            ),
        },
    )


def _reader_storage_key(request: Request, document_url: str) -> str:
    """Private browser marks are partitioned by owner and canonical document."""
    import hashlib

    from services.core.model_prefs import prefs_owner_id

    owner = prefs_owner_id(request)
    if not owner:
        return ""
    document = _resolve_pdf_url(document_url) or document_url
    if urllib.parse.urlparse(document).hostname in {"arxiv.org", "www.arxiv.org"}:
        document = document.removesuffix(".pdf")
    return hashlib.sha256(f"{owner}\n{document}".encode()).hexdigest()[:32]


# paper_id is a URL-style identifier (e.g. https://arxiv.org/abs/…) — needs
# :path so multi-segment ids resolve instead of 404ing.
@router.get("/viewer/{paper_id:path}", response_class=HTMLResponse)
async def viewer_modal(
    request: Request,
    paper_id: str,
    url: str | None = None,
    audience_type: str | None = None,
    model_key: str | None = None,
    title: str | None = None,
    report_id: str | None = Query(None),
) -> HTMLResponse:  # noqa: D401
    """Return a two-pane viewer (PDF or HTML) with side-chat.

    • If *url* ends in `.pdf`, we embed with `<embed>` and mark data-viewer=pdf.
    • Otherwise we treat it as a normal webpage and use a strongly sandboxed
      `<iframe>` so proxied remote HTML cannot execute in our origin.
    • When *url* is omitted we fall back to the existing chat-only modal.
    """

    if paper_id == "topic":
        # Topic chat: left pane is a picker + doc viewer across the report's
        # papers; right pane is the topic-scoped chat. Falls back to the
        # chat-only modal when the report's papers can't be resolved.
        topic_html = await _topic_viewer_html(
            request,
            report_id=report_id,
            title=title,
            audience_type=audience_type,
            model_key=model_key,
        )
        if topic_html is not None:
            return HTMLResponse(content=topic_html)
        return await chat_modal(
            request=request,
            paper_id=paper_id,
            title=title,
            paper_url=None,
            audience_type=audience_type,
            model_key=model_key,
            report_id=report_id,
            topic_id=None,
        )

    if not url:
        # Fallback to chat-only modal delivered via its own endpoint.
        # Must pass explicit None values so we don't forward FastAPI's Query() objects.
        return await chat_modal(
            request=request,
            paper_id=paper_id,
            title=None,
            paper_url=None,
            audience_type=None,
            model_key=None,
            report_id=report_id,
            topic_id=None,
        )

    # --- Canonicalise arXiv/Ar5iv URLs so missing .pdf suffixes or ar5iv stubs still render ---
    canonical_url = url
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.netloc.lower()
        if host.endswith("arxiv.org"):
            if parsed.path.startswith("/pdf/") and not parsed.path.endswith(".pdf"):
                canonical_url = url + ".pdf"
        elif host.endswith("ar5iv.org") or host.endswith("ar5iv.labs.arxiv.org"):
            m = re.match(r"/pdf/([^/?#]+)", parsed.path)
            if m:
                canonical_url = f"https://arxiv.org/pdf/{m.group(1)}.pdf"
    except Exception:  # noqa: BLE001 – best-effort only
        pass

    url = canonical_url

    safe_url = html.escape(url)
    is_pdf = _resolve_pdf_url(url) is not None

    # Reader-mode tabs — the left pane is a swappable slot. Source is the
    # default embed (PDF via pdf.js or proxied HTML); for arXiv papers an
    # ar5iv HTML render is a real reading surface; Text renders the
    # extractor's plain text so paywalled/unrenderable sources still read.
    from services.core.exa_utils import url_utils as _url_utils

    arxiv_id = _url_utils.extract_arxiv_id(url)
    _tab_js = (
        "this.parentNode.querySelectorAll('.viewer-tab')"
        ".forEach(function(b){b.classList.remove('active')});"
        "this.classList.add('active')"
    )
    src_label = "PDF" if is_pdf else "Source"
    tabs = [
        (
            f'<button {button_attrs("viewer-tab active", variant="tab", size="sm")} type="button"  onclick="{_tab_js}"'
            f' hx-get="/doc-pane?url={urllib.parse.quote_plus(url)}"'
            ' hx-target="#doc-pane-slot" hx-swap="innerHTML">'
            f"{src_label}</button>"
        )
    ]
    if arxiv_id:
        ar5iv_url = f"https://ar5iv.labs.arxiv.org/html/{arxiv_id}"
        tabs.append(
            f'<button {button_attrs("viewer-tab", variant="tab", size="sm")} type="button"  onclick="{_tab_js}"'
            f' hx-get="/doc-pane?url={urllib.parse.quote_plus(ar5iv_url)}"'
            ' hx-target="#doc-pane-slot" hx-swap="innerHTML">HTML</button>'
        )
    text_q = (
        f"paper_id={urllib.parse.quote_plus(paper_id)}"
        f"&url={urllib.parse.quote_plus(url)}"
    )
    tabs.append(
        f'<button {button_attrs("viewer-tab", variant="tab", size="sm")} type="button"  onclick="{_tab_js}"'
        f' hx-get="/text-pane?{text_q}"'
        ' hx-target="#doc-pane-slot" hx-swap="innerHTML"'
        ' hx-indicator="#text-loading">Text</button>'
    )
    lesson_query = urllib.parse.urlencode(
        {"paper_id": paper_id} if request.query_params.get("saved") == "1"
        else {"url": url, "topic": title or ""}
    )
    lesson_href = f"/lessons?{html.escape(lesson_query)}"
    tabs.append(f'<a class="viewer-tab" data-reader-lesson href="{lesson_href}">Explain visually</a>')
    if is_pdf:
        tabs.append(
            f'<a class="viewer-tab" data-lesson-page href="{lesson_href}" hidden>Explain this page</a>'
        )
    tabs_html = '<div class="viewer-tabs">' + "".join(tabs) + "</div>"

    # Determine display title – fall back to generic label when no explicit title given.
    display_title = (
        html.escape(title) if title else ("PDF" if is_pdf else "Web") + " Viewer"
    )

    # Build chat-panel URL with optional context parameters
    panel_q = f"/chat-panel?paper_id={urllib.parse.quote_plus(paper_id)}"
    if audience_type:
        panel_q += f"&audience_type={urllib.parse.quote_plus(audience_type)}"
    if model_key:
        panel_q += f"&model_key={urllib.parse.quote_plus(model_key)}"
    if report_id:
        panel_q += f"&report_id={urllib.parse.quote_plus(report_id)}"

    embed_html = _doc_embed(url, title=title or "")
    reader_key = _reader_storage_key(request, url)

    modal_html = f"""
<div class=\"modal\" id=\"viewer-{html.escape(paper_id)}\" role=\"dialog\" aria-label=\"{display_title}\">
  <div class=\"modal-content pdf-viewer\" data-viewer=\"{"pdf" if is_pdf else "html"}\" data-src-url=\"{safe_url}\" data-reader-key=\"{reader_key}\">
    <div class=\"modal-header\">
      <h2><a href=\"{safe_url}\" target=\"_blank\" rel=\"noopener noreferrer\">{display_title}</a></h2>
      <button {button_attrs('save-paper-btn', variant='ghost', size='sm', icon_label='Save to library')}  type=\"button\" title=\"Save to library\"
        data-paper-id=\"{html.escape(paper_id)}\"
        data-paper-title=\"{display_title}\"
        data-paper-url=\"{safe_url}\"
        style=\"margin-right:0.4rem;\">
        <i class=\"fa-regular fa-bookmark\"></i></button>
      <button {button_attrs('modal-close-btn', variant='ghost', size='sm', icon_label='Close modal')}  onclick=\"htmx.find('#modal-container').innerHTML=''\">×</button>
    </div>
    <div class=\"viewer-grid\">
      <div class=\"doc-pane-wrap\">
        {tabs_html}
        <div id=\"doc-pane-slot\">
          {embed_html}
        </div>
        <div id=\"text-loading\" class=\"htmx-indicator\" style=\"padding:0.4rem;color:#888;\">Extracting full text…</div>
      </div>
      <div class=\"chat-column\" hx-get=\"{panel_q}\" hx-trigger=\"load delay:100ms\" hx-target=\"this\" hx-swap=\"innerHTML\" style=\"min-width:320px; max-width:100%; overflow:hidden;\">
        <div class=\"htmx-indicator\" style=\"padding:1rem; color:#888;\">Loading chat…</div>
      </div>
    </div>
  </div>
</div>
"""
    return HTMLResponse(content=modal_html)


async def _topic_papers(request: Request, report_id: str) -> list[tuple[str, str]]:
    """Return [(url, title)] for the signed-in user's report, title fallback to url."""
    try:
        from services.core.model_prefs import prefs_owner_id

        user_id = prefs_owner_id(request)
        if not user_id:
            return []
        from sqlalchemy import select
        from sqlalchemy.orm import selectinload

        from services.persistence.database import database_available, session_scope
        from services.persistence.models import Report

        if not database_available():
            return []
        async for db_session in session_scope():
            report = await db_session.scalar(
                select(Report)
                .where(Report.id == report_id, Report.user_id == user_id)
                .options(selectinload(Report.papers))
            )
            if not report:
                return []
            return [
                (p.url, p.title or p.url)
                for p in report.papers
                if p.url and p.url.lower().startswith(("http://", "https://"))
            ]
        return []  # pragma: no cover - session_scope yields at least once
    except Exception as exc:  # noqa: BLE001
        logger.debug("topic_papers_lookup_failed", error=str(exc))
        return []


def _resolve_pdf_url(url: str) -> str | None:
    """Return a real PDF URL for *url* when one is derivable, else None.

    Paper URLs are usually landing pages (arXiv abs, DOI resolvers), not
    .pdf links — for arXiv-backed papers the PDF is a deterministic URL.
    """
    if url.lower().endswith(".pdf"):
        return url
    from services.core.exa_utils import url_utils as _url_utils

    arxiv_id = _url_utils.extract_arxiv_id(url)
    if arxiv_id:
        return f"https://arxiv.org/pdf/{arxiv_id}"
    return None


def _doc_embed(
    url: str, original: str | None = None, failed: str = "", title: str = ""
) -> str:
    """Viewer-pane markup for a doc URL (pdf.js container or proxied iframe)."""
    pdf_url = _resolve_pdf_url(url)
    if original is not None or (
        urllib.parse.urlparse(url).hostname == "openreview.net"
        and urllib.parse.urlparse(url).path == "/pdf"
    ):
        pdf_url = url
    if pdf_url:
        proxied = f"/pdf-proxy?url={urllib.parse.quote_plus(pdf_url)}"
        return (
            f'<div class="pdf-container" data-pdf-src="{html.escape(proxied)}"'
            ' style="height:100%;min-height:500px"'
            f' data-original-url="{html.escape(original or url, quote=True)}"'
            f' data-failed="{html.escape(failed, quote=True)}"'
            f' data-paper-title="{html.escape(title, quote=True)}"></div>'
            f'<script type="module" src="{static_url("/static/js/pdf-viewer.js")}"></script>'
        )
    proxied = f"/source-pane?url={urllib.parse.quote_plus(url)}&title={urllib.parse.quote_plus(title)}"
    return f'<div hx-get="{html.escape(proxied)}" hx-trigger="load" hx-swap="outerHTML"></div>'


@router.get("/source-pane", response_class=HTMLResponse)
async def source_pane(request: Request, url: str, title: str = "") -> HTMLResponse:
    try:
        result = await html_proxy(request, url, title)
    except HTTPException:
        return HTMLResponse(_source_link(url))
    if result.headers.get("X-Open-Copy"):
        return result
    proxied = "/html-proxy?" + urllib.parse.urlencode({"url": url, "title": title})
    return HTMLResponse(
        f'<iframe id="doc-frame" src="{html.escape(proxied, quote=True)}" '
        'sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox"></iframe>'
        + _source_link(url, unavailable=False)
    )


def _source_link(url: str, *, unavailable: bool = True) -> str:
    safe = html.escape(url, quote=True) if _is_public_http_url(url) else "#"
    message = "No readable open copy was found. " if unavailable else ""
    return (
        f'<div class="paper-text-empty">{message}'
        f'<a {button_attrs("btn-secondary", size="sm")} href="{safe}" target="_blank" '
        'rel="noopener noreferrer">Open at source</a></div>'
    )


@router.get("/open-copy-pane", response_class=HTMLResponse)
async def open_copy_pane(
    request: Request, url: str, failed: str = "", title: str = ""
) -> HTMLResponse:
    if not _is_public_http_url(url):
        raise HTTPException(status_code=403, detail="Domain not allowed for proxying")
    tried = tuple(failed.split("\n")) if failed else (url,)
    for candidate in await open_copy_candidates(url, title, tried):
        tried += (candidate,)
        try:
            upstream = await open_get(_get_proxy_session(), candidate)
            try:
                if upstream.status >= 400:
                    continue
                # Landing pages and publisher denial pages are not PDFs.
                try:
                    header = await upstream.content.readexactly(1024)
                except asyncio.IncompleteReadError as exc:
                    header = exc.partial
                if not header.lstrip().startswith(b"%PDF-"):
                    continue
            finally:
                upstream.release()
        except (*_UPSTREAM_ERRORS, UnsafeURLError):
            continue
        return HTMLResponse(
            _doc_embed(candidate, url, "\n".join(tried), title),
            headers={"X-Open-Copy": "1"},
        )
    return HTMLResponse(_source_link(url), headers={"X-Open-Copy": "1"})


@router.get("/doc-pane", response_class=HTMLResponse)
async def doc_pane(
    request: Request, url: str = Query(..., description="Document URL to render")
) -> HTMLResponse:  # noqa: D401
    """Viewer-pane fragment for the topic picker: pdf container or proxied iframe."""
    # Gate like the pdf-proxy: any public http(s) host may reach the embed —
    # the proxies it delegates to enforce their own rules (pdf-proxy: any
    # public host; html-proxy: academic allowlist).
    if not _is_public_http_url(url):
        raise HTTPException(status_code=403, detail="Domain not allowed for proxying")
    return HTMLResponse(content=_doc_embed(url))


_TEXT_PANE_CAP = 200_000


@router.get("/text-pane", response_class=HTMLResponse)
async def text_pane(
    request: Request,
    paper_id: str = Query(...),
    url: str | None = Query(None),
) -> HTMLResponse:
    """Reader-mode text pane: the extractor's plain text in a clean column.

    Serves papers whose source won't render (paywalled DOIs, html-proxy
    blockers) — extraction runs lazily on first request, then hits cache.
    """
    from services.paper.text_extractor import TextExtractor

    ext = TextExtractor.instance()
    text = await ext.read_full_text(paper_id)
    if text is None and url and _is_url_allowed(url):
        try:
            await ext.ensure_cached(url, paper_id=paper_id)
            text = await ext.read_full_text(paper_id)
        except Exception as exc:  # noqa: BLE001 - degrade to honest message
            logger.warning("text_pane_extract_failed", paper_id=paper_id, err=str(exc))
    if text is None:
        return HTMLResponse(
            "<div class='paper-text-pane'><div class='paper-text-empty'>"
            "Full text isn't available for this paper. The PDF or Source "
            "tab may still work.</div></div>"
        )
    body = html.escape(text[:_TEXT_PANE_CAP])
    return HTMLResponse(
        f"<div class='paper-text-pane'><div class='paper-text-body'>{body}</div></div>"
    )


async def _topic_viewer_html(
    request: Request,
    *,
    report_id: str | None,
    title: str | None,
    audience_type: str | None,
    model_key: str | None,
) -> str | None:
    """Two-pane markup for a topic chat, or None to fall back to chat-only."""
    if not report_id:
        return None
    papers = await _topic_papers(request, report_id)
    if not papers:
        return None

    first_url = html.escape(papers[0][0])
    reader_key = _reader_storage_key(request, papers[0][0])
    display_title = html.escape(title) if title else "Topic chat"
    options = "".join(
        f'<option value="{i}" data-url="{html.escape(u)}" '
        f'data-reader-key="{_reader_storage_key(request, u)}">{html.escape(t)}</option>'
        for i, (u, t) in enumerate(papers)
    )

    panel_q = (
        f"/chat-panel?paper_id=topic&report_id={urllib.parse.quote_plus(report_id)}"
    )
    if audience_type:
        panel_q += f"&audience_type={urllib.parse.quote_plus(audience_type)}"
    if model_key:
        panel_q += f"&model_key={urllib.parse.quote_plus(model_key)}"

    return f"""
<div class=\"modal\" id=\"viewer-topic\">
  <div class=\"modal-content pdf-viewer\" data-viewer=\"topic\" data-reader-key=\"{reader_key}\">
    <div class=\"modal-header\">
      <h2>{display_title}</h2>
      <button {button_attrs('modal-close-btn', variant='ghost', size='sm', icon_label='Close modal')}  onclick=\"htmx.find('#modal-container').innerHTML=''\">×</button>
    </div>
    <div class=\"viewer-grid\">
      <div class=\"doc-pane-wrap\" style=\"display:flex;flex-direction:column;min-width:0;\">
        <select {field_attrs('topic-paper-select')} aria-label=\"Paper to read\" id=\"topic-paper-select\" style=\"margin:0 0 6px;max-width:100%;\"
          onchange=\"var u=this.options[this.selectedIndex].dataset.url;var l=document.getElementById('topic-doc-link');if(l){{l.href=u;l.textContent=this.options[this.selectedIndex].text;}}htmx.ajax('GET','/doc-pane?url='+encodeURIComponent(u),{{target:'#doc-pane',swap:'innerHTML'}})\">
          {options}
        </select>
        <div style=\"font-size:0.8rem;margin:0 0 6px;\"><a id=\"topic-doc-link\" href=\"{first_url}\" target=\"_blank\" rel=\"noopener noreferrer\" style=\"color:#888;\">{html.escape(papers[0][1])}</a></div>
        <div id=\"doc-pane\" class=\"doc-pane\" style=\"flex:1;min-height:0;\" hx-get=\"/doc-pane?url={urllib.parse.quote_plus(papers[0][0])}\" hx-trigger=\"load\" hx-swap=\"innerHTML\">
          <div class=\"htmx-indicator\" style=\"padding:1rem;color:#888;\">Loading document…</div>
        </div>
      </div>
      <div class=\"chat-column\" hx-get=\"{panel_q}\" hx-trigger=\"load delay:100ms\" hx-target=\"this\" hx-swap=\"innerHTML\" style=\"min-width:320px; max-width:100%; overflow:hidden;\">
        <div class=\"htmx-indicator\" style=\"padding:1rem; color:#888;\">Loading chat…</div>
      </div>
    </div>
  </div>
</div>
"""


async def viewer_page(
    request: Request,
    paper_id: str,
    url: str = Query(..., description="Document URL (pdf/html)"),
) -> HTMLResponse:
    """Standalone **full** HTML page that renders the viewer+chat immediately.

    This avoids any dependency on HTMX - handy for quick debugging or when the
    CDN is blocked. It simply reuses the existing `viewer_modal` handler to
    construct the split-view markup, then inserts that into a minimal page
    shell that loads the global CSS.
    """

    # Re-use the existing modal generator so we keep behaviour in one place.
    modal_resp: HTMLResponse = await viewer_modal(request, paper_id, url)
    modal_html: str = bytes(modal_resp.body).decode()

    # Basic shell. We *do* need HTMX so the right-hand chat panel loads via
    # `hx-get` once the page finishes rendering.
    full_html = f"""<!DOCTYPE html>
<html lang=\"en\">
  <head>
    <meta charset=\"utf-8\"/>
    <title>Viewer test</title>
    <link rel=\"stylesheet\" href=\"/static/css/modal.css\"/>
    <link rel=\"stylesheet\" href=\"/static/css/forms.css\"/>
    <link rel=\"stylesheet\" href=\"/static/css/controls.css\"/>
    <script src="/static/js/controls.js"></script>
    <script src="https://unpkg.com/htmx.org@1.9.10"></script>
    <!-- Minimal chat stack: SSE pool & stream logic -->
    <script src="/static/js/htmx-sse-pool.js"></script>
    <script type="module" src="/static/js/chat/stream.js"></script>
    <style>html,body{{margin:0;padding:0;}}</style>
  </head>
  <body>
    {modal_html}
  </body>
</html>"""

    return HTMLResponse(content=full_html)
