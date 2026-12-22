"""Tests for tools/changes.py. Run: python -m unittest discover -s tests"""
import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import changes  # noqa: E402


def menu(source, items=(), avoid=(), **extra):
    return {"source": source, "guide": {"title": f"{source} guide"}, "items": list(items), "avoid": list(avoid), **extra}


def ok(name, section="Drinks", **how):
    return {"name": name, "section": section, "order": "asis", **how}


def bad(name, section="Drinks"):
    return {"name": name, "section": section, "gluten": ["WHEAT"]}


class Compare(unittest.TestCase):
    def test_nothing_to_compare_with(self):
        self.assertIsNone(changes.compare(None, menu("b.pdf", [ok("Tea")])))

    def test_same_guide_keeps_the_live_changes(self):
        live = menu("a.pdf", [ok("Tea")], changes={"since": "old", "added": [{"name": "Tea"}]})
        self.assertEqual(changes.compare(live, menu("a.pdf", [ok("Tea")])), live["changes"])

    def test_item_that_now_contains_gluten(self):
        c = changes.compare(menu("a.pdf", [ok("Latte")]), menu("b.pdf", avoid=[bad("Latte")]), date(2026, 10, 1))
        self.assertEqual([x["name"] for x in c["nowAvoid"]], ["Latte"])
        self.assertEqual(c["nowAvoid"][0]["gluten"], ["WHEAT"])
        self.assertEqual(c["date"], "2026-10-01")
        self.assertEqual(c["since"], "a.pdf guide")

    def test_the_date_noticed_is_the_uk_date(self):
        # 23:30 UTC on 1 July is 00:30 on 2 July in the UK: the runner's own clock would say the 1st
        class Late(datetime):
            @classmethod
            def now(cls, tz=None):
                return datetime(2026, 7, 1, 23, 30, tzinfo=timezone.utc).astimezone(tz)
        with mock.patch.object(changes, "datetime", Late):
            c = changes.compare(menu("a.pdf", [ok("Latte")]), menu("b.pdf", avoid=[bad("Latte")]))
        self.assertEqual(c["date"], "2026-07-02")

    def test_no_time_zone_data_falls_back_to_the_machines_date(self):
        # a Windows Python without the tzdata package mustn't stop the build
        with mock.patch.object(changes, "ZoneInfo", side_effect=changes.ZoneInfoNotFoundError("Europe/London")):
            c = changes.compare(menu("a.pdf", [ok("Latte")]), menu("b.pdf", avoid=[bad("Latte")]))
        self.assertEqual(c["date"], date.today().isoformat())

    def test_item_no_longer_to_avoid(self):
        c = changes.compare(menu("a.pdf", avoid=[bad("Mocha")]), menu("b.pdf", [ok("Mocha")]))
        self.assertEqual([x["name"] for x in c["nowOk"]], ["Mocha"])

    def test_ordered_differently(self):
        was = ok("Latte", order="any", ok=["oat", "soya"])
        now = ok("Latte", order="except", ok=["soya"], **{"not": ["oat"]})
        c = changes.compare(menu("a.pdf", [was]), menu("b.pdf", [now]))
        self.assertEqual(len(c["changed"]), 1)
        self.assertEqual(c["changed"][0]["was"]["order"], "any")
        self.assertEqual(c["changed"][0]["now"]["not"], ["oat"])

    def test_new_and_gone(self):
        c = changes.compare(menu("a.pdf", [ok("Old")]), menu("b.pdf", [ok("New")], [bad("Cake")]))
        self.assertEqual([x["name"] for x in c["added"]], ["New"])
        self.assertEqual([x["name"] for x in c["removed"]], ["Old"])
        self.assertEqual(c["newAvoid"], 1)

    def test_renamed_section_is_not_a_change(self):
        c = changes.compare(menu("a.pdf", [ok("Tea", "Hot drinks")]), menu("b.pdf", [ok("Tea", "Teas")]))
        self.assertFalse(c["added"] or c["removed"] or c["changed"])
        self.assertIn("no changes", changes.summary(c))

    def test_of_two_dishes_with_one_name_the_one_left_isnt_taken_for_the_other(self):
        # Chicken in Bowls and Chicken in Wraps: when only one is left, the Bowls one is gone, not renamed
        two = [ok("Chicken", "Bowls"), ok("Chicken", "Wraps")]
        c = changes.compare(menu("a.pdf", two), menu("b.pdf", two[1:]))
        self.assertEqual([(x["section"], x["name"]) for x in c["removed"]], [("Bowls", "Chicken")])
        # and one that was to avoid doesn't make two new dishes of its name "no longer to avoid"
        c = changes.compare(menu("a.pdf", avoid=[bad("Chicken", "Rolls")]), menu("b.pdf", two))
        self.assertEqual((c["nowOk"], len(c["added"])), ([], 2))
        # the warning stays as wide as it was: any dish of that name now to avoid is said
        c = changes.compare(menu("a.pdf", two[:1]), menu("b.pdf", avoid=[bad("Chicken", "Wraps"), bad("Chicken", "Salads")]))
        self.assertEqual(len(c["nowAvoid"]), 2)

    def test_same_guide_but_an_item_is_now_to_avoid(self):
        # a corrected reading of the same guide: what turned out to contain gluten is still said
        was = menu("a.pdf", [ok("Tea"), ok("Latte")])
        now = menu("a.pdf", [ok("Tea")], [bad("Latte")])
        c = changes.compare(was, now, date(2026, 12, 22))
        self.assertEqual(([x["name"] for x in c["nowAvoid"]], c["reread"], c["since"], c["date"]),
                         (["Latte"], True, "a.pdf guide", "2026-12-22"))
        self.assertFalse(c["added"] or c["removed"] or c["changed"] or c["nowOk"])
        # on top of the changes this guide came with, which no longer call it new
        live = {"since": "old", "sinceSource": "old.pdf", "date": "2026-12-01", "nowAvoid": [], "nowOk": [], "changed": [],
                "added": [{"name": "Latte", "section": "Drinks"}, {"name": "Tea", "section": "Drinks"}], "removed": [], "newAvoid": 0}
        c = changes.compare({**was, "changes": live}, now)
        self.assertEqual(([x["name"] for x in c["nowAvoid"]], [x["name"] for x in c["added"]], c["since"], c["date"]),
                         (["Latte"], ["Tea"], "old", "2026-12-01"))
        self.assertNotIn("reread", c)
        # the next build of the same guide keeps it, without adding it twice
        self.assertEqual(changes.compare({**now, "changes": c}, now), c)


if __name__ == "__main__":
    unittest.main()
