"""Read inline PDF page images and crop the same pixels for review and playback."""

import base64
from io import BytesIO

from PIL import Image

from services.lessons.direction import Bounds, PaperFigure


def read_page(data: str) -> Image.Image:
    header, _, encoded = data.partition(",")
    if header != "data:image/jpeg;base64" or len(encoded) > 4_000_000:
        raise ValueError("Use a bounded JPEG source page.")
    try:
        with Image.open(
            BytesIO(base64.b64decode(encoded, validate=True)), formats=["JPEG"]
        ) as page:
            if max(page.size) > 2400:
                raise ValueError("Source page exceeds the image size limit.")
            return page.convert("RGB")
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Unreadable source page.") from exc


def crop_image(image: Image.Image, box: Bounds) -> Image.Image:
    left, top, right, bottom = box
    x, y = (
        min(image.width - 1, int(left * image.width)),
        min(image.height - 1, int(top * image.height)),
    )
    return image.crop(
        (x, y, max(x + 1, round(right * image.width)), max(y + 1, round(bottom * image.height)))
    )


def detail_enlarges(data: str, panel: PaperFigure) -> bool:
    if not panel.detail:
        return True
    with read_page(data) as page:
        overview = crop_image(page, panel.crop)
    detail = crop_image(overview, panel.detail)
    # Compare the fitted image scales on the 12.6 by 5.65 scene canvas.
    overview_scale = min(12.6 / overview.width, 5.65 / overview.height)
    detail_scale = min(12.6 / detail.width, 5.65 / detail.height)
    return detail_scale >= 1.18 * overview_scale


def review_crops(data: str, panel: PaperFigure) -> list[str]:
    with read_page(data) as page:
        crop = crop_image(page, panel.crop)
    views = [crop]
    if panel.detail:
        views.append(crop_image(crop, panel.detail))
    result = []
    for view in views:
        view.thumbnail((900, 640))
        encoded = BytesIO()
        view.save(encoded, "JPEG", quality=88)
        result.append("data:image/jpeg;base64," + base64.b64encode(encoded.getvalue()).decode())
    return result
