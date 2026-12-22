"""
The questions worth asking about a dish (tools/asks.py): the fryer for chips, the milk jug for a latte. They come from a
hand-checked map in each restaurant.json, never from a guess at the dish's name.
"""
import io
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import asks  # noqa: E402


def run(rows, config, avoid=()):
    data, out = {"items": [dict(r) for r in rows], "avoid": [dict(a) for a in avoid]}, io.StringIO()
    with redirect_stdout(out):
        asks.set_asks(data, {"asks": config}, "x")
    return {i["name"]: i.get("asks") for i in data["items"]}, out.getvalue(), data


CHIPS = {"section": "Sides", "name": "Chips", "course": "food", "cravings": ["snack"]}
SLAW = {"section": "Sides", "name": "Slaw", "course": "food", "cravings": ["snack"]}
LATTE = {"section": "Coffee", "name": "Latte", "course": "drink", "cravings": ["hot"]}
ICED = {"section": "Coffee", "name": "Iced Latte", "course": "drink", "cravings": ["cold"]}
BLACK = {"section": "Coffee", "name": "Americano", "course": "drink", "cravings": ["hot"]}


class Asks(unittest.TestCase):
    def test_a_dish_gets_the_questions_its_map_gives_it_and_no_other_does(self):
        got, out, _ = run([CHIPS, SLAW], {"Sides|Chips": "fryer"})
        self.assertEqual(got, {"Chips": ["fryer"], "Slaw": None})
        self.assertNotIn("WARNING", out)

    def test_a_section_asks_about_the_jug_for_its_hot_drinks_only_and_a_dish_can_say_none(self):
        got, _, _ = run([LATTE, ICED, BLACK], {"Coffee": "jug", "Coffee|Americano": "none"})
        self.assertEqual(got, {"Latte": ["jug"], "Iced Latte": None, "Americano": None})

    def test_two_questions(self):
        self.assertEqual(run([CHIPS], {"Sides|Chips": ["fryer", "toaster"]})[0]["Chips"], ["fryer", "toaster"])

    def test_parts_and_the_avoid_list_get_none(self):
        got, _, data = run([dict(CHIPS, role="part")], {"Sides": "fryer"}, avoid=[SLAW])
        self.assertEqual(got, {"Chips": None})
        self.assertNotIn("asks", data["avoid"][0])

    def test_a_likely_dish_with_no_entry_is_a_warning_and_never_a_guess(self):
        got, out, _ = run([CHIPS, LATTE], {})
        self.assertEqual(got, {"Chips": None, "Latte": None})
        self.assertIn("Sides|Chips", out)
        self.assertIn("Coffee|Latte", out)

    def test_a_name_the_guide_no_longer_has_warns_and_does_not_hold_back_a_new_menu(self):
        self.assertIn("Sides|Wedges", run([SLAW], {"Sides|Wedges": "fryer"})[1])

    def test_a_mistyped_question_stops_the_build(self):
        for bad in ("frier", ["fryer", "none"], []):
            with self.assertRaises(SystemExit):
                run([CHIPS], {"Sides|Chips": bad})


if __name__ == "__main__":
    unittest.main()
