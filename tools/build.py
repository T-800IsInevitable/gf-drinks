#!/usr/bin/env python3
"""
Build the app's data for every restaurant in restaurants/.

Each restaurant is a folder with a restaurant.json naming the reader that
understands its allergen information (see tools/adapters/). A restaurant with
more than one guide (e.g. drinks and food) lists several: "readers": [...].
Folders starting with "_" or "." are skipped (use them for templates and drafts).

Writes:
  site/data/restaurants.json   the build time, and each restaurant's name, file, guide, stats, logo and fingerprint
  site/data/r/<id>.json        one restaurant's full menu and settings (unchanged byte for byte between builds
                               from the same guide and settings)

If .previous/ holds the menus that are live now (tools/fetch_previous.py),
each restaurant also gets "changes": what's different since the last guide.

If any restaurant fails to build, the whole build stops and nothing is
published, so the live app keeps its previous menus.

Usage:
  python tools/build.py               # all restaurants
  python tools/build.py starbucks-uk  # just one (for testing)
  python tools/build.py --previous DIR  # compare with menus saved somewhere else
"""
import argparse
import calendar
import hashlib
import importlib
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import changes  # noqa: E402  (needs the path above)
import asks  # noqa: E402
import cravings  # noqa: E402
from adapters.common import MONTHS, valid_until  # noqa: E402

# what the index (site/data/restaurants.json) says about each restaurant: enough to list it and find its file.
# The rest (tips, gaps, settings) is in the restaurant's own file, which the app always loads.
INDEX_KEYS = ("id", "name", "file", "source", "guide", "stats", "logo", "officialUrl", "osm", "hash")
# a guide file named in a reader's "source" ("Knoops allergen guide, March 2024 (Knoops_allergen_guide_March_2024.pdf, ...)")
PDF_NAME = re.compile(r"[\w.-]+\.pdf", re.I)


def end_date(runs):
    """'September to November 2026' -> '2026-11-30' (last day of the end month)."""
    m = re.search(r"(\w+)\s+to\s+(\w+)\s+(\d{4})", runs or "")
    if not m or m.group(2) not in MONTHS:
        return None
    y, mo = int(m.group(3)), MONTHS[m.group(2)]
    return f"{y:04d}-{mo:02d}-{calendar.monthrange(y, mo)[1]:02d}"


def merge(parts):
    """Combine several guides for one restaurant (e.g. drinks and food) into one menu.
    The header shows the first guide; the restaurant counts as out of date when any guide is."""
    if len(parts) == 1:
        return parts[0]
    guide = dict(parts[0]["guide"])
    ends = [p["guide"].get("validUntil") for p in parts if p["guide"].get("validUntil")]
    guide["validUntil"] = min(ends) if ends else None
    seen, notices = set(), []
    for n_part, p in enumerate(parts):
        for n in p.get("notices", []):
            if n["text"] not in seen:
                seen.add(n["text"])
                notices.append(n)
        for i in p["items"] + p["avoid"]:  # which guide a row's page numbers refer to ("guides" below)
            i["src"] = n_part
    return {
        "notices": notices,
        "source": " and ".join(p["source"] for p in parts),
        "guide": guide,
        "guides": [{**p["guide"], "source": p["source"]} for p in parts],
        "rule": " ".join(dict.fromkeys(p["rule"] for p in parts)),
        "sections": list(dict.fromkeys(s for p in parts for s in p["sections"])),
        "items": [i for p in parts for i in p["items"]],
        "avoid": [a for p in parts for a in p["avoid"]],
        "warnings": [w for p in parts for w in p.get("warnings", [])],
        "stats": {k: sum(p["stats"][k] for p in parts) for k in ("rows", "items", "avoid")},
    }


ROLES = {"part", "ingredient"}
# words that really are written in capitals (brands and abbreviations); any other all-capitals word in a name is the guide's styling
CAPS_WORDS = {"BBQ", "BLT", "IPA", "THIS", "UK", "USA", "PB", "KFC"}


