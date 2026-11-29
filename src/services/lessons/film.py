"""Render a validated paper film with Manim's Cairo renderer and word-aligned audio."""

import json
import math
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path

from manim import Animation, AnimationGroup, FadeIn, Line, Mobject, Scene, VGroup, tempconfig
from PIL import Image

from services.lessons.canvas import animate_canvas
from services.lessons.direction import (
    CanvasScene,
    FilmPlan,
    Illustration,
    ManimScene,
    PaperFigure,
    SampledField,
)
from services.lessons.duration import check_duration, publish_movie
from services.lessons.field import animate_field
from services.lessons.graphics import BACKGROUND, GRID, MINT, MUTED, compose, point, text
from services.lessons.illustration import stage
from services.lessons.paper_figure import present_figure
from services.lessons.speech import Speech, record

FPS = 24


class PaperScene(Scene):
    def __init__(
        self, section: ManimScene, speech: Speech, seconds: float, pages: dict[str, str]
    ) -> None:
        super().__init__()
        self.section = section
        self.speech = speech
        self.seconds = seconds
        self.pages = pages

    def get_moving_and_static_mobjects(
        self, animations: Iterable[Animation]
    ) -> tuple[list[Mobject], list[Mobject]]:
        if isinstance(self.section.panels[0], CanvasScene):
            # The program replaces the group's children every frame. Cairo must visit the
            # current children, rather than also replaying a snapshot of its first frame.
            roots = {id(a.mobject) for a in animations}
            return (
                [m for m in self.mobjects if id(m) in roots],
                [m for m in self.mobjects if id(m) not in roots],
            )
        return super().get_moving_and_static_mobjects(animations)

    def construct(self) -> None:
        scene = self.section
        if isinstance(scene.panels[0], (Illustration, SampledField, PaperFigure, CanvasScene)):
            panel = scene.panels[0]
            heading = text(panel.heading, 0, 3.24, 34, 12.5, serif=True)
            heading.shift(point(-6.25 - heading.get_left()[0], 0))
            self.add(heading, text(scene.source, 0, -3.58, 16, 12.5, MUTED))
            if isinstance(panel, CanvasScene):
                animate_canvas(
                    self,
                    panel,
                    self.pages.get(scene.source, ""),
                    self.speech,
                    scene.narration,
                    self.seconds,
                )
            elif isinstance(panel, PaperFigure):
                present_figure(
                    self,
                    panel,
                    self.pages[scene.source],
                    self.speech,
                    scene.narration,
                    scene.cue,
                    self.seconds,
                )
            elif isinstance(panel, SampledField):
                animate_field(self, panel, self.speech, scene.narration, self.seconds)
            else:
                stage(self, panel, self.speech, scene.narration, self.seconds)
            return
        self.add(text(scene.title, 0, 2.98, 37, 12.95, serif=True))
        self.add(Line(point(-6.46, 2.43), point(6.46, 2.43), color=GRID, stroke_width=1))
        self.add(
            Line(point(-6.46, -2.85), point(6.46, -2.85), color=GRID, stroke_width=1),
            text(scene.source, 0, -3.25, 17, 12.3, MUTED),
        )
        visuals = []
        motions = []
        count = len(scene.panels)
        for i, panel in enumerate(scene.panels):
            width = 12.65 / count
            cx = (i - (count - 1) / 2) * width
            self.add(text(panel.heading, cx, 1.97, 24, width * 0.90, MINT))
            objects, motion = compose(panel, cx, width)
            visuals.append(objects)
            motions.append(motion)
        if count == 2:
            self.add(Line(point(0, 2.12), point(0, -2.46), color=GRID, stroke_width=1))
        opening = min(0.85, self.seconds * 0.15)
        self.play(FadeIn(VGroup(*visuals)), run_time=opening)
        cue = min(
            max(self.speech.cue_time(scene.narration, scene.cue), opening), self.seconds * 0.82
        )
        if cue - opening >= 1 / FPS:
            self.wait(cue - opening)
        motion_time = min(max(1.1, self.seconds * 0.18), 4.0, self.seconds - cue)
        self.play(AnimationGroup(*motions, lag_ratio=0.12), run_time=motion_time)
        hold = self.seconds - self.time
        if hold >= 1 / FPS:
            self.wait(hold)


def stamp(t: float) -> str:
    ms = round(t * 1000)
    return f"{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}"


