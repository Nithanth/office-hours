"""Present the actual cited artwork, then enlarge the narrated detail."""

import numpy as np
from manim import Camera, Create, Dot, MoveAlongPath, Rectangle, Scene, VMobject
from PIL import Image

from services.lessons.direction import PaperFigure
from services.lessons.figure_images import crop_image, read_page
from services.lessons.graphics import BACKGROUND, MINT, point
from services.lessons.illustration import cue_times
from services.lessons.speech import Speech


def present_figure(
    scene: Scene,
    panel: PaperFigure,
    page: str,
    speech: Speech,
    narration: str,
    cue: str,
    seconds: float,
) -> None:
    with read_page(page) as original:
        crop = crop_image(original, panel.crop)
    camera = scene.camera
    assert isinstance(camera, Camera) and camera.background is not None
    background = camera.background.copy()
    center = point(0, -0.1)

    def display(image: Image.Image) -> Rectangle:
        scale = min(12.6 / image.width, 5.65 / image.height)
        area = Rectangle(width=image.width * scale, height=image.height * scale).move_to(center)
        corners = np.array([area.get_corner(point(-1, 1)), area.get_corner(point(1, -1))])
        (x0, y0), (x1, y1) = camera.points_to_pixel_coords(area, corners)
        pixels = background.copy()
        pixels[y0:y1, x0:x1, :3] = np.asarray(
            image.resize((x1 - x0, y1 - y0), Image.Resampling.LANCZOS)
        )
        camera.set_background(pixels)
        return area

    overview = display(crop)
    if panel.traces:
        times = cue_times([t.cue for t in panel.traces], speech, narration, seconds)
        marker = Dot(
            radius=0.10, color="#FFB84D", stroke_color=BACKGROUND, stroke_width=2
        ).set_z_index(3)
        for i, trace in enumerate(panel.traces):
            points = [
                center + point((x - 0.5) * overview.width, (0.5 - y) * overview.height)
                for x, y in trace.points
            ]
            path = VMobject(stroke_color="#116DA0", stroke_width=6).set_points_as_corners(points)
            if times[i] - scene.time >= 1 / camera.frame_rate:
                scene.wait(times[i] - scene.time)
            marker.move_to(points[0])
            scene.add(marker)
            until = times[i + 1] if i + 1 < len(times) else seconds
            if until - scene.time >= 1 / camera.frame_rate:
                scene.play(
                    Create(path),
                    MoveAlongPath(marker, path.copy()),
                    run_time=min(3.0, until - scene.time),
                )
    if panel.detail:
        left, top, right, bottom = panel.detail
        at = min(max(0.3, speech.cue_time(narration, cue)), seconds * 0.65)
        scene.wait(at)
        frame = Rectangle(
            width=(right - left) * overview.width,
            height=(bottom - top) * overview.height,
            color=MINT,
            stroke_width=3,
        )
        frame.move_to(
            center
            + point(
                ((left + right) / 2 - 0.5) * overview.width,
                (0.5 - (top + bottom) / 2) * overview.height,
            )
        )
        scene.play(Create(frame), run_time=0.25)
        scene.wait(0.3)
        scene.remove(frame)
        # Interpolate the camera window in source pixels, keeping the artwork in view.
        frames = max(2, round(0.65 * camera.frame_rate))
        for i in range(1, frames + 1):
            t = i / frames
            t = t * t * (3 - 2 * t)
            view = (left * t, top * t, 1 + (right - 1) * t, 1 + (bottom - 1) * t)
            display(crop_image(crop, view))
            scene.wait(1 / camera.frame_rate)
    remaining = seconds - scene.time
    if remaining >= 1 / camera.frame_rate:
        scene.wait(remaining)
