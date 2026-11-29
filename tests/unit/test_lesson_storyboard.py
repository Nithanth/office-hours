"""Verify user edits cannot produce invalid layer geometry or comparison scales."""

import pytest
from pydantic import ValidationError

from services.lessons.storyboard import Scene


def test_network_accepts_variable_layers_and_one_based_dropped_units() -> None:
    scene = Scene(
        kind="network",
        title="Dropout",
        narration="Trace the remaining wires.",
        source="PDF page 2",
        labels=["Inputs", "Hidden", "Output"],
        values=[5, 3, 1],
        dropped=[1, 9],
    )
    assert scene.values == [5, 3, 1]


@pytest.mark.parametrize(
    ("kind", "values", "dropped"),
    [
        ("network", [2.5, 3], []),
        ("network", [2, 3], [6]),
        ("comparison", [0, 0], []),
        ("comparison", [1], []),
        ("sequence", [], [1]),
    ],
)
def test_invalid_edits_are_rejected(kind: str, values: list[float], dropped: list[int]) -> None:
    with pytest.raises(ValidationError):
        Scene.model_validate(
            dict(
                kind=kind,
                title="Scene",
                narration="Follow the arrows.",
                source="Topic overview",
                labels=["A", "B"],
                values=values,
                dropped=dropped,
            )
        )


@pytest.mark.parametrize(
    "panel",
    [
        {
            "type": "lines",
            "x_label": "Step",
            "x": [1, 0],
            "series": [{"label": "Loss", "values": [2, 1]}],
        },
        {"type": "network", "layers": [1, 2, 1], "masked": [5]},
        {
            "type": "diagram",
            "nodes": [{"label": "A", "position": [0, 0]}, {"label": "B", "position": [1, 1]}],
            "arrows": [[1, 3]],
        },
        {"type": "bars", "labels": ["A", "B"], "values": [2, 1], "after": [0]},
    ],
)
def test_manim_rejects_inconsistent_geometry_before_render(panel: dict) -> None:
    from services.lessons.direction import ManimScene

    with pytest.raises(ValidationError):
        ManimScene.model_validate(
            {
                "title": "Read the graphic",
                "source": "PDF page 2",
                "narration": "Follow the change.",
                "panels": [{"heading": "Example", **panel}],
            }
        )


@pytest.mark.parametrize(
    ("tail", "expected_tail"),
    [
        (" Cue: 'Look at the mean.'", ""),
        (" Cue: a different phrase.", " Cue: a different phrase."),
    ],
)
def test_recording_omits_only_a_duplicate_production_cue(tail: str, expected_tail: str) -> None:
    from services.lessons.direction import PlannedScene

    spoken = "The two values average to four."
    scene = PlannedScene.model_validate(
        {
            "title": "Expected contribution",
            "source": "Page 3",
            "narration": spoken + tail,
            "cue": "Look at the mean.",
            "panels": [{"type": "bars", "heading": "Mean", "labels": ["Wire"], "values": [4]}],
        }
    )
    assert scene.narration == spoken + expected_tail


def test_illustration_requires_named_endpoints_and_a_route_for_flow() -> None:
    from services.lessons.direction import Illustration

    plan = {
        "type": "illustration",
        "heading": "Follow the signal",
        "objects": [
            {"id": "a", "kind": "node", "points": [[0.2, 0.5]]},
            {"id": "b", "kind": "node", "points": [[0.8, 0.5]]},
            {"id": "wire", "kind": "wire", "between": ["a", "b"]},
        ],
        "beats": [
            {"cue": "signal moves", "flow": ["wire"]},
            {"cue": "unit vanishes", "hide": ["b"]},
        ],
    }
    assert len(Illustration.model_validate(plan).beats) == 2
    with pytest.raises(ValidationError, match="Flow needs"):
        Illustration.model_validate(
            {**plan, "beats": [plan["beats"][0], {"cue": "arrives", "flow": ["a"]}]}
        )
    with pytest.raises(ValidationError, match="wire endpoints"):
        Illustration.model_validate(
            {
                **plan,
                "objects": [
                    *plan["objects"][:2],
                    {"id": "wire", "kind": "wire", "between": ["a", "missing"]},
                ],
            }
        )


