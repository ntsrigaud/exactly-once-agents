"""A small writer of plain SVG 1.1: rectangles, lines, circles, paths and text, nothing else.

The same calls give the same bytes: numbers are written with at most two decimals, attributes
in the order they are given, and nothing names a time or a host. One user unit is one point:
the figure is as wide as the text column of an A4 page with margins of 25 mm (160 mm), so a
font size here is the size in print at that width. Presentation is in attributes alone (no
style sheet, no foreignObject), with the generic family `sans-serif`, which `rsvg-convert`
turns into PDF without a font file.

Standard library only.
"""

from xml.sax.saxutils import escape, quoteattr

WIDTH = 454  # 160 mm in points
SMALL = 8.5  # the smallest text
NORMAL = 9.5
TITLE = 11

INK = "#1a1a1a"
SOFT = "#4d4d4d"
GRID = "#c8c8c8"
WHITE = "#ffffff"


def number(value):
    """`value` with at most two decimals and no trailing zero; never `-0`."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text == "-0" else text


def _attributes(values):
    parts = []
    for name, value in values.items():
        text = value if isinstance(value, str) else number(value)
        parts.append(f" {name.replace('_', '-')}={quoteattr(text)}")
    return "".join(parts)


class Canvas:
    """A figure under construction, from top to bottom; `render(height)` gives the file's text."""

    def __init__(self, title, description):
        self.title = title
        self.description = description
        self.lines = []
        self.depth = 1

    def _add(self, line):
        self.lines.append("  " * self.depth + line)

    def shape(self, element, **attributes):
        self._add(f"<{element}{_attributes(attributes)}/>")

    def text(self, x, y, text, size=SMALL, anchor="start", bold=False, fill=INK):
        attributes = {"x": x, "y": y, "font-size": size, "text-anchor": anchor}
        if bold:
            attributes["font-weight"] = "bold"
        attributes["fill"] = fill
        self._add(f"<text{_attributes(attributes)}>{escape(text)}</text>")

    def open(self, name):
        self._add(f"<g id={quoteattr(name)}>")
        self.depth += 1

    def close(self):
        self.depth -= 1
        self._add("</g>")

    def render(self, height):
        high = number(height)
        size = f'width="{WIDTH}pt" height="{high}pt" viewBox="0 0 {WIDTH} {high}"'
        return "\n".join(
            [
                '<?xml version="1.0" encoding="UTF-8"?>',
                f'<svg xmlns="http://www.w3.org/2000/svg" version="1.1" {size}'
                ' font-family="sans-serif">',
                f"  <title>{escape(self.title)}</title>",
                f"  <desc>{escape(self.description)}</desc>",
                f'  <rect x="0" y="0" width="{WIDTH}" height="{high}" fill="{WHITE}"/>',
                *self.lines,
                "</svg>",
                "",
            ]
        )
