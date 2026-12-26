"""
The themes in site/styles.css: every look sets every colour, Clay dark reads the same whether the phone or the viewer
chose it, and text reaches 4.5:1 (a field's edge 3:1) on each surface it's used on. The browser checks (ui_check.py)
measure what's on the page; this holds the values themselves, so a colour copied from the design system can't slip.

Run: python -m unittest discover -s tests
"""
import re
import unittest
from pathlib import Path

SITE = Path(__file__).resolve().parent.parent / "site"
CSS = (SITE / "styles.css").read_text(encoding="utf-8")
HEADS = {"clay-light": ":root {", "phone-dark": ":root:not([data-theme]) {", "dark": ':root[data-theme="dark"] {', "pink-light": ':root[data-theme="pink-light"] {',
         "pink-dark": ':root[data-theme="pink-dark"] {', "noir": ':root[data-theme="noir"] {'}
FACES = {"hf", "hs", "bf"}  # the titles' face and scale: set only where a theme differs


def look(head):
    start = CSS.index("\n" + head) + 1 if "\n" + head in CSS else CSS.index("  " + head)
    return dict(re.findall(r"--([\w-]+): ([^;]+);", CSS[start:CSS.index("}", start)]))


LOOKS = {name: look(head) for name, head in HEADS.items()}


def lum(colour):
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in parts]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def ratio(a, b):
    hi, lo = sorted((lum(a), lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


class Themes(unittest.TestCase):
    def test_every_look_sets_every_colour(self):
        names = set(LOOKS["clay-light"]) - FACES
        self.assertGreater(len(names), 15)
        for name, look_ in LOOKS.items():
            self.assertEqual(set(look_) - FACES, names, name)

    def test_dark_is_the_same_however_it_was_chosen(self):
        self.assertEqual(LOOKS["phone-dark"], LOOKS["dark"])

    def test_contrast(self):
        pairs = [(t, s, 4.5) for t in ("ink", "mute", "acct") for s in ("bg", "card", "soft")]
        pairs += [("acct", "tint", 4.5), ("prik", "pri", 4.5), ("ok", "card", 4.5), ("bad", "card", 4.5)]
        pairs += [(t, t + "-bg", 4.5) for t in ("ok", "warn", "bad")] + [("ink", "ok-bg", 4.5), ("field", "bg", 3), ("field", "card", 3)]
        for name, c in LOOKS.items():
            for a, b, least in pairs:
                with self.subTest(look=name, pair=f"{a} on {b}"):
                    self.assertGreaterEqual(ratio(c[a], c[b]), least)

    def test_no_name_is_used_that_no_theme_sets(self):
        measured = {"top-h", "tabs-h", "order-h", "scroll-pad", "shape"}  # set by app.js, or by a tag's own rule
        self.assertEqual(set(re.findall(r"var\(--([\w-]+)", CSS)) - set(LOOKS["clay-light"]) - measured, set())

    def test_the_faces_are_kept_for_offline(self):
        sw = (SITE / "sw.js").read_text(encoding="utf-8")
        for f in re.findall(r"url\((fonts/[\w-]+\.woff2)\)", CSS):
            self.assertTrue((SITE / f).exists(), f)
            self.assertIn(f'"{f}"', sw)


if __name__ == "__main__":
    unittest.main()
