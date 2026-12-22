"""
tools/adapters/notices.py: the guides' own warnings, word for word. The sentences below are from the guides.

Run: python -m unittest discover -s tests
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from adapters.notices import _kind, _sentences  # noqa: E402


class Sentences(unittest.TestCase):
    def test_a_warning_after_a_list_is_kept_without_the_lists_last_point(self):
        note = ("Please note: Although some of our products are made with Gluten free oats, we list OATS as an allergen. These products may "
                "not be suitable for individuals with coeliac disease or gluten allergies due to in-store handling methods.")
        for bullet in ("•", "●"):  # one page of the guide uses each
            self.assertEqual(_sentences(f"{bullet} Soya {bullet} Molluscs e.g. Mussels\n{note}"), [note])
        self.assertEqual(_kind(note), "cross-contact")

    def test_a_sentence_that_leads_into_a_list_is_kept_and_its_points_are_not(self):
        claim = "We offer a wide range of gluten-free dishes, which are marked ‘GF’ on our menus and accredited by Coeliac UK."
        self.assertEqual(_sentences(f"GLUTEN-FREE {claim} • Dough balls and other starters"), [claim])
        self.assertEqual(_sentences(f"GLUTEN-FREE\n{claim[:-1]} • Dough balls"), [claim[:-1]])
        self.assertEqual(_kind(claim), "accreditation")

    def test_a_kitchen_with_allergens_in_it_is_a_cross_contact_warning(self):
        self.assertEqual(_kind("However, our ingredients are used and handled in environments where allergens are present."), "cross-contact")


if __name__ == "__main__":
    unittest.main()
