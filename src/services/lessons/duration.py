"""Enforce the lesson length budget on recorded speech and the final media container."""

import subprocess
from pathlib import Path


class LessonTooLong(ValueError):
    pass


def check_duration(seconds: float) -> None:
    if seconds > 240:
        raise LessonTooLong("Shorten the narration to fit four minutes and render again.")


def publish_movie(movie: Path, dest: Path) -> None:
    duration = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "csv=p=0",
            str(movie),
        ],
        text=True,
        timeout=15,
    )
    check_duration(float(duration))
    movie.replace(dest / "lesson.mp4")
