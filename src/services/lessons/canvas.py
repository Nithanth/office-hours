"""Render director-written geometry over registered crops of a cited page."""

import json
from typing import Annotated, Literal

import numpy as np
import quickjs
from manim import Camera, Dot, Mobject, Scene, UpdateFromAlphaFunc, VGroup, VMobject, linear
from PIL import Image
from pydantic import Field, TypeAdapter

from services.lessons.direction import CanvasScene, Fraction, Position
from services.lessons.figure_images import crop_image, read_page
from services.lessons.graphics import BACKGROUND, point, text
from services.lessons.illustration import INK, cue_times
from services.lessons.speech import Speech

Color = Literal["paper", "muted", "mint", "gold", "blue", "coral"]
Stroke = tuple[
    Literal["path"], Annotated[list[Position], Field(min_length=2, max_length=160)], Color
]
Marker = tuple[Literal["dot"], Fraction, Fraction, Color]
Caption = tuple[
    Literal["label"], Annotated[str, Field(min_length=1, max_length=64)], Fraction, Fraction, Color
]
Commands = Annotated[list[Stroke | Marker | Caption], Field(max_length=48)]
FRAME = TypeAdapter(Commands)
WIDTH, HEIGHT = 12.5, 5.45


def canvas_point(x: float, y: float) -> np.ndarray:
    return np.array([(x - 0.5) * WIDTH, (0.5 - y) * HEIGHT - 0.12, 0.0])


def source_layers(camera: Camera, panel: CanvasScene, page: str) -> list[dict]:
    """Use the very same fitted rectangle for pixels, annotations and sample positions."""
    if not panel.images:
        return []
    layers = []
    assert camera.background is not None
    background = camera.background.copy()
    with read_page(page) as original:
        for image in panel.images:
            crop = crop_image(original, image.crop)
            left, top, right, bottom = image.place
            scale = min((right - left) * WIDTH / crop.width, (bottom - top) * HEIGHT / crop.height)
            w, h = crop.width * scale / WIDTH, crop.height * scale / HEIGHT
            x, y = (left + right - w) / 2, (top + bottom - h) / 2
            corners = np.array([canvas_point(x, y), canvas_point(x + w, y + h)])
            (x0, y0), (x1, y1) = camera.points_to_pixel_coords(VMobject(), corners)
            background[y0:y1, x0:x1, :3] = np.asarray(
                crop.resize((max(1, x1 - x0), max(1, y1 - y0)), Image.Resampling.LANCZOS)
            )[: y1 - y0, : x1 - x0]
            samples = crop.convert("L")
            samples.thumbnail((160, 160), Image.Resampling.BOX)
            layers.append(dict(x=x, y=y, w=w, h=h, pixels=np.asarray(samples).tolist()))
    camera.set_background(background)
    return layers


# Geometry is generated in a separate JavaScript heap with no host functions or I/O.
# Only the validated drawing commands below cross into the renderer.
API = """
const render = (progress) => {
    const commands = [];
    const p = i => progress[i] || 0;
    const path = (pts, color='mint') => commands.push(['path',pts,color]);
    const dot = (x,y,color='gold') => commands.push(['dot',x,y,color]);
    const label = (s,x,y,color='paper') => commands.push(['label',s,x,y,color]);
    const at = (i,u,v) => [images[i].x+u*images[i].w,images[i].y+v*images[i].h];
    const sample = (i,u,v) => {
        const rows=images[i].pixels;
        const ix=(z,n)=>Math.round(Math.max(0,Math.min(1,z))*(n-1));
        return rows[ix(v,rows.length)][ix(u,rows[0].length)]/255;
    };
    // Register the moving probe, the growing profile and its endpoint to one sample.
    const scan = (i,from,to,plot,progress) => {
        const [left,top,right,bottom]=plot;
        const line=[], n=64;
        const end=Math.max(0,Math.min(1,progress));
        const valueAt=t=>{
            const u=from[0]+(to[0]-from[0])*t, v=from[1]+(to[1]-from[1])*t;
            return [left+(right-left)*t,bottom-(bottom-top)*sample(i,u,v)];
        };
        path([at(i,...from),at(i,...to)],'muted');
        for(let j=0;j/n<end;j++) line.push(valueAt(j/n));
        line.push(valueAt(end));
        if(line.length>1) path(line,'mint');
        dot(...at(i,from[0]+(to[0]-from[0])*end,from[1]+(to[1]-from[1])*end),'gold');
        dot(...line[line.length-1],'gold');
    };
    (()=>{ __DRAW__ })();
    return JSON.stringify(commands);
};
"""


class CanvasProgram:
    def __init__(self, draw: str, layers: list[dict]) -> None:
        self.ctx = quickjs.Context()
        self.ctx.set_memory_limit(8 * 1024 * 1024)
        self.ctx.set_max_stack_size(256 * 1024)
        self.ctx.set_time_limit(0.04)
        self.ctx.eval("const images=" + json.dumps(layers) + ";\n" + API.replace("__DRAW__", draw))

    def frame(self, progress: list[float]) -> Commands:
        raw = self.ctx.eval("render(" + json.dumps(progress) + ")")
        if not isinstance(raw, str) or len(raw) > 120_000:
            raise ValueError("Canvas frame exceeds the drawing budget.")
        return FRAME.validate_json(raw)


def animate_canvas(
    scene: Scene, panel: CanvasScene, page: str, speech: Speech, narration: str, seconds: float
) -> None:
    assert isinstance(scene.camera, Camera)
    program = CanvasProgram(panel.draw, source_layers(scene.camera, panel, page))
    starts = cue_times(panel.cues, speech, narration, seconds)
    ends = [*starts[1:], seconds]
    captions: dict[tuple[str, str], VMobject] = {}
    first_frame = None
    moved = False

    def update(group: Mobject, alpha: float = 0.0) -> None:
        nonlocal first_frame, moved
        now = alpha * seconds
        progress = [
            max(0.0, min(1.0, (now - a) / (b - a))) for a, b in zip(starts, ends, strict=True)
        ]
        commands = program.frame(progress)
        if first_frame is None:
            first_frame = commands
        moved |= commands != first_frame
        shapes = VGroup()
        for cmd in commands:
            if cmd[0] == "path":
                _, pts, color = cmd
                shapes.add(
                    VMobject(color=INK[color], stroke_width=4).set_points_as_corners(
                        [canvas_point(*xy) for xy in pts]
                    )
                )
            elif cmd[0] == "dot":
                _, x, y, color = cmd
                shapes.add(Dot(canvas_point(x, y), radius=0.075, color=INK[color]))
            elif cmd[0] == "label":
                _, value, x, y, color = cmd
                key = (value, color)
                if key not in captions:
                    if len(captions) >= 64:
                        raise ValueError("Use stable captions; animate the geometry instead.")
                    caption = text(value, 0, 0, 26, 4.5, INK[color])
                    caption.add_background_rectangle(color=BACKGROUND, opacity=0.85, buff=0.04)
                    captions[key] = caption
                label = captions[key].copy().move_to(canvas_point(x, y))
                label.shift(
                    point(
                        max(0, -6.7 - label.get_left()[0]) - max(0, label.get_right()[0] - 6.7), 0
                    )
                )
                shapes.add(label)
        group.submobjects = shapes.submobjects

    layer = VGroup()
    scene.add(layer)
    scene.play(UpdateFromAlphaFunc(layer, update, rate_func=linear), run_time=seconds)
    if not moved:
        raise ValueError(
            "Canvas frames were identical. Use cue progress p(i) to animate the explanation."
        )
