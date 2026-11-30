"""Stage a director-authored illustration on a shared canvas, timed to spoken phrases."""

import textwrap
from collections.abc import Callable
from functools import partial

import numpy as np
from manim import (
    DOWN,
    RIGHT,
    Animation,
    Circle,
    Create,
    Dot,
    FadeIn,
    FadeOut,
    Indicate,
    LaggedStart,
    Line,
    Mobject,
    ReplacementTransform,
    Scene,
    ShowPassingFlash,
    UpdateFromAlphaFunc,
    VGroup,
    VMobject,
    linear,
)

from services.lessons.direction import (
    IllustratedObject,
    Illustration,
    ObjectMove,
    Position,
    Quotient,
)
from services.lessons.graphics import BACKGROUND, BLUE, GOLD, MINT, MUTED, PAPER, text
from services.lessons.speech import Speech

INK = {"mint": MINT, "gold": GOLD, "blue": BLUE, "coral": "#F58F80", "paper": PAPER, "muted": MUTED}


def position(xy: tuple[float, float]) -> np.ndarray:
    return np.array([(xy[0] - 0.5) * 12.4, (xy[1] - 0.5) * 5.05 - 0.03, 0.0])


def caption(value: str, x: float, y: float, size: int, width: float, color: str) -> VMobject:
    label: VMobject = text(textwrap.fill(value, width=23), x, y, size, width, color)
    # Keep annotations inside the canvas even when their anchor sits on a boundary.
    label.shift(
        np.array(
            [max(0.0, -6.7 - label.get_left()[0]) - max(0.0, label.get_right()[0] - 6.7), 0, 0]
        )
    )
    return label


def glyph(obj: IllustratedObject, nodes: dict[str, np.ndarray]) -> VMobject:
    ink = INK[obj.color]
    pts = [position(p) for p in obj.points]
    if obj.kind == "wire":
        assert obj.between
        a, b = obj.between
        return Line(nodes[a], nodes[b], color=ink, stroke_width=3, stroke_opacity=0.65).set_z_index(
            1
        )
    if obj.kind == "label":
        label = caption(obj.label, pts[0][0], pts[0][1], 28, 3.4, ink)
        return label.set_z_index(8)
    if obj.kind == "node":
        x, y = pts[0][:2]
        group = VGroup(
            Circle(
                radius=0.22, color=ink, stroke_width=2.5, fill_color=BACKGROUND, fill_opacity=1
            ).move_to(pts[0]),
            Dot(pts[0], radius=0.10, color=ink),
        )
        if obj.label:
            name = caption(obj.label, x, y - 0.44, 22, 2.3, ink)
            name.add_background_rectangle(color=BACKGROUND, opacity=0.94, buff=0.04)
            group.add(name)
        return group.set_z_index(6)
    path = VMobject(color=ink, stroke_width=4)
    if obj.kind == "region":
        pts.append(pts[0])
    if obj.smooth:
        path.set_points_smoothly(pts)
    else:
        path.set_points_as_corners(pts)
    if obj.kind == "region":
        path.set_fill(ink, opacity=0.45 if obj.smooth else 0.22)
    return path.set_z_index(2)


def cue_times(cues: list[str], speech: Speech, narration: str, seconds: float) -> list[float]:
    times: list[float] = []
    start = 0
    for i, cue in enumerate(cues):
        offset = narration.casefold().find(cue.casefold(), start)
        if offset >= 0:
            t = (
                speech.cue_time(narration, cue, start)
                if speech.words
                else seconds * offset / max(len(narration), 1)
            )
            start = offset + len(cue)
        else:
            t = seconds * (i + 0.5) / len(cues)
        gap = min(1.1, seconds / (len(cues) * 2))
        times.append(min(max(t, times[-1] + gap if times else 0), seconds - gap * (len(cues) - i)))
    return times


def equation_line(terms: list[str | Quotient]) -> VGroup:
    glyphs = VGroup()
    for term in terms:
        if isinstance(term, str):
            glyphs.add(text(term, 0, 0, 34, 6.0, GOLD, serif=True))
        else:
            top = text(term.numerator, 0, 0, 28, 5.0, GOLD, serif=True)
            bottom = text(term.denominator, 0, 0, 28, 5.0, GOLD, serif=True)
            width = max(top.width, bottom.width) + 0.15
            rule = Line(color=GOLD).set_length(width)
            glyphs.add(VGroup(top, rule, bottom).arrange(DOWN, buff=0.07))
    glyphs.arrange(RIGHT, buff=0.14)
    glyphs.scale(min(1.0, 11.8 / glyphs.width, 0.85 / glyphs.height))
    return glyphs.move_to((0, -2.6, 0))


