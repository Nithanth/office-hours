# Office Hours

![CI](https://github.com/Nithanth/office-hours/actions/workflows/ci.yml/badge.svg)

A research paper assistant. Search the literature, read the full text, generate cited reports, chat with a paper's content, and organize everything into topic pages. Optional Notion sync mirrors papers, topics, and reports into a workspace and answers comments there.

## Demo

![Office Hours demo](static/images/OfficeHoursDemo.gif)

## Stack

- FastAPI + FastHTML server-rendered UI, HTMX/SSE for dynamic updates
- Exa for paper search; Semantic Scholar and OpenAlex for author metadata
- LLM calls routed through Gemini, Anthropic, OpenAI, Together, xAI, or OpenRouter
- Postgres via SQLAlchemy + Alembic for accounts and the library; runs without a database in demo mode
- LanceDB + sentence-transformers for embeddings and retrieval
- Notion API for the optional workspace sync

## Setup

Required env vars: `EXA_API_KEY` and `OPENROUTER_API_KEY` (the default model tiers all route through OpenRouter; other provider keys are only needed if you override the models). For demo mode, comment out the placeholder `DATABASE_URL` that `.env.example` ships. The full list is in `.env.example`.

### Docker

```bash
cp .env.example .env   # fill in keys
docker-compose up --build
```

The app is on http://localhost:8000.

### Local dev

Manim needs Cairo, Pango and pkg-config at build time. On Ubuntu or Debian, install them with `sudo apt-get install libcairo2-dev libpango1.0-dev pkg-config ffmpeg fonts-dejavu-core` before syncing Python dependencies.

```bash
uv sync --extra dev    # or: python -m venv .venv && .venv/bin/pip install .
cp .env.example .env
./dev.sh               # uvicorn on $PORT, default 8000
```

Run `uv tool install pre-commit && pre-commit install` after cloning to get the ruff/black/mypy hooks (`pip install pre-commit` works too).

### Visual explainers

Choose **Explain visually** from a paper, or click its figure caption in the PDF reader and choose **Explain Figure** to start on that page. Use **Create lesson** to plan and render in one step, or **Preview storyboard** to edit the scenes first. For PDFs, the planner searches the first 96 pages and reads up to three relevant pages with their figures. Choose a starting page to use a consecutive window instead.

Choose **Make visual briefing** from a saved report to use its text and up to three linked papers. In a topic’s **Lessons** tab, revisit recent videos or create a lesson by entering a question and choosing the latest report or up to three papers. For a saved paper, recent questions can guide the lesson when the focus is blank.

The director starts with a concrete example, builds a visual explanation, and aims for about 90 seconds. It can introduce a spoken equation over the illustration, then replace its terms as the example changes. It can show a cropped figure from a cited PDF page and enlarge a detail on a spoken cue. It can also trace a route on the figure, move or rotate objects, and draw the trajectory of a marked point as the object moves. Select **Try the rolling wheel** in the standalone studio for a ready-to-render example. It reviews draft frames before recording. The MP4 includes English captions and has a four-minute limit. If the recorded narration is too long, shorten the storyboard and render it again.

The default director uses the Standard model on OpenRouter. For an operator-hosted vision model, set `LESSON_PLANNER_URL` to its OpenAI-compatible chat completions endpoint and `LESSON_PLANNER_MODEL` to its model ID. The endpoint must support image inputs and JSON schema responses. For ElevenLabs Brian narration, configure `ELEVENLABS_API_KEY` or point `ELEVENLABS_API_KEY_FILE` at a mounted secret. Without either setting the renderer uses the system voice.

### Persistence and multi-user mode

Without `DATABASE_URL` the app runs in single-user demo mode (note `.env.example` sets a placeholder value, so clear or comment it if you want demo mode). To enable accounts and the saved library:

1. Set `DATABASE_URL` (Postgres) and `OH_SECRET_ENCRYPTION_KEY`:
   `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
2. Configure Google OAuth with callback `${AUTH_REDIRECT_BASE_URL}/auth/google/callback`.
3. Optionally configure Notion OAuth with callback `${AUTH_REDIRECT_BASE_URL}/integrations/notion/callback`.
4. `alembic upgrade head`
5. `REQUIRE_LOGIN=1` to gate routes to signed-in users.

## Deployment

Runs on Railway. The Dockerfile CMD runs migrations then serves uvicorn (`alembic upgrade head && uvicorn main:app --port $PORT`). Attach a custom domain under the service's Settings → Public Networking.

## Tests

```bash
pytest
```

`tests/unit` covers services, `tests/e2e` covers the query router with providers stubbed.
