import json

import fitz
import pytest

from services.lessons import planner
from services.lessons.page_selection import page_index


def paper() -> bytes:
    with fitz.open() as doc:
        for text in [
            "Scope",
            "Previous work",
            "Study setup",
            "Measurements",
            "A hinged joint locks under load.",
        ]:
            doc.new_page().insert_text((70, 100), text)
        return doc.tobytes()


@pytest.mark.asyncio
async def test_automatic_and_manual_source_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = paper()
    monkeypatch.setattr(planner.config, "LESSON_PLANNER_URL", "http://local-model")

    async def pick(session, endpoint, key, payload):
        assert "hinged joint" in payload["messages"][1]["content"]
        return json.dumps({"pages": [5]})

    monkeypatch.setattr(planner, "completion", pick)
    content, refs = await planner.evidence("", pdf, None, "How does the hinged joint lock?")
    assert refs == ["PDF page 5"]
    assert content[0]["text"].startswith("PDF page 5\nA hinged joint")
    assert content[1]["type"] == "image_url"
    _, refs = await planner.evidence("", pdf, 1)
    assert refs == ["PDF page 1", "PDF page 2", "PDF page 3"]


def test_fallback_ranks_relevant_pages_and_preserves_physical_page_numbers() -> None:
    fallback, index = page_index(paper(), "hinged joint")
    assert 5 in fallback
    assert "hinged joint" in index[5]


@pytest.mark.asyncio
async def test_unlisted_page_numbers_fall_back_to_local_passage_ranking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(planner.config, "LESSON_PLANNER_URL", "http://local-model")

    async def invalid(*args):
        return '{"pages":[200]}'

    monkeypatch.setattr(planner, "completion", invalid)
    chosen = await planner.select_pages(paper(), "hinged joint")
    assert 5 in chosen
    assert 200 not in chosen


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_field", ["source", "comparison"])
async def test_teaching_brief_retries_an_unsupported_source(
    monkeypatch: pytest.MonkeyPatch,
    invalid_field: str,
) -> None:
    import aiohttp

    sources = iter(["S19", "S2"])

    async def brief(*args):
        key = next(sources)
        return json.dumps(
            {
                "source": key if invalid_field == "source" else "S2",
                "comparison": {
                    "source": key if invalid_field == "comparison" else "S2",
                    "change": "Load the joint",
                    "shared_conditions": "Same hinge",
                    "observation": "Angle stops increasing",
                    "scope": "This joint under the tested load",
                },
                "answer": "A joint locks.",
                "distinguishing_detail": "Load changes the joint angle.",
                "visual_test": "Follow the angle under load.",
            }
        )

    monkeypatch.setattr(planner, "completion", brief)
    async with aiohttp.ClientSession() as session:
        result = await planner.teaching_brief(session, "", None, "model", [], {"S2": "PDF page 5"})
    assert result.source == "S2"
    assert result.comparison and result.comparison.source == "S2"


@pytest.mark.asyncio
async def test_malformed_review_is_retried_without_changing_the_film(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import aiohttp

    board = planner.FilmPlan.model_validate(
        {
            "scenes": [
                {
                    "title": "The hinge",
                    "source": "S1",
                    "cue": "load",
                    "narration": "The load locks the hinge.",
                    "panels": [
                        {
                            "type": "diagram",
                            "heading": "The hinge",
                            "nodes": [
                                {"label": "Hinge", "position": [0.3, 0.5]},
                                {"label": "Load", "position": [0.7, 0.5]},
                            ],
                            "arrows": [[2, 1]],
                        }
                    ],
                }
            ]
        }
    )
    results = iter(
        [
            "",
            '{"checks":["The source arrow points into the joint."],"issue":"The motion reverses the load direction."}',
        ]
    )

    async def review(*args):
        return next(results)

    monkeypatch.setattr(planner, "completion", review)
    async with aiohttp.ClientSession() as session:
        issue = await planner.factual_issue(
            session, "", None, "model", [], {"S1": "PDF page 5"}, board
        )
    assert issue == "The motion reverses the load direction."