def travel(
    item: VMobject, anchor: np.ndarray, move: ObjectMove, canvas: Callable[[Position], np.ndarray]
) -> tuple[list[Animation], Dot | None]:
    """Translate and rotate a rigid object. The pen samples the same pose as the artwork."""
    original = item.copy()
    destination = canvas(move.to)
    controls = [canvas(xy) for xy in move.controls] if move.controls else []

    def center(t: float) -> np.ndarray:
        u = 1 - t
        if controls:
            return (
                u**3 * anchor
                + 3 * u * u * t * controls[0]
                + 3 * u * t * t * controls[1]
                + t**3 * destination
            )
        return u * anchor + t * destination

    def pose(mob: Mobject, t: float = 0.0) -> None:
        mob.become(original)
        if move.turns:
            mob.rotate(t * move.turns * 2 * np.pi, about_point=anchor)
        mob.shift(center(t) - anchor)

    motions: list[Animation] = [UpdateFromAlphaFunc(item, pose, rate_func=linear)]
    if move.ink is None:
        return motions, None
    dx, dy, _ = canvas(move.ink) - anchor

    def tip(t: float) -> np.ndarray:
        angle = t * move.turns * 2 * np.pi
        c, s = np.cos(angle), np.sin(angle)
        return np.asarray(center(t) + np.array([dx * c - dy * s, dx * s + dy * c, 0]))

    curve = VMobject(color=GOLD, stroke_width=4).set_z_index(4)
    curve.set_points_as_corners([tip(t) for t in np.linspace(0, 1, 161)])
    pen = Dot(tip(0), radius=0.077, color=GOLD).set_z_index(9)

    def guide(dot: Mobject, t: float = 0.0) -> None:
        dot.move_to(tip(t))

    motions.extend(
        [
            Create(curve, rate_func=linear),
            UpdateFromAlphaFunc(pen, guide, rate_func=linear),
        ]
    )
    return motions, pen


def stage(
    scene: Scene, plate: Illustration, speech: Speech, narration: str, seconds: float
) -> None:
    nodes = {o.id: position(o.points[0]) for o in plate.objects if o.kind == "node"}
    objects = {o.id: glyph(o, nodes) for o in plate.objects}
    equation: VGroup | None = None
    with_equations = any(beat.equation for beat in plate.beats)
    if with_equations:
        VGroup(*objects.values()).scale(0.78, about_point=np.zeros(3)).shift((0, 0.55, 0))

    def canvas(xy: tuple[float, float]) -> np.ndarray:
        p = position(xy)
        return p * 0.78 + np.array([0, 0.55, 0]) if with_equations else p

    moving_ids = {m.object for beat in plate.beats for m in beat.move}

    def attach(a: str, b: str, line: Mobject) -> None:
        assert isinstance(line, VMobject)
        line.set_points_as_corners([objects[a][0].get_center(), objects[b][0].get_center()])

    for obj in plate.objects:
        if obj.between and moving_ids.intersection(obj.between):
            objects[obj.id].add_updater(partial(attach, *obj.between))
    # Highlight the node itself; tinting its caption backdrop obscures the lettering.
    highlights = {
        o.id: objects[o.id][:2] if o.kind == "node" else objects[o.id] for o in plate.objects
    }
    active = {o.id for o in plate.objects if o.visible}

    def visible() -> set[str]:
        return {
            o.id
            for o in plate.objects
            if o.id in active and (o.kind != "wire" or set(o.between or ()) <= active)
        }

    pens: dict[str, Dot] = {}
    on_stage = visible()
    frame = 1 / float(scene.camera.frame_rate)
    # Unmatched or edited phrases keep their sequence using a proportional time slot.
    times = cue_times([beat.cue for beat in plate.beats], speech, narration, seconds)
    scene.add(*(objects[k] for k in objects if k in on_stage))
    for i, beat in enumerate(plate.beats):
        if times[i] - scene.time >= frame:
            scene.wait(times[i] - scene.time)
        active.difference_update(beat.hide)
        active.update(beat.show)
        if beat.morph:
            active.discard(beat.morph[0])
            active.add(beat.morph[1])
        following = visible()
        entered, exited = following - on_stage, on_stage - following
        motions: list[Animation] = []
        for key in exited | {m.object for m in beat.move}:
            if key in pens:
                scene.remove(pens.pop(key))
        for move in beat.move:
            item = objects[move.object]
            anchor = item[0].get_center() if move.object in nodes else item.get_center()
            actions, pen = travel(item, anchor, move, canvas)
            motions.extend(actions)
            if pen is not None:
                pens[move.object] = pen
        if beat.equation:
            next_equation = equation_line(beat.equation)
            motions.append(
                ReplacementTransform(equation, next_equation)
                if equation is not None
                else FadeIn(next_equation)
            )
            equation = next_equation
        if beat.morph and beat.morph[0] in exited and beat.morph[1] in entered:
            old, new = beat.morph
            motions.append(ReplacementTransform(objects[old], objects[new]))
            exited.remove(old)
            entered.remove(new)
        motions.extend(FadeOut(objects[k]) for k in objects if k in exited)
        for obj in plate.objects:
            if obj.id in entered:
                motions.append(
                    Create(objects[obj.id])
                    if obj.kind in {"wire", "path", "region"}
                    else FadeIn(objects[obj.id])
                )
        motions.extend(
            Indicate(highlights[k], color=GOLD, scale_factor=1.14)
            for k in beat.highlight
            if k in following and k not in entered
        )
        trails = [
            ShowPassingFlash(
                objects[k]
                .copy()
                .clear_updaters()
                .set_stroke(color=GOLD, width=8, opacity=1)
                .set_z_index(5),
                time_width=0.36,
            )
            for k in beat.flow
            if k in following
        ]
        if trails:
            motions.append(LaggedStart(*trails, lag_ratio=0.36))
        available = (times[i + 1] if i + 1 < len(times) else seconds) - scene.time
        if motions and available >= frame:
            duration = min(available, beat.duration or (3.2 if trails or beat.move else 1.65))
            for motion in motions:
                # Keep labels readable while the physical demonstration continues to move.
                quick = bool(beat.move) and isinstance(
                    motion, (FadeIn, FadeOut, ReplacementTransform)
                )
                motion.set_run_time(min(0.55, duration) if quick else duration)
            scene.play(*motions)
        on_stage = following
    if seconds - scene.time >= frame:
        scene.wait(seconds - scene.time)
