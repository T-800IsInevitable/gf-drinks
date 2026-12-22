#!/usr/bin/env python3
"""
Save a snapshot of Bill's allergen guide, for tools/adapters/bills_uk_json.py to build the menu from.

Bill's publishes no allergen guide as a file: its menus are web pages (menus.tenkites.com/bills/bills) where each dish
has a box that says in words what it is suitable for, contains and may contain. This reads the usual menus and their
gluten free copies, one at a time with a pause between, and writes what they say to
restaurants/bills-uk/guides/bills-allergens-<date>.json. Run it by hand when the app says the menu is due a re-check or
Bill's changes its menu; then open a pull request as for any new guide.

Nothing is written unless every page reads cleanly: an unknown menu, a dish with no name, or words that disagree with
the page's own label codes stop the run, so the app keeps the menu it has.

Usage:
  python tools/fetch_bills.py
"""
import json
import re
import sys
import time
from datetime import date
from pathlib import Path

from fetch_nandos import get, text

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "restaurants" / "bills-uk" / "guides"
SITE = "https://menus.tenkites.com/bills/bills"
PAUSE = 8  # at 1.5 seconds the same host stopped answering
MENUS = {"Breakfast", "Brunch, Lunch & Dinner", "Kids Menu", "Desserts", "Drinks Menu", "Gluten Free Breakfast Menu",
         "Gluten-Free Brunch, Lunch & Dinner", "Gluten-Free Kids Menu"}
LEFT_OUT = re.compile(r"seasonal|christmas|new year|festive", re.I)  # set menus for a few weeks
GLUTEN = "Cereals containing Gluten"
COELIAC = "Suitable for Coeliacs"


def menus(page):
    """(id, name) of each menu in the page's chooser, in its order; stops on one this file doesn't know."""
    found = {}
    for gid, name in re.findall(r'<a href="#"\s+data-menu-code="[^"]*"\s+data-menu-identifier="([0-9a-f-]{36})"[^>]*>(.*?)</a>', page, re.S):
        name = text(name)
        if name in MENUS:
            found[gid] = name
        elif not LEFT_OUT.search(name):
            raise ValueError(f"a menu this tool doesn't know: {name!r}. Add it to MENUS or LEFT_OUT")
    return list(found.items())


def cereals(words):
    return sorted({c.strip() for x in re.findall(rf"{GLUTEN} \(([^)]*)\)", words) for c in x.split(",")})


def dishes(page):
    """Every dish of one menu: its section, name, description, gluten words and whether it's marked for coeliacs."""
    page = re.sub(r"<(style|script).*?</\1>|<!--.*?-->", "", page, flags=re.S)
    codes = {text(name): code for code, name in re.findall(r'data-label-id="(\d+)"[^>]*data-label-name="([^"]*)"', page)}
    if not {GLUTEN, COELIAC} <= set(codes):
        raise ValueError("no label codes for gluten and coeliacs")
    heading, box = r'<\w+[^>]*class="k10-course__name k10-w-course__name', '<div class="k10-popover" '
    top, section, out = "", "", []
    parts = re.split(f"(?={heading})|(?={box})", page)
    for before, part in zip(parts, parts[1:]):
        if not part.startswith(box):
            level, name = re.match(r'<(?:\w+)[^>]*class="([^"]*)"[^>]*>(.*?)</', part, re.S).groups()
            # the name can sit in a tag of its own inside the heading
            name = text(re.match(r"<(\w+)[^>]*>(.*?)</\1>", part, re.S)[2]) or text(name)
            top, section = (top, name) if "level_2" in level else (name, "")
            continue
        named = re.search(r'class="k10-(?:recipe|byo-item)__name [^>]*>(.*?)</', part, re.S)
        about = re.search(r'class="k10-(?:recipe__desc|byo-item__description) [^>]*>(.*?)</div>', part, re.S)
        name = text(named[1]) if named else ""
        if not name:
            raise ValueError("a dish with no name")
        says = {k: re.sub(r"^[^:]*:\s*", "", text(v)) for k, v in
                re.findall(r'<div class="k10-popover__labels k10-popover__labels_(\w+)[^>]*>(.*?)</div>', part, re.S)}
        contains, may = says.get("contain", ""), says.get("may", "")
        d = {"menuSection": top, "section": section, "name": name, "about": text(about[1]) if about else "",
             "contains": GLUTEN in contains, "mayContain": GLUTEN in may,
             "cereals": cereals(contains), "mayCereals": cereals(may),
             "coeliac": "Coeliacs" in says.get("suitable", "")}
        # the same marks as numbers, on the dish's own box just before
        ids = re.search(r'data-all-labels="([^"]*)" data-no-may-labels="([^"]*)"[^<]*>\s*$', before)
        every, sure = (set(x.split(",")) for x in ids.groups()) if ids else (set(), set())
        if not ids or (codes[GLUTEN] in sure, codes[GLUTEN] in every, codes[COELIAC] in every) != (
                d["contains"], d["contains"] or d["mayContain"], d["coeliac"]):
            raise ValueError(f"{name}: the words and the label codes disagree about gluten")
        out.append(d)
    if not out:
        raise ValueError("no dishes")
    return out


def about(page):
    """The page's own introduction, word for word."""
    found = re.search(r"Not all ingredients are listed on the menu.*?using shared equipment with other ingredients\.", text(page))
    if not found:
        raise ValueError("no introduction")
    return found[0]


def main():
    snapshot = {"source": SITE, "fetched": date.today().isoformat(), "about": "", "menus": []}
    for gid, name in menus(get(SITE)):
        time.sleep(PAUSE)
        try:
            page = get(f"{SITE}?mguid={gid}")
            found = dishes(page)
            if name == "Gluten-Free Brunch, Lunch & Dinner":
                snapshot["about"] = about(page)
        except Exception as e:
            raise SystemExit(f"ERROR: {name}: {e}. Nothing written.")
        snapshot["menus"].append({"name": name, "dishes": found})
        print(f"{name}: {len(found)} dishes", flush=True)
    missing = MENUS - {m["name"] for m in snapshot["menus"]}
    if missing:
        raise SystemExit(f"ERROR: no {', '.join(sorted(missing))} in Bill's chooser. Nothing written.")
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"bills-allergens-{snapshot['fetched']}.json"
    path.write_text(json.dumps(snapshot, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"Wrote {sum(len(m['dishes']) for m in snapshot['menus'])} dishes to {path}")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main()