def encode_film(sections: list[ManimScene], dest: Path, pages: dict[str, str]) -> None:
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        work = Path(tmp)
        clips = []
        captions: list[str] = []
        elapsed = 0.0
        for i, section in enumerate(sections):
            directory = work / str(i)
            directory.mkdir()
            speech = record(section.narration, directory)
            frames = math.ceil((speech.duration + 0.45) * FPS)
            seconds = frames / FPS
            check_duration(elapsed + seconds)
            with tempconfig(
                {
                    "pixel_width": 1280,
                    "pixel_height": 720,
                    "frame_rate": FPS,
                    "renderer": "cairo",
                    "media_dir": str(directory),
                    "output_file": "scene",
                    "disable_caching": True,
                    "write_to_movie": True,
                    "progress_bar": "none",
                    "verbosity": "WARNING",
                    "background_color": BACKGROUND,
                }
            ):
                scene = PaperScene(section, speech, seconds, pages)
                scene.render()
                movie = scene.renderer.file_writer.movie_file_path
            clip = f"scene-{i}.mp4"
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-y",
                    "-i",
                    str(movie),
                    "-i",
                    str(speech.wav),
                    "-map",
                    "0:v:0",
                    "-map",
                    "1:a:0",
                    "-c:v",
                    "copy",
                    "-c:a",
                    "aac",
                    "-af",
                    "apad",
                    "-t",
                    f"{seconds:.5f}",
                    str(work / clip),
                ],
                check=True,
                timeout=90,
            )
            clips.append(f"file '{clip}'")
            for j in range(0, len(speech.words), 8):
                chunk = speech.words[j : j + 8]
                captions.append(
                    f"{len(captions) + 1}\n{stamp(elapsed + chunk[0][1])} --> {stamp(elapsed + chunk[-1][2])}\n"
                    + " ".join(w for w, _, _ in chunk)
                )
            elapsed += seconds
        (work / "clips.txt").write_text("\n".join(clips))
        (work / "words.srt").write_text("\n\n".join(captions) + "\n")
        subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-f",
                "concat",
                "-i",
                "clips.txt",
                "-i",
                "words.srt",
                "-map",
                "0:v",
                "-map",
                "0:a",
                "-map",
                "1:s",
                "-c",
                "copy",
                "-c:s",
                "mov_text",
                "-metadata:s:s:0",
                "language=eng",
                "-movflags",
                "+faststart",
                "film.mp4",
            ],
            cwd=work,
            check=True,
            timeout=90,
        )
        publish_movie(work / "film.mp4", dest)


def draw_review_frames(directory: Path) -> None:
    """Draw both states with the same scene and geometry code as the final film."""
    board = FilmPlan.model_validate_json((directory / "plan.json").read_bytes())
    page_file = directory / "pages.json"
    pages = json.loads(page_file.read_text()) if page_file.exists() else {}
    sheet = Image.new("RGB", (1440, 270 * len(board.scenes)))
    for i, section in enumerate(board.scenes):
        with tempconfig(
            {
                "pixel_width": 480,
                "pixel_height": 270,
                "frame_rate": 8,
                "media_dir": str(directory),
                "output_file": f"draft-{i}",
                "renderer": "cairo",
                "disable_caching": True,
                "write_to_movie": True,
                "progress_bar": "none",
                "verbosity": "WARNING",
                "background_color": BACKGROUND,
            }
        ):
            draft = PaperScene(section, Speech(directory / "unused.wav", 2.5, []), 3.0, pages)
            try:
                draft.render()
            except Exception as exc:
                if isinstance(section.panels[0], CanvasScene):
                    (directory / "canvas-error.txt").write_text(
                        f"{section.title}: {str(exc)[:500]}"
                    )
                raise
            movie = draft.renderer.file_writer.movie_file_path
        for j, when in enumerate(("0.5", "1.5", "2.75")):
            frame = subprocess.check_output(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-ss",
                    when,
                    "-i",
                    str(movie),
                    "-frames:v",
                    "1",
                    "-f",
                    "rawvideo",
                    "-pix_fmt",
                    "rgb24",
                    "pipe:1",
                ],
                timeout=15,
            )
            sheet.paste(Image.frombytes("RGB", (480, 270), frame), (480 * j, 270 * i))
    sheet.save(directory / "review.jpg", quality=83)


if __name__ == "__main__":
    draw_review_frames(Path(sys.argv[1]))
