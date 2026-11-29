import base64
from io import BytesIO

import pytest
from PIL import Image
from pydantic import ValidationError

from services.lessons.direction import PaperFigure
from services.lessons.figure_images import read_page, review_crops
from services.lessons.storyboard import Board


def figure_board() -> dict:
    return {
        "scenes": [
            {
                "kind": "manim",
                "title": "Two bands",
                "source": "PDF page 4",
                "narration": "Follow the lower strip.",
                "cue": "lower strip",
                "panels": [
                    {
                        "type": "paper_figure",
                        "heading": "Two bands",
                        "crop": [0.5, 0, 1, 1],
                        "detail": [0, 0.5, 1, 1],
                    }
                ],
            }
        ]
    }


def test_nested_detail_keeps_the_source_orientation():
    image = Image.new("RGB", (200, 200), "white")
    image.paste("red", (100, 0, 200, 100))
    image.paste("blue", (100, 100, 200, 200))
    buf = BytesIO()
    image.save(buf, "JPEG")
    data = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    board = Board.model_validate({**figure_board(), "source_pages": {"PDF page 4": data}})
    panel = board.scenes[0].panels[0]
    assert isinstance(panel, PaperFigure)
    overview, detail = [read_page(view) for view in review_crops(data, panel)]
    assert overview.size == (100, 200)
    assert detail.size == (100, 100)
    assert detail.getpixel((50, 50))[2] > 240


@pytest.mark.parametrize(
    "pages",
    [{}, {"PDF page 4": "file:///unavailable"}, {"PDF page 4": "data:image/jpeg;base64,YWJj"}],
)
def test_render_requires_a_readable_inline_image_for_the_cited_page(pages):
    with pytest.raises(ValidationError):
        Board.model_validate({**figure_board(), "source_pages": pages})


def test_inverted_figure_bounds_are_rejected():
    with pytest.raises(ValidationError):
        PaperFigure(type="paper_figure", heading="Two bands", crop=(0.8, 0, 0.2, 1))


def test_full_page_detail_keeps_the_overview():
    panel = PaperFigure(
        type="paper_figure",
        heading="Complete diagram",
        crop=(0.2, 0.1, 0.8, 0.4),
        detail=(0, 0, 1, 1),
    )
    assert panel.detail is None


@pytest.mark.asyncio
async def test_director_must_keep_the_source_figure_selected_by_the_brief(monkeypatch):
    import json

    from services.lessons import planner

    buf = BytesIO()
    Image.new("RGB", (200, 200), "white").save(buf, "JPEG")
    data = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    source = "Paper · PDF page 4"
    scene = {**figure_board()["scenes"][0], "source": "S1"}
    wrong = {
        **scene,
        "panels": [{"type": "bars", "heading": "A count", "labels": ["A"], "values": [1]}],
    }
    replies = iter(
        [
            {
                "source": "S1",
                "figure_source": "S1",
                "answer": "Two bands",
                "distinguishing_detail": "Lower band is blue",
                "visual_test": "Compare the two bands.",
            },
            {"scenes": [wrong]},
            {"scenes": [scene]},
            {"scenes": [scene]},
            {"checks": ["The lower band matches."], "issue": ""},
        ]
    )
    corrections = []

    async def complete(session, endpoint, key, payload):
        last = payload["messages"][-1]["content"]
        if isinstance(last, str):
            corrections.append(last)
        return json.dumps(next(replies))

    async def draft(board, pages):
        assert pages == {"S1": data}
        return []

    monkeypatch.setattr(planner.config, "LESSON_PLANNER_URL", "http://local-model")
    monkeypatch.setattr(planner, "completion", complete)
    monkeypatch.setattr(planner, "draft_review", draft)
    result = await planner.plan(
        "Show the original figure", "", b"", None, library_material=([], [source], {source: data})
    )
    assert any("Show the actual artwork" in instruction for instruction in corrections)
    assert result.scenes[0].source == source
    assert isinstance(result.scenes[0].panels[0], PaperFigure)
