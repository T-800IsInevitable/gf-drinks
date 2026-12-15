"""
Trip packs (site/trips.js): a city kept for a trip is saved whole on the phone (places, hours, tips and the coeliac card
for its language) with the date it was kept. A kept city the live list has dropped still opens from its pack; the live
list wins whenever it has the city; a damaged pack is ignored, never half-used. Runs trips.js in Node.
"""
import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")
RUN = """
const t = require(process.env.GF_TRIPS);
let s = "";
process.stdin.on("data", (x) => (s += x)).on("end", () => {
  const { op, trips, cities, phrases, id, today } = JSON.parse(s);
  let out;
  if (op === "clean") out = t.clean(trips);
  else if (op === "pack") out = t.pack(cities[id], phrases[cities[id].language], today);
  else if (op === "fill") { const from = t.fill(t.clean(trips), cities, phrases); out = { from, cities, phrases }; }
  else if (op === "refresh") { const k = t.clean(trips); t.refresh(k, cities, phrases); out = k; }
  process.stdout.write(JSON.stringify(out));
});
"""


def city(**kw):
    c = {"name": "Berlin", "language": "de", "checked": "2026-11-20", "list": {"by": "DZG"}, "sections": ["Cafés"], "tips": ["Ask"], "bounds": {"lat": [52.3, 52.7], "lon": [13.1, 13.8]},
         "places": [{"name": "Café A", "section": "Cafés", "locations": [{"area": "Mitte", "lat": 52.5, "lon": 13.4}]}]}
    c.update(kw)
    return c


CARD = {"language": "German", "card": {"1": {"text": "Ich habe Zöliakie."}}}


def call(op, **kw):
    out = subprocess.run([NODE, "-e", RUN], input=json.dumps({"op": op, **kw}), capture_output=True, text=True,
                         env={**os.environ, "GF_TRIPS": str(ROOT / "site" / "trips.js")}, check=True)
    return json.loads(out.stdout)


@unittest.skipUnless(NODE, "needs Node.js")
class Trips(unittest.TestCase):
    def test_a_pack_holds_the_city_the_card_and_the_date_it_was_kept(self):
        p = call("pack", cities={"berlin": city()}, phrases={"de": CARD}, id="berlin", today="2026-12-15")
        self.assertEqual((p["saved"], p["city"]["name"], p["card"]["language"]), ("2026-12-15", "Berlin", "German"))

    def test_damaged_packs_are_ignored_whole(self):
        good = {"saved": "2026-12-15", "city": city(), "card": CARD}
        trips = {"berlin": good, "BAD ID": good, "nodate": dict(good, saved="soon"), "nocity": {"saved": "2026-12-15", "city": {"name": "X"}},
                 "noplaces": dict(good, city=city(places=None)), "arr": [1]}
        self.assertEqual(list(call("clean", trips=trips)), ["berlin"])
        for raw in (None, [], "x", 3):
            self.assertEqual(call("clean", trips=raw), {})

    def test_a_kept_city_the_live_list_dropped_opens_from_its_pack_and_is_named(self):
        trips = {"berlin": {"saved": "2026-12-01", "city": city(), "card": CARD}}
        got = call("fill", trips=trips, cities={}, phrases={})
        self.assertEqual((got["from"], list(got["cities"]), list(got["phrases"])), (["berlin"], ["berlin"], ["de"]))

    def test_the_live_city_and_card_win_when_the_list_has_them(self):
        trips = {"berlin": {"saved": "2026-12-01", "city": city(checked="2026-01-01"), "card": CARD}}
        live, card = city(checked="2026-12-10"), dict(CARD, language="Deutsch")
        got = call("fill", trips=trips, cities={"berlin": live}, phrases={"de": card})
        self.assertEqual((got["from"], got["cities"]["berlin"]["checked"], got["phrases"]["de"]["language"]), ([], "2026-12-10", "Deutsch"))

    def test_a_refresh_replaces_the_pack_with_the_live_city_and_keeps_the_date_it_was_kept(self):
        trips = {"berlin": {"saved": "2026-12-01", "city": city(checked="2026-01-01"), "card": CARD}, "gone": {"saved": "2026-12-01", "city": city(), "card": None}}
        got = call("refresh", trips=trips, cities={"berlin": city(checked="2026-12-10")}, phrases={"de": CARD})
        self.assertEqual((got["berlin"]["saved"], got["berlin"]["city"]["checked"]), ("2026-12-01", "2026-12-10"))
        self.assertEqual(got["gone"]["city"]["checked"], "2026-11-20")  # not on the live list: left as kept


if __name__ == "__main__":
    unittest.main()