def tidy_name(name):
    """'Americano (BLACK)' -> 'Americano (Black)'. Only item names: a quoted warning stays exactly as the guide wrote it.
    Case alone changes, so the app still finds a saved favourite and the changes list still matches it (both ignore case)."""
    return re.sub(r"\b[A-Z]{3,}\b", lambda m: m.group(0) if m.group(0) in CAPS_WORDS else m.group(0).capitalize(), name)


def apply_config(data, config, rid):
    """Corrections from restaurant.json, applied to the readers' output:
    "rename": {"Section|Name": "New name"} for a row whose guide name could be taken for another dish
      (Five Guys lists its hot dog sausage as "Hot Dog");
    "roles": {"Section" or "Section|Name": "part" | "ingredient"} for rows that aren't things to order as they
      are: parts of dishes (burger toppings) and ingredients listed on their own (milks). They get no staff card.
    A setting that matches nothing stops the build: the guide has changed, so it needs looking at again."""
    rows = data["items"] + data["avoid"]
    for key, new in (config.get("rename") or {}).items():
        hits = [i for i in rows if f"{i['section']}|{i['name']}" == key]
        if not hits:
            raise SystemExit(f"ERROR: {rid}/restaurant.json: rename {key!r} matches nothing in the guide. Check the guide, then update it.")
        for i in hits:
            i["name"] = new
    for key, role in (config.get("roles") or {}).items():
        if role not in ROLES:
            raise SystemExit(f"ERROR: {rid}/restaurant.json: role {role!r} for {key!r} isn't one of {sorted(ROLES)}.")
        hits = [i for i in rows if key in (i["section"], f"{i['section']}|{i['name']}")]
        if not hits:
            raise SystemExit(f"ERROR: {rid}/restaurant.json: roles {key!r} matches nothing in the guide. Check the guide, then update it.")
        for i in hits:
            i["role"] = role
    for i in rows:  # after the settings above, which are matched against the guide's own spelling
        i["name"] = tidy_name(i["name"])
    # the counts shown in the app are of things to order, so an ingredient listed on its own isn't one
    ingredients = sum(1 for i in data["items"] if i.get("role") == "ingredient")
    if ingredients:
        data["stats"]["items"] -= ingredients
        data["stats"]["ingredients"] = ingredients


# a mixed section ("Chocolate, Snacks & Bottled Drinks") is sorted by these words in each name: a drink word makes it a
# drink, a food word food, and both ("Chocolate Milkshake") both halves, so it's never hidden from either
DRINK_WORDS = (r"juice|drink|shot|smoothie|water|vitwater|tea|lemonade|cola|latte|macchiato|espresso|coffee|cappuccino|americano|"
               r"flat white|mocha|chai|frappe|milkshake|hot chocolate|milk(?!\s+chocolate)")
FOOD_WORDS = r"crisps|popcorn|cheese|chocolate|coin|panettone|bar|waffles?|biscuits?|cookie|shortbread|straw|sandwich"
DRINK_WORD = re.compile(rf"\b(?:{DRINK_WORDS})\b", re.I)
FOOD_WORD = re.compile(rf"\b(?:{FOOD_WORDS})\b", re.I)


