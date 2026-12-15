"""
"What can I have?": what each dish to order would satisfy (a hot drink, a cold one, breakfast, something sweet, a proper
meal, a snack), so the app can list them across every chain. The guides' own section names can't be trusted for this
(Five Guys lists its coffees under Breakfast), so each restaurant.json holds a hand-checked map:

    "cravings": {
      "sections": {"Hot Drinks": "hot", "Desserts": "sweet", "Drinks": "drink",
                   "Bottled": {"food": "snack", "drink": "cold"}},
      "items": {"Starters|Sriracha": "none", "Hot Food|Hash Browns": ["breakfast", "snack"]}
    }

A value is one of CRAVINGS, a list of them, "drink" (hot or cold by the dish's own name) or "none" (not something to have
as it is: a retail tube, a milk cup). A section can give one value for its food and one for its drinks. An item's entry
beats its section's. Parts of dishes, add-ons and ingredients (rows with a role or addon) and the Avoid list get nothing.
A section the map doesn't name goes under "other", with a warning and never a failure: a new guide mustn't be blocked.
A value that isn't one of these is a typing mistake in the map, so it stops the build.
"""
import re

CRAVINGS = ("hot", "cold", "breakfast", "sweet", "meal", "snack", "other")

# a drink is hot unless its name says otherwise
COLD = re.compile(r"\b(?:iced?|ice|over ice|frappe|frappuccino\w*|frozen|smoothie|milkshake|shake|juice|lemonade|limonata|aranciata|spritz|"
                  r"water|still|sparkling|sparkle|fizz|kombucha|seltzer|refresha|cold|vitwater|cola|coke|fanta|sprite|tonic|ginger beer|"
                  r"squash|cordial|cartons?|crush|nojito|appletiser|pepsi|dr pepper|irn-bru|robinsons|oasis|tizer|lucozade|soda|press[eé])\b", re.I)
EITHER = re.compile(r"\b(?:hot or iced|iced or hot|hot or cold|cold or hot)\b", re.I)
# and one is hot only when its name says it is a coffee, tea or hot chocolate; any other name is left to the map (see by_name)
HOT = re.compile(r"\b(?:hot|teas?|coffee|latte|americano|espresso|cappuccino|flat white|mocha|macchiato|cortado|chai|chocolate|matcha|hojicha|filter|"
                 r"ristretto|babyccino|brew|bianco|chemex|clover|pour over|french press|eggnog|herbal|green|earl grey|peppermint|chamomile|hibiscus|"
                 r"jasmine|cocoa|caffe|decaf)\b", re.I)


def by_name(name):
    """["hot"], ["cold"], both for "hot or iced", or [] when the name says nothing either way (a soft drink brand, an
    ingredient): the map has to say, so a new guide's new drink is never quietly called hot."""
    if EITHER.search(name):
        return ["hot", "cold"]
    return ["cold"] if COLD.search(name) else ["hot"] if HOT.search(name) else []


def _values(value, where, rid):
    """A map entry as a list of cravings; "drink" is left for the dish's name to decide."""
    vals = value if isinstance(value, list) else [value]
    if not vals:
        raise SystemExit(f"ERROR: {rid}/restaurant.json cravings {where} is empty; say \"none\" for a dish that isn't one to have as it is")
    for v in vals:
        if v not in CRAVINGS and v not in ("drink", "none") or (isinstance(value, list) and v in ("drink", "none")):
            raise SystemExit(f"ERROR: {rid}/restaurant.json cravings {where} is {v!r}; it must be one of {', '.join(CRAVINGS)}"
                             f"{'' if isinstance(value, list) else ', drink or none'}")
    return vals


def set_cravings(data, config, rid):
    cfg = config.get("cravings")
    if not cfg:
        print(f"  WARNING: {rid}/restaurant.json has no cravings map, so everything shows under Other in What can I have?")
        cfg = {}
    sections, named = cfg.get("sections") or {}, cfg.get("items") or {}
    for s, v in sections.items():  # checked whole, so a typo is found whichever dishes the guide has this time
        for half in ([v[k] for k in v] if isinstance(v, dict) else [v]):
            _values(half, f"sections {s!r}", rid)
        if isinstance(v, dict) and not set(v) <= {"food", "drink"}:
            raise SystemExit(f"ERROR: {rid}/restaurant.json cravings sections {s!r} may only say \"food\" and \"drink\"")
    for k, v in named.items():
        _values(v, f"items {k!r}", rid)
    rows = [i for i in data["items"] if not i.get("role") and not i.get("addon")]
    have = {i["section"] for i in rows}
    gone = sorted(set(sections) - {i["section"] for i in data["items"] + data["avoid"]}) + \
        sorted(set(named) - {f"{i['section']}|{i['name']}" for i in data["items"] + data["avoid"]})
    for g in gone:
        print(f"  WARNING: {rid}/restaurant.json cravings names {g!r}, which this guide doesn't have")
    if cfg:
        for s in sorted(have - set(sections)):
            print(f"  WARNING: {rid}: {s!r} isn't in restaurant.json cravings, so its dishes show under Other. Add it")
    for i in rows:
        key = f"{i['section']}|{i['name']}"
        v = named.get(key, sections.get(i["section"]))
        if isinstance(v, dict):  # "both" is a drink named after a food: it goes where its drink half does
            half = "food" if i.get("course") == "food" else "drink"
            v = v.get(half)
            if v is None:
                print(f"  WARNING: {rid}: {key!r} is {half} and cravings gives {i['section']!r} nothing for its {half}, so it shows under Other")
        vals = ["other"] if v is None else v if isinstance(v, list) else [v]
        out = []
        for c in vals:
            if c == "drink" and i.get("course") == "food" and key not in named:
                print(f"  WARNING: {rid}: {key!r} is food in a section mapped as \"drink\", so it shows under Other. Name it in cravings items")
                out.append("other")
            elif c == "drink":
                found = by_name(i["name"])
                if not found:
                    print(f"  WARNING: {rid}: {key!r} isn't clearly hot or cold, so it shows under Other. Name it in cravings items")
                out += found or ["other"]
            else:
                out += [] if c == "none" else [c]
        i["cravings"] = list(dict.fromkeys(out))
