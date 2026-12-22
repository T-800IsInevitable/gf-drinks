"""
Work out what changed between the menu that is live now and the one just built.

The publish workflow downloads the live data (tools/fetch_previous.py) before
building. When a restaurant's guide has changed, build.py stores the result of
compare() in that restaurant's data as "changes"; when the guide is the same,
the live "changes" are carried forward, so they stay visible until the next
guide arrives. A corrected reading of the same guide that moves an item to the
Avoid list is added to them.

Items are matched by section and name, then by name alone (sections are
sometimes renamed between editions).
"""
from collections import Counter
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


KINDS = ("nowAvoid", "nowOk", "changed", "added", "removed")


def _norm(s):
    return " ".join((s or "").lower().split())


def _how(i):
    """The parts of an item that affect how it's ordered."""
    return {k: i.get(k) for k in ("order", "ok", "not", "note") if i.get(k)}


def _brief(i, **extra):
    return {"name": i["name"], "section": i["section"], **extra}


def _index(items):
    by_key, by_name = {}, {}
    for i in items:
        by_key[(i["section"], _norm(i["name"]))] = i
        by_name.setdefault(_norm(i["name"]), []).append(i)
    return by_key, by_name


def _find(i, index, own=None):
    """By section and name, then by name alone when only one item has it (sections are sometimes renamed). With own (how
    often i's own menu uses each name) only when i was the only one there too: of two dishes called Chicken, the one left
    may be the other one."""
    by_key, by_name = index
    hit = by_key.get((i["section"], _norm(i["name"])))
    if hit:
        return hit
    same = by_name.get(_norm(i["name"]), [])
    return same[0] if len(same) == 1 and (own is None or own[_norm(i["name"])] == 1) else None


def _names(d):
    return Counter(_norm(i["name"]) for i in d.get("items", []) + d.get("avoid", []))


def moved(prev, new):
    """What prev had on the list that new has on the Avoid list."""
    old_ok = _index(prev.get("items", []))
    return [_brief(a, gluten=a.get("gluten", [])) for a in new.get("avoid", []) if _find(a, old_ok)]


def _reread(prev, new, today):
    """The same guide, read again: the changes it came with, plus anything the new reading moved to the Avoid list."""
    now_avoid, live = moved(prev, new), prev.get("changes")
    if not now_avoid:
        return live
    key = lambda x: (x["section"], x["name"])
    gone = {key(x) for x in now_avoid}
    out = {**(live or {"since": guide_label(prev), "sinceSource": prev.get("source"), "reread": True, "newAvoid": 0,
                       "date": (today or uk_today()).isoformat()})}
    for k in KINDS:
        out[k] = [x for x in out.get(k) or [] if key(x) not in gone]
    out["nowAvoid"] += now_avoid
    return out


def uk_today():
    """Today in the UK, not the runner's UTC (a change noticed at 00:30 in a UK summer is that day's)."""
    try:
        return datetime.now(ZoneInfo("Europe/London")).date()
    except ZoneInfoNotFoundError:  # shortcut: a Python with no time zone data (Windows without tzdata) uses its own date
        return date.today()


def guide_label(d):
    g = d.get("guide") or {}
    return g.get("title") or (f"guide of {g['version']}" if g.get("version") else d.get("source"))


def compare(prev, new, today=None):
    """Changes from prev (the live data) to new (just built). None if there's nothing to compare with."""
    if not prev:
        return None
    if prev.get("source") == new.get("source"):
        return _reread(prev, new, today)
    old_ok, old_avoid = _index(prev.get("items", [])), _index(prev.get("avoid", []))
    new_ok, new_avoid = _index(new.get("items", [])), _index(new.get("avoid", []))
    old_names, new_names = _names(prev), _names(new)
    out = {"since": guide_label(prev), "sinceSource": prev.get("source"), "date": (today or uk_today()).isoformat(),
           "nowAvoid": [], "nowOk": [], "changed": [], "added": [], "removed": [], "newAvoid": 0}
    for i in new.get("items", []):
        was = _find(i, old_ok, new_names)
        if was:
            if _how(was) != _how(i):
                out["changed"].append(_brief(i, was=_how(was), now=_how(i)))
        elif _find(i, old_avoid, new_names):
            out["nowOk"].append(_brief(i))
        else:
            out["added"].append(_brief(i))
    out["nowAvoid"] = moved(prev, new)
    out["newAvoid"] = sum(not _find(a, old_ok) and not _find(a, old_avoid) for a in new.get("avoid", []))
    for i in prev.get("items", []):
        if not _find(i, new_ok, old_names) and not _find(i, new_avoid, old_names):
            out["removed"].append(_brief(i))
    return out


def summary(c):
    if not c:
        return "no earlier version to compare with"
    parts = [f"{len(c[k])} {label}" for k, label in (("nowAvoid", "now to avoid"), ("nowOk", "no longer to avoid"),
                                                       ("changed", "ordered differently"), ("added", "new"),
                                                       ("removed", "gone")) if c[k]]
    return f"since {c['since']}: " + (", ".join(parts) if parts else "no changes to the items")