def set_courses(data, config, rid):
    """Food or drink for every row, so the app shows a restaurant's food and drinks apart, with a count of each.
    restaurant.json "courses": {"drinks": [sections], "food": [sections], "addons": [sections], "mixed": [sections],
    "items": {"Section|Name": "food" or "drink"}}. A section in neither list (a new guide's seasonal section, say) shows
    under both Food and Drinks and warns, so it's never hidden from either half; with no courses setting, every section
    does (a new restaurant, until it gets one).
    Add-ons (syrups, toppings, milks, sauces) go with what they're added to and aren't counted as things to order.
    A section named there that the guide doesn't have only warns, because seasonal sections come and go."""
    cfg = config.get("courses") or {}
    drinks, food, addons, mixed = (set(cfg.get(k) or []) for k in ("drinks", "food", "addons", "mixed"))
    named = cfg.get("items") or {}  # "Section|Name": "food" or "drink", for an item its section's rule gets wrong
    for key, value in named.items():
        if value not in ("food", "drink"):
            raise SystemExit(f"ERROR: {rid}/restaurant.json courses.items {key!r} is {value!r}; it must be \"food\" or \"drink\"")
    rows = data["items"] + data["avoid"]
    have = {r["section"] for r in rows}
    for gone in sorted((drinks | food | addons | mixed) - have) + sorted(set(named) - {f"{r['section']}|{r['name']}" for r in rows}):
        print(f"  WARNING: {rid}/restaurant.json courses names {gone!r}, which this guide doesn't have")
    unnamed = sorted(have - drinks - food - mixed)
    for s in unnamed:
        print(f"  WARNING: {rid}: {s!r} isn't named as food or drinks in restaurant.json courses, so it shows under both. "
              "Add it to one of them")
    for r in rows:
        if f"{r['section']}|{r['name']}" in named:
            r["course"] = named[f"{r['section']}|{r['name']}"]
        elif r["section"] in mixed:
            # food words are looked for once the drink words are taken out, so "Hot Chocolate" is a drink only
            drink, food_word = DRINK_WORD.search(r["name"]), FOOD_WORD.search(DRINK_WORD.sub(" ", r["name"]))
            if not drink and not food_word:
                raise SystemExit(f"ERROR: {rid}: can't tell whether {r['name']!r} in {r['section']!r} is food or a drink. "
                                 "Add a word for it to DRINK_WORDS or FOOD_WORDS in tools/build.py.")
            r["course"] = "both" if drink and food_word else "drink" if drink else "food"
        else:
            r["course"] = "drink" if r["section"] in drinks else "both" if r["section"] in unnamed else "food"
        if r["section"] in addons:
            r["addon"] = True
    things = [i for i in data["items"] if not i.get("role") and not i.get("addon")]  # things to order, as the app counts them
    data["stats"]["food"] = sum(i["course"] in ("food", "both") for i in things)  # "both" counts in each half it shows in
    data["stats"]["drinks"] = sum(i["course"] in ("drink", "both") for i in things)


def build_one(folder):
    config = json.loads((folder / "restaurant.json").read_text(encoding="utf-8"))
    readers = config.get("readers") or ([config["reader"]] if config.get("reader") else [])
    if not readers:
        raise SystemExit(f"ERROR: {folder.name}/restaurant.json has no 'reader'")
    print(f"{config.get('name', folder.name)} ({', '.join(readers)})")
    parts = []
    for reader in readers:
        part = importlib.import_module(f"adapters.{reader}").build(folder, config)
        guide = part.setdefault("guide", {})
        # when to look again: the guide's own end date, else the end of the season it names, else its version date
        # plus the restaurant's recheckDays
        guide["validUntil"] = guide.get("validUntil") or end_date(guide.get("runs")) or valid_until(guide.get("version"), config)
        parts.append(part)
    data = merge(parts)
    apply_config(data, config, folder.name)
    set_courses(data, config, folder.name)
    cravings.set_cravings(data, config, folder.name)
    asks.set_asks(data, config, folder.name)
    # "sections": which go before the rest and which after, so a page opens on dishes, not on sauces. One the guide
    # doesn't have only warns, because seasonal sections come and go
    first, last = (config.get("sections", {}).get(k, []) for k in ("first", "last"))
    for s in first + last:
        if s not in data["sections"]:
            print(f"  WARNING: {folder.name}/restaurant.json: sections names {s!r}, which isn't in this guide")
    data["sections"].sort(key=lambda s: first.index(s) - len(first) if s in first else last.index(s) + 1 if s in last else 0)
    # "order": the order builder's words and which sections come first (parts of dishes). A section it names that
    # the guide no longer has stops the build, like a role that matches nothing.
    order = config.get("order")
    for s in (order or {}).get("first", []):
        if s not in data["sections"]:
            raise SystemExit(f"ERROR: {folder.name}/restaurant.json: order.first names {s!r}, which isn't a section in the guide. Check the guide, then update it.")
    # the chain's own mark, shown under Places and on its menu (tools/fetch_logos.py), copied in with the data
    logo = folder / "logo.png"
    if logo.exists():
        (ROOT / "site" / "data" / "logos").mkdir(parents=True, exist_ok=True)
        (ROOT / "site" / "data" / "logos" / f"{folder.name}.png").write_bytes(logo.read_bytes())
    # the guides themselves go out with the site, so an item's "Guide page 7" can open the guide at that page
    # (guideFiles: the source name each reader gave -> the published path)
    guide_files = {}
    for source in [g["source"] for g in data.get("guides", [])] or [data["source"]]:
        for name in PDF_NAME.findall(source):
            pdf = folder / "guides" / name
            if pdf.exists():
                (ROOT / "site" / "guides" / folder.name).mkdir(parents=True, exist_ok=True)
                (ROOT / "site" / "guides" / folder.name / name).write_bytes(pdf.read_bytes())
                guide_files[source] = f"guides/{folder.name}/{name}"
    meta = {
        "id": folder.name,
        "name": config["name"],
        "type": config.get("type", ""),
        "covers": config.get("covers", ""),
        "optionLabel": config.get("optionLabel", "option"),
        "officialUrl": config.get("officialUrl", ""),
        "tips": config.get("tips", []),
        "headline": config.get("headline", ""),  # the one tip that matters most, shown on the page once its full tips are folded
        "area": config.get("area", ""),
        "language": config.get("language", "en"),
        "reviewed": config.get("reviewed"),
        "gaps": config.get("gaps", []),
        "latestGuide": config.get("latestGuide"),  # when we last looked for a newer guide, and what we found
        "logo": f"data/logos/{folder.name}.png" if logo.exists() else "",
        "order": order,
        "osm": config.get("osm", []),  # what OpenStreetMap calls this chain's branches, for "Near me"
        "guideFiles": guide_files,
    }
    print(f"  {data['stats']['rows']} rows -> {data['stats']['items']} with no gluten ingredients, {data['stats']['avoid']} to avoid"
          + (f", {data['stats']['ingredients']} ingredients listed on their own" if data["stats"].get("ingredients") else ""))
    for w in data.get("warnings", []):
        print("  WARNING:", w)
    return meta, data


