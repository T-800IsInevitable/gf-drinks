"""
tools/fetch_nandos.py: which dishes it asks for, and the section each is filed under.

Run: python -m unittest discover -s tests
"""
import contextlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import fetch_nandos  # noqa: E402

LINK = '<h3><a href="/allergens/{0}">{0}</a></h3>'


class Nandos(unittest.TestCase):
    def test_a_dish_is_filed_under_each_heading_it_is_listed_in(self):
        page = ('<a href="/allergens/menu-link">x</a><h2 class="a">Chicken</h2>' + LINK.format("thighs") + LINK.format("wings")
                + "<h2>Extras &amp; Garnish</h2>" + LINK.format("thighs"))
        self.assertEqual(fetch_nandos.sections(page), {"thighs": ["Chicken", "Extras & Garnish"], "wings": ["Chicken"]})

    PAGE = ("<main><h1><span>Beans</span></h1><p>Last Updated: 18 May 2026</p><p>None of the top 14 allergens present.</p>"
            "<h2>Allergen Information</h2><h2>Important Allergy Information</h2><p>Speak to the manager</p>"
            "<h2>Ingredients</h2><p>Beans, Salt</p></main><footer>Food Menu Our Food</footer>")

    def test_the_ingredients_stop_before_the_footer(self):
        self.assertEqual(fetch_nandos.dish("beans", self.PAGE)["ingredients"], "Beans, Salt")

    def test_a_page_with_no_end_to_its_main_part_is_refused(self):
        with self.assertRaises(ValueError):
            fetch_nandos.dish("beans", self.PAGE.replace("</main>", ""))

    def fetch(self, gone=()):
        """80 listed dishes; the last copy also had thighs (under Extras), breakfast and pumpkin, two that aren't listed now."""
        listing = "<h2>Chicken</h2>" + "".join(LINK.format(f"dish-{n}") for n in range(80)) + LINK.format("thighs") + "<h2>Extras</h2>" + LINK.format("thighs")

        def get(url):
            slug = url.rsplit("/", 1)[1]
            if slug in gone:
                raise urllib.error.HTTPError(url, 404, "Not Found", None, None)
            return listing if slug == "allergens" else slug
        with tempfile.TemporaryDirectory() as tmp, mock.patch.multiple(
                fetch_nandos, OUT=Path(tmp), PAUSE=0, get=get, dish=lambda slug, page: {"slug": slug, "name": slug, "contains": []}), \
                mock.patch.object(sys, "argv", ["fetch_nandos.py"]), contextlib.redirect_stdout(io.StringIO()):
            old = {"thighs": "Extras", "breakfast": "Eggs", "pumpkin": "Sides"}
            (Path(tmp) / "nandos-allergens-2026-01-01.json").write_text(json.dumps({"dishes": [{"slug": s, "category": c} for s, c in old.items()]}))
            fetch_nandos.main()
            saved = json.loads(sorted(Path(tmp).glob("*.json"))[-1].read_text(encoding="utf-8"))
        return {d["slug"]: d["category"] for d in saved["dishes"]}

    def test_an_unlisted_dish_stays_while_it_has_a_page_and_goes_when_it_doesnt(self):
        found = self.fetch(gone={"pumpkin"})
        self.assertEqual((found["thighs"], found["breakfast"], found["dish-0"]), ("Extras", "Eggs", "Chicken"))
        self.assertNotIn("pumpkin", found)

    def test_a_listed_dish_with_no_page_stops_it(self):
        with self.assertRaises(SystemExit):
            self.fetch(gone={"dish-3"})


if __name__ == "__main__":
    unittest.main()