def test_field_trace_and_tangent_use_the_displayed_brightness_function() -> None:
    import numpy as np

    from services.lessons.direction import SampledField
    from services.lessons.field_values import field_value

    plate = SampledField.model_validate(
        {
            "type": "sampled_field",
            "heading": "A coordinate between samples",
            "terms": [{"amplitude": 1, "fx": 1, "fy": 0}],
            "start_x": 0,
            "y": 0.5,
            "sweeps": [
                {"cue": "trace", "mode": "trace", "to_x": 1},
                {"cue": "slope", "mode": "slope", "to_x": 0.5},
            ],
        }
    )
    x = np.array([0.0, 0.25, 0.5])
    y = np.asarray(0.5)
    assert field_value(plate, x, y) == pytest.approx([0.5, 1.0, 0.5])
    assert field_value(plate, x, y, derivative=True) == pytest.approx(
        [np.pi, 0.0, -np.pi], abs=1e-12
    )


def test_equation_only_beat_and_fraction_survive_editor_round_trip() -> None:
    from services.lessons.direction import Illustration

    data = {
        "type": "illustration",
        "heading": "A moving viewpoint",
        "objects": [
            {"id": "observer", "kind": "node", "points": [[0.2, 0.4]]},
            {"id": "star", "kind": "node", "points": [[0.7, 0.9]]},
        ],
        "beats": [
            {"cue": "watch the star", "highlight": ["star"]},
            {
                "cue": "the reciprocal",
                "equation": ["d", "=", {"numerator": "1", "denominator": "p"}],
            },
        ],
    }
    plate = Illustration.model_validate(data)
    assert Illustration.model_validate_json(plate.model_dump_json()) == plate


def test_generated_equations_reject_literal_latex() -> None:
    from services.lessons.direction import PlannedScene

    panel = {
        "type": "illustration",
        "heading": "Rise over run",
        "objects": [
            {"id": "a", "kind": "node", "points": [[0.2, 0.3]]},
            {"id": "b", "kind": "node", "points": [[0.7, 0.9]]},
        ],
        "beats": [
            {"cue": "Now", "highlight": ["a"]},
            {
                "cue": "take the ratio",
                "equation": [{"numerator": r"\Delta y", "denominator": "Δx"}],
            },
        ],
    }
    with pytest.raises(ValidationError, match="Use Unicode"):
        PlannedScene.model_validate(
            {
                "title": "Slope",
                "narration": "Now take the ratio.",
                "source": "S1",
                "cue": "take the ratio",
                "panels": [panel],
            }
        )


def test_finished_lesson_duration_boundary() -> None:
    from services.lessons.duration import LessonTooLong, check_duration

    check_duration(240)
    with pytest.raises(LessonTooLong):
        check_duration(240.001)


def test_an_object_must_be_visible_before_it_travels() -> None:
    from services.lessons.direction import Illustration

    diagram = {
        "type": "illustration",
        "heading": "Follow a vote",
        "objects": [
            {"kind": "node", "id": "server", "points": [[0.2, 0.5]]},
            {
                "kind": "region",
                "id": "ballot",
                "points": [[0, 0], [0.1, 0], [0.1, 0.1]],
                "visible": False,
            },
        ],
        "beats": [
            {"cue": "Move", "move": [{"object": "ballot", "to": [0.8, 0.5]}]},
            {"cue": "Show", "show": ["ballot"]},
        ],
    }
    with pytest.raises(ValueError, match="visible object"):
        Illustration.model_validate(diagram)
    diagram["beats"].reverse()
    assert Illustration.model_validate(diagram).beats[1].move[0].object == "ballot"