AVOID_FLOOR = 5    # a live menu, or one guide of it, with this many Avoid rows is judged, however small their share
AVOID_SHARE = 0.1  # and so is one whose Avoid rows are this share of it, however few they are


def avoid_parts(menu):
    """The menu's rows by part: {part: (names on the Avoid list, names on the list)}. The parts are the whole menu
    ("all") and each guide of a merged one (a row's "src"), so one guide's reader failing isn't hidden by the other
    guide's rows. Names are compared without case or spacing, whatever section they sit in."""
    parts = {}
    for listed, rows in ((0, menu.get("avoid") or []), (1, menu.get("items") or [])):
        for r in rows:
            for part in {"all"} | ({f"guide {r['src'] + 1}"} if isinstance(r.get("src"), int) else set()):
                parts.setdefault(part, (set(), set()))[listed].add(" ".join(str(r.get("name") or "").lower().split()))
    return parts


def avoid_drop(prev, full, folder):
    """A reader that stops seeing a guide's gluten marks (a new font, a new tick) fails open: rows that were on the
    Avoid list turn up on the list. A menu that changes with the season looks different: its Avoid rows leave the
    menu altogether. So the build stops when, in the whole menu or in one guide of a merged one,
      - AVOID_FLOOR or more of the live Avoid rows still on the menu, or more than a third of them, are now listed
        with no gluten ingredients, or
      - more than two thirds of the live Avoid rows have left the menu and the Avoid share fell by a third as well
        (a guide that renamed everything and lost its marks at once),
    unless restaurant.json's "avoidDropOk" names this very guide (the owner has checked the change against it). A part
    is judged when it has AVOID_FLOOR live Avoid rows or more, or when they are AVOID_SHARE of it, however few; a
    single row moving is a recipe change unless the part is one of those."""
    if not prev:
        return
    was, now = avoid_parts(prev), avoid_parts(full)
    found = None
    for part, (avoid0, items0) in sorted(was.items()):
        if part not in now or not avoid0:
            continue
        avoid1, items1 = now[part]
        share0 = len(avoid0) / (len(avoid0) + len(items0))
        share1 = len(avoid1) / max(1, len(avoid1) + len(items1))
        judged = len(avoid0) >= AVOID_FLOOR or share0 >= AVOID_SHARE
        moved = sorted(avoid0 & items1 - avoid1)
        gone = avoid0 - avoid1 - items1
        still = len(avoid0) - len(gone)
        where = "" if part == "all" else f" ({part} of {len(was) - 1})"
        if moved and (len(moved) >= AVOID_FLOOR or len(moved) > still / 3) and (len(moved) >= 2 or judged):
            found = (f"{len(moved)} of the {still} Avoid rows{where} still on the menu are now listed with no gluten ingredients "
                     f"({', '.join(moved[:4])}{'...' if len(moved) > 4 else ''})")
            break
        if judged and len(gone) > len(avoid0) * 2 / 3 and share1 < share0 * 2 / 3:
            found = (f"{len(gone)} of the {len(avoid0)} Avoid rows{where} have left the menu and the Avoid list fell from "
                     f"{share0:.0%} to {share1:.0%} of it")
            break
    if not found:
        return
    config = json.loads((folder / "restaurant.json").read_text(encoding="utf-8"))
    if config.get("avoidDropOk") and config["avoidDropOk"] == full.get("source"):
        print(f"  {found}: accepted for this guide (avoidDropOk)")
        return
    raise SystemExit(f"ERROR: {folder.name}: {found}. A reader that misses the guide's gluten marks looks like this. Check the "
                     f"guide; if the change is real, set \"avoidDropOk\" in restaurant.json to {full.get('source')!r}. On a "
                     "guide-watch/ branch that goes in a pull request of your own, merged first: the guard lets that branch "
                     "change only the guides.")


