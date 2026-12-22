"""
The questions worth asking about a dish before ordering it. The guides list ingredients, not how a dish is cooked, so
these are the app's own questions and claim nothing. Each restaurant.json holds a hand-checked map:

    "asks": {"Espresso": "jug", "Espresso|Americano": "none", "Sides|Chips": "fryer"}

A key is a section or "Section|Name", which beats its section; a value is one of ASKS, a list of them, or "none" (looked
at, nothing to ask). A section's "jug" reaches only its hot drinks, going by their cravings (tools/cravings.py).
Nothing is guessed from a name: a dish that sounds fried, toasted or steamed and isn't in the map gets a build warning.
A name the guide doesn't have warns too and never stops the build, because dishes come and go and a new Avoid list
mustn't wait for it. A mistyped question does stop it.
"""
import re

ASKS = ("fryer", "toaster", "jug")
FOOD = re.compile(r"\b(?:chips|fries|hash browns?|hall?o+u?m\w*|\w*oumi|wings|fritters?|tempura|crackers?|squid|nuggets|goujons|falafel|toast|toasties?|tostati|panini)\b", re.I)
DRINK = re.compile(r"\b(?:latte|cappuccino|flat white|macchiato|cortado|mocha|hot chocolate|babyccino|bambinoccino)\b", re.I)


def unlooked(items, cfg):
    """The dishes that sound as if they need a question and that the map says nothing about."""
    return [k for i in items if not i.get("role")
            for k in [f"{i['section']}|{i['name']}"]
            if k not in cfg and i["section"] not in cfg
            and (FOOD.search(i["name"]) if i.get("course") == "food" else "hot" in i.get("cravings", []) and DRINK.search(i["name"]))]


def set_asks(data, config, rid):
    cfg = config.get("asks") or {}
    for k, v in cfg.items():
        if v != "none" and not (v and set(v if isinstance(v, list) else [v]) <= set(ASKS)):
            raise SystemExit(f"ERROR: {rid}/restaurant.json asks {k!r} is {v!r}; it must be {', '.join(ASKS)}, a list of them, or none")
    rows = data["items"] + data["avoid"]
    for k in sorted(set(cfg) - {i["section"] for i in rows} - {f"{i['section']}|{i['name']}" for i in rows}):
        print(f"  WARNING: {rid}/restaurant.json asks names {k!r}, which this guide doesn't have")
    for k in unlooked(data["items"], cfg):
        print(f"  WARNING: {rid}: {k!r} may need a question about the fryer, toaster or milk jug. Add it to restaurant.json asks, or say \"none\"")
    for i in data["items"]:
        own = cfg.get(f"{i['section']}|{i['name']}")
        v = own or cfg.get(i["section"], "none")
        out = [] if v == "none" or i.get("role") else v if isinstance(v, list) else [v]
        if not own and "hot" not in i.get("cravings", []):
            out = [a for a in out if a != "jug"]
        if out:
            i["asks"] = out
