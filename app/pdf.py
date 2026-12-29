"""Vector PDF output with Cairo. Layout coordinates are points from the lower left."""
from functools import lru_cache
from io import BytesIO
from math import pi

import cairocffi as cairo

A4 = (210 * 72 / 25.4, 297 * 72 / 25.4)
REGULAR, BOLD = "Liberation Sans", "Liberation Sans Bold"
FALLBACK = "DejaVu Sans"


def _font(ctx, font, size):
    ctx.select_font_face(FALLBACK if font == FALLBACK else REGULAR,
                         cairo.FONT_SLANT_NORMAL,
                         cairo.FONT_WEIGHT_BOLD if font == BOLD else cairo.FONT_WEIGHT_NORMAL)
    ctx.set_font_size(size)


def _context(surface):
    ctx = cairo.Context(surface)
    options = cairo.FontOptions()
    options.set_hint_metrics(cairo.HINT_METRICS_OFF)
    ctx.set_font_options(options)
    return ctx


@lru_cache(maxsize=8192)
def char_width(char, font, size):
    ctx = _context(cairo.RecordingSurface(cairo.CONTENT_COLOR_ALPHA, None))
    _font(ctx, font, size)
    return ctx.text_extents(char)[4]


@lru_cache(maxsize=2048)
def supported(char):
    ctx = _context(cairo.RecordingSurface(cairo.CONTENT_COLOR_ALPHA, None))
    _font(ctx, FALLBACK, 10)
    glyphs = ctx.get_scaled_font().text_to_glyphs(0, 0, char, with_clusters=False)
    return bool(glyphs and glyphs[0][0])


def _color(ctx, value):
    ctx.set_source_rgb(*(v / 255 for v in bytes.fromhex(value[1:])))


class PDF:
    """Record each page once. Add page numbers when the total is known."""
    def __init__(self, title, subject=None):
        self.title = title
        self.subject = subject
        self.pages = []
        self.new_page(A4)

    def new_page(self, size):
        self.size = size
        surface = cairo.RecordingSurface(cairo.CONTENT_COLOR_ALPHA, (0, 0, *size))
        self.outlines = []
        self.pages.append((size, surface, self.outlines))
        self.ctx = _context(surface)

    def bookmark(self, title, y):
        self.outlines.append((title, self.size[1] - y))

    def text(self, x, y, text, font, size, color, right=False, width=None):
        ctx = self.ctx
        _font(ctx, font, size)
        length = ctx.text_extents(text)[4]
        if width and length > width:
            ctx.set_font_size(size * width / length)
            length = width
        _color(ctx, color)
        ctx.move_to(x - length if right else x, self.size[1] - y)
        ctx.show_text(text)
        ctx.new_path()

    def line(self, x1, y1, x2, y2, color, thickness):
        ctx = self.ctx
        _color(ctx, color)
        ctx.set_line_width(thickness)
        ctx.move_to(x1, self.size[1] - y1)
        ctx.line_to(x2, self.size[1] - y2)
        ctx.stroke()

    def box(self, x, y, w, h, color, radius=0, border=None):
        ctx = self.ctx
        top = self.size[1] - y - h
        r = min(radius, w / 2, h / 2)
        if r:
            for i, (cx, cy) in enumerate(((x+w-r, top+r), (x+w-r, top+h-r),
                                           (x+r, top+h-r), (x+r, top+r))):
                ctx.arc(cx, cy, r, (i-1)*pi/2, i*pi/2)
            ctx.close_path()
        else:
            ctx.rectangle(x, top, w, h)
        _color(ctx, color)
        if border:
            ctx.fill_preserve()
            _color(ctx, border)
            ctx.set_line_width(0.6)
            ctx.stroke()
        else:
            ctx.fill()

    def furniture(self, index, total):
        """Optional header and footer."""

    def finish(self):
        buffer = BytesIO()
        surface = cairo.PDFSurface(buffer, *A4)
        surface.restrict_to_version(cairo.PDF_VERSION_1_4)
        surface.set_metadata(cairo.PDF_METADATA_TITLE, self.title)
        surface.set_metadata(cairo.PDF_METADATA_AUTHOR, "K4Flow")
        if self.subject:
            surface.set_metadata(cairo.PDF_METADATA_SUBJECT, self.subject)
        self.ctx = _context(surface)
        for index, (size, recording, outlines) in enumerate(self.pages, 1):
            self.size = size
            surface.set_size(*size)
            self.ctx.set_source_surface(recording)
            self.ctx.paint()
            for title, top in outlines:
                surface.add_outline(cairo.PDF_OUTLINE_ROOT, title, f"page={index} pos=[0 {top:.3f}]")
            self.furniture(index, len(self.pages))
            self.ctx.show_page()
        surface.finish()
        return buffer.getvalue()