def main():
    ap = argparse.ArgumentParser(description="Build every restaurant's menu into site/data/.")
    ap.add_argument("ids", nargs="*", help="only these restaurants (for testing)")
    ap.add_argument("--previous", type=Path, default=ROOT / ".previous", help="folder with the live menus to compare with")
    args = ap.parse_args()
    only = set(args.ids)
    out = ROOT / "site" / "data"
    (out / "r").mkdir(parents=True, exist_ok=True)
    built = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    index = []
    folders = sorted(p for p in (ROOT / "restaurants").iterdir()
                     if p.is_dir() and not p.name.startswith(("_", ".")) and (not only or p.name in only))
    if not folders:
        raise SystemExit("ERROR: no restaurants found")
    for folder in folders:
        meta, data = build_one(folder)
        # the build time goes in the index only: a menu file that hasn't changed stays byte for byte the same, so a
        # phone's "has it changed?" check gets "not modified" instead of downloading every menu after every release
        full = {**meta, **data}
        prev_path = args.previous / "r" / f"{meta['id']}.json"
        prev = json.loads(prev_path.read_text(encoding="utf-8")) if prev_path.exists() else None
        avoid_drop(prev, full, folder)
        full["changes"] = changes.compare(prev, full)
        if prev and prev.get("source") == full["source"]:
            print("  same guide as the live menu" + (f"; keeping its changes {changes.summary(full['changes'])}" if full["changes"] else ""))
        else:
            print("  changes", changes.summary(full["changes"]))
        # a fingerprint of everything the app shows, so it can tell a changed menu from an unchanged one by comparing
        # two short strings rather than the whole file
        full["hash"] = hashlib.sha256(json.dumps(full, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]
        (out / "r" / f"{meta['id']}.json").write_text(json.dumps(full, indent=1, ensure_ascii=False), encoding="utf-8")
        entry = {**full, "file": f"data/r/{meta['id']}.json"}
        index.append({k: entry[k] for k in INDEX_KEYS if k in entry})
    (out / "restaurants.json").write_text(json.dumps({"built": built, "restaurants": index}, indent=1, ensure_ascii=False),
                                          encoding="utf-8")
    print(f"Wrote {len(index)} restaurant(s) to {out}")


if __name__ == "__main__":
    main()
