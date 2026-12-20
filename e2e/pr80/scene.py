"""Platform-independent cursor artwork and video markers for real viewer sessions."""

from dataclasses import dataclass
import hashlib

from PIL import Image, ImageChops, ImageDraw, ImageFilter


PORT = 21118
HOST_SIZE = (960, 640)
MARKERS = (((276, 242), (240, 241, 24)), ((681, 419), (22, 213, 223)))
MARKER_HALF_SIZE = 18
BACKGROUND = (32, 52, 66)
FRAME_TOLERANCE = 32
MARKER_SCALE_ERROR = 0.04
MARKER_SIZE_ERROR = 6
ARROW = "arrow"
ARROW_FILL = (255, 255, 255)
ARROW_TIP = (2, 2)
ARROW_OUTLINE = (ARROW_TIP, (2, 25), (9, 19), (14, 30), (21, 27), (16, 17), (26, 17))
ARROW_INTERIOR = ((4, 6), (4, 21), (10, 16), (15, 28), (18, 26), (13, 15), (19, 15))
CURSOR_COLORS = {ARROW: (ARROW_FILL,),
                 "custom32": ((246, 22, 69), (112, 242, 53)),
                 "custom64": ((35, 233, 170), (232, 39, 244))}
HOTSPOTS = {ARROW: ARROW_TIP, "custom32": (7, 19), "custom64": (36, 12)}
CURSOR_SIZES = {ARROW: 32, "custom32": 32, "custom64": 64}
THIN_ALPHA_CURSOR = "thin-alpha"
THIN_ALPHA_WIDTH = 64
THIN_ALPHA_COLORS = ((24, 60, 16, 128), (96, 24, 48, 192))


@dataclass
class Cursor:
    image: Image.Image
    hotspot: tuple
    pointer: tuple

    def evidence(self):
        return {"size": self.image.size, "alpha_bounds": self.image.getbbox(), "hotspot": self.hotspot,
                "pointer": self.pointer, "pixels_sha256": hashlib.sha256(self.image.tobytes()).hexdigest()}


def make_cursor(name, density):
    if name == THIN_ALPHA_CURSOR:
        width = THIN_ALPHA_WIDTH * density
        image = Image.new("RGBA", (width, density), THIN_ALPHA_COLORS[0])
        image.paste(THIN_ALPHA_COLORS[1], (width // 2, 0, width, density))
        return Cursor(image, (width - 1, 0), (0, 0))
    side = CURSOR_SIZES[name] * density
    colors = CURSOR_COLORS[name]
    image = Image.new("RGBA", (side, side))
    painter = ImageDraw.Draw(image)
    if name == ARROW:
        for vertices, fill in ((ARROW_OUTLINE, "black"), (ARROW_INTERIOR, ARROW_FILL)):
            painter.polygon([(x * density, y * density) for x, y in vertices], fill=fill)
    else:
        painter.rectangle((side // 8, side // 8, side * 7 // 8 - 1, side * 5 // 8 - 1), fill=(*colors[0], 255))
        painter.rectangle((side // 8, side * 5 // 8, side * 3 // 8 - 1, side * 7 // 8 - 1), fill=(*colors[1], 255))
    return Cursor(image, tuple(value * density for value in HOTSPOTS[name]), (0, 0))


def make_frame():
    image = Image.new("RGB", HOST_SIZE, BACKGROUND)
    painter = ImageDraw.Draw(image)
    for (x, y), color in MARKERS:
        painter.rectangle((x - MARKER_HALF_SIZE, y - MARKER_HALF_SIZE,
                           x + MARKER_HALF_SIZE - 1, y + MARKER_HALF_SIZE - 1), fill=color)
    return image


def color_bounds(image, rgb, tolerance):
    return color_mask(image, rgb, tolerance).getbbox()


def color_mask(image, rgb, tolerance):
    bands = [band.point(lambda value: 255 if abs(value - target) <= tolerance else 0)
             for band, target in zip(image.split(), rgb)]
    return ImageChops.multiply(ImageChops.multiply(bands[0], bands[1]), bands[2])


def color_regions(image, rgb, tolerance):
    # Remove anti-aliased text and single-pixel noise before locating solid video marks.
    remaining = color_mask(image, rgb, tolerance).filter(ImageFilter.MinFilter(3))
    while bounds := remaining.getbbox():
        left, top, right, _ = bounds
        row = remaining.crop((left, top, right, top + 1)).tobytes()
        x = left + row.index(255)
        ImageDraw.floodfill(remaining, (x, top), 128)
        box = remaining.point(lambda value: 255 if value == 128 else 0).getbbox()
        yield box
        remaining = remaining.point(lambda value: 255 if value == 255 else 0)


def center(box):
    x1, y1, x2, y2 = box
    return ((x1 + x2) // 2, (y1 + y2) // 2)


def video_markers(image):
    regions = [list(color_regions(image, color, FRAME_TOLERANCE)) for _, color in MARKERS]
    candidates = []
    for first in regions[0]:
        for second in regions[1]:
            error = marker_error(first, second)
            if error is not None:
                candidates.append((error, [center(first), center(second)]))
    return min(candidates)[1] if candidates else None


def marker_error(first, second):
    origin, target = [marker[0] for marker in MARKERS]
    dx, dy = (b - a for a, b in zip(center(first), center(second)))
    horizontal, vertical = dx / (target[0] - origin[0]), dy / (target[1] - origin[1])
    if min(horizontal, vertical) <= 0 or abs(horizontal - vertical) > MARKER_SCALE_ERROR:
        return None
    expected = horizontal * 2 * MARKER_HALF_SIZE
    dimensions = [(r - l, b - t) for l, t, r, b in (first, second)]
    errors = [abs(expected - size) for pair in dimensions for size in pair]
    return sum(errors) if max(errors) <= MARKER_SIZE_ERROR else None
