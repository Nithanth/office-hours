import base64
from io import BytesIO
from pathlib import Path

import pytest
import quickjs
from manim import Camera
from PIL import Image
from pydantic import ValidationError

from services.lessons.canvas import CanvasProgram, source_layers
from services.lessons.direction import CanvasScene, PlannedScene
from services.lessons.illustration import cue_times
from services.lessons.speech import Speech
from services.lessons.storyboard import Board


def test_registered_crop_drives_both_probe_and_measured_profile() -> None:
    page = Image.new("RGB", (100, 50), "white")
    page.paste("black", (50, 0, 100, 50))
    buf = BytesIO()
    page.save(buf, "JPEG")
    image = "data:image/jpeg;base64," + base64.b64encode(buf.getvalue()).decode()
    plate = CanvasScene.model_validate(
        {
            "type": "canvas",
            "heading": "Probe",
            "images": [{"crop": [0, 0, 1, 1], "place": [0.1, 0.1, 0.9, 0.9]}],
            "cues": ["Start", "Finish"],
            "draw": "dot(...at(0,p(0),0.5));dot(0.5,sample(0,p(0),0.5),'blue');",
        }
    )
    scene = PlannedScene(
        title="Cross the boundary",
        source="Paper page 1",
        cue="Start",
        narration="Start on the left. Finish on the right.",
        panels=[plate],
    )
    with pytest.raises(ValidationError, match="cited page"):
        Board(scenes=[scene])
    board = Board(scenes=[scene], source_pages={scene.source: image})
    assert Board.model_validate_json(board.model_dump_json()).model_dump() == board.model_dump()
    camera = Camera(pixel_width=320, pixel_height=180)
    layers = source_layers(camera, plate, image)
    program = CanvasProgram(plate.draw, layers)
    left, white = program.frame([0, 0])
    right, black = program.frame([1, 0])
    assert left[1] < right[1] and left[2] == right[2] == pytest.approx(0.5)
    assert white[2] == 1 and black[2] == 0
    scan = CanvasProgram("scan(0,[0,0.5],[1,0.5],[0.1,0.2,0.9,0.8],p(0));", layers)
    _, trace, probe, tip = scan.frame([0.75])
    assert trace[0] == "path" and tip[0] == "dot" and probe[0] == "dot"
    assert trace[1][-1] == pytest.approx(tip[1:3])
    assert tip[1:3] == pytest.approx((0.7, 0.8))
    assert probe[1] == pytest.approx(left[1] + 0.75 * (right[1] - left[1]))


def test_program_limits_frames_and_execution_time() -> None:
    with pytest.raises(ValidationError):
        CanvasProgram("dot(12,0);", []).frame([0, 0])
    with pytest.raises(quickjs.JSException):
        CanvasProgram("while(true){}", []).frame([0, 0])


def test_repeat_cues_follow_the_recorded_occurrence() -> None:
    narration = "Watch it fall. Watch it rise."
    words = [(w, float(i), float(i + 1)) for i, w in enumerate(narration.split())]
    assert cue_times(["Watch it", "Watch it"], Speech(Path("unused"), 6, words), narration, 6) == [
        0,
        3,
    ]
