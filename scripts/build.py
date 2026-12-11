"""Builds site/index.html, GOAT's public status page, from the Goat Tracker board.

The page is public. It shows each feature's tasks by title, with their board
Status, Size, Priority, Release, Iteration, Area and assignee, and the totals built from
them. Descriptions and "Waiting on" reasons never leave the board.
Once a week it also saves site/weeks/<Sunday>.json, a frozen copy of that data, so the
page can show past weeks and what changed between them.
Standard library only, so the workflow needs no install step.

Environment:
  GOAT_BOARD_TOKEN  token that can read the GOAT-IQ project and goat-tracker issues
"""

import datetime as dt
import json
import os
import pathlib
import urllib.request
import zoneinfo
from collections import Counter, defaultdict

ORG = "GOAT-IQ"
PROJECT_NUMBER = 1
RECENT_DAYS = 14
ROOT = pathlib.Path(__file__).resolve().parent.parent
AREAS = ["Frontend", "Backend", "DevOps", "Docs"]
# Releases in the order they ship. A release the board names that is not listed goes after these.
RELEASES = ["Beta", "Beta Update", "General Availability", "Marketplace", "Later"]
# A week runs Monday to Sunday and closes at the end of Sunday in this time zone.
WEEK_ZONE = zoneinfo.ZoneInfo("America/New_York")
WEEKS = ROOT / "site" / "weeks"

QUERY = """
query($org: String!, $num: Int!, $cursor: String) {
  organization(login: $org) {
    projectV2(number: $num) {
        field(name: "Iteration") { ... on ProjectV2IterationField { configuration {
          iterations { title startDate duration } completedIterations { title startDate duration } } } }
      items(first: 100, after: $cursor) {
        pageInfo { hasNextPage endCursor }
        nodes {
          content { ... on Issue { number title state createdAt closedAt issueType { name } parent { number title } assignees(first: 5) { nodes { login name } } } }
          status: fieldValueByName(name: "Status") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
          area: fieldValueByName(name: "Area") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
          release: fieldValueByName(name: "Release") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
          priority: fieldValueByName(name: "Priority") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
          size: fieldValueByName(name: "Size") { ... on ProjectV2ItemFieldSingleSelectValue { name } }
          iteration: fieldValueByName(name: "Iteration") { ... on ProjectV2ItemFieldIterationValue { title startDate duration } }
        }
      }
    }
  }
}
"""


def first_name(person):
    """The first name on the person's GitHub profile; without one, the first part of the login."""
    word = (person["name"] or person["login"].replace("-", " ")).split()[0]
    return word[:1].upper() + word[1:]


def fetch(token):
    """The board's cards, and its iterations as the board's settings list them."""
    cards, cursor, iterations = [], None, []
    while True:
        body = json.dumps({"query": QUERY, "variables": {"org": ORG, "num": PROJECT_NUMBER, "cursor": cursor}}).encode()
        req = urllib.request.Request("https://api.github.com/graphql", data=body,
                                     headers={"Authorization": f"bearer {token}", "Content-Type": "application/json"})
        with urllib.request.urlopen(req) as resp:
            data = json.load(resp)
        if data.get("errors"):
            raise SystemExit(f"GitHub refused the board query: {data['errors']}")
        project = data["data"]["organization"]["projectV2"]
        config = (project["field"] or {}).get("configuration") or {}
        iterations = config.get("iterations", []) + config.get("completedIterations", [])
        page = project["items"]
        for node in page["nodes"]:
            c = node["content"]
            if not c:
                continue
            cards.append({
                "number": c["number"], "title": c["title"], "open": c["state"] == "OPEN",
                "closed": dt.datetime.fromisoformat(c["closedAt"].replace("Z", "+00:00")) if c["closedAt"] else None,
                "created": c["createdAt"][:10],
                "type": (c["issueType"] or {}).get("name"),
                "parent": (c["parent"] or {}).get("number"),
                # First name as the person's GitHub profile gives it, else the login.
                "who": [first_name(a) for a in c["assignees"]["nodes"]],
                "status": (node["status"] or {}).get("name"),
                "area": (node["area"] or {}).get("name"),
                "release": (node["release"] or {}).get("name"),
                "priority": (node["priority"] or {}).get("name"),
                "size": (node["size"] or {}).get("name"),
                "iteration": node["iteration"],
            })
        if not page["pageInfo"]["hasNextPage"]:
            return cards, iterations
        cursor = page["pageInfo"]["endCursor"]


STATES = ("done", "review", "progress", "blocked", "ready", "backlog")


def state(card):
    """The page's six states, one per board Status. A closed card is done whatever its Status says."""
    if not card["open"] or card["status"] == "Done":
        return "done"
    return {"In Review": "review", "In Progress": "progress", "Blocked": "blocked", "Ready": "ready"}.get(card["status"], "backlog")


def counts(cards):
    c = Counter(state(x) for x in cards)
    return {k: c.get(k, 0) for k in STATES}


def feature_status(c, total):
    """A feature's own Status card is not kept up on the board, so its state comes from its tasks."""
    if c["done"] == total:
        return "done"
    if c["progress"] or c["review"]:
        return "progress"
    if c["blocked"] and not c["ready"] and not c["done"]:
        return "blocked"
    return "started" if c["done"] else "todo"


def feature_row(feature, tasks):
    c = counts(tasks)
    open_tasks = [t for t in tasks if state(t) != "done"]
    return {
        "name": feature["title"], "total": len(tasks), "counts": c, "status": feature_status(c, len(tasks)),
        # One row per task: the page filters and recounts these by release, and lists them by title.
        # [state, release, size, priority, area, number, title, assignees, day closed, day created, iteration]
        "tasks": [[state(t), t["release"] or "", t["size"] or "", t["priority"] or "", t["area"] or "", t["number"], t["title"],
                   t["who"], t["closed"].date().isoformat() if t["closed"] else "", t["created"],
                   (t["iteration"] or {}).get("title", "")]
                  for t in sorted(tasks, key=lambda t: t["number"])],
        "openByArea": [{"name": a, "open": n} for a, n in Counter(t["area"] for t in open_tasks if t["area"]).most_common()],
    }


def release_row(name, tasks):
    """A release's tasks by state, and the size and priority mix of the ones still open."""
    open_tasks = [t for t in tasks if state(t) != "done"]
    mix = lambda key: dict(Counter(t[key] or "none" for t in open_tasks))
    return {"name": name, "total": len(tasks), "open": len(open_tasks), "counts": counts(tasks),
            "sizes": mix("size"), "priorities": mix("priority")}


def iteration_rows(iterations, work, today):
    """The board's iterations in date order, each with its first and last day.

    Each one is a release with a date. An iteration that has ended and holds no task is left out,
    so the ones the board keeps from before releases were planned this way do not show."""
    used = {c["iteration"]["title"] for c in work if c["iteration"]}
    rows = []
    for it in sorted(iterations, key=lambda it: it["startDate"]):
        start = dt.date.fromisoformat(it["startDate"])
        end = start + dt.timedelta(days=it["duration"] - 1)
        if end >= today or it["title"] in used:
            rows.append({"name": it["title"], "start": start.isoformat(), "end": end.isoformat()})
    return rows


def summarize(cards, iterations, now):
    features = {c["number"]: c for c in cards if c["type"] == "Feature"}
    work = [c for c in cards if c["type"] != "Feature"]
    open_work = [c for c in work if state(c) != "done"]

    by_feature = defaultdict(list)
    for c in work:
        if c["parent"] in features:
            by_feature[c["parent"]].append(c)
    # Board order (the feature's issue number), so a feature keeps its place between refreshes.
    feature_rows = [feature_row(f, by_feature[n]) for n, f in sorted(features.items()) if by_feature[n]]
    # Every task is on the page: the ones under no feature get a group of their own.
    loose = [c for c in work if c["parent"] not in features]
    if loose:
        feature_rows.append(feature_row({"title": "Other work"}, loose))
    areas = AREAS + sorted({c["area"] for c in work if c["area"]} - set(AREAS))
    releases = RELEASES + sorted({c["release"] for c in work if c["release"]} - set(RELEASES)) + ["Not set"]

    week = {"planned": 0}
    today = now.date()
    for c in work:
        it = c["iteration"]
        if it:
            start = dt.date.fromisoformat(it["startDate"])
            if start <= today < start + dt.timedelta(days=it["duration"]):
                planned = [x for x in work if x["iteration"] and x["iteration"]["title"] == it["title"]]
                week = {"title": it["title"], "planned": len(planned), "done": counts(planned)["done"], "counts": counts(planned)}
                break

    recent = [c for c in work if c["closed"] and (now - c["closed"]).days < RECENT_DAYS]
    recent_by = Counter(features[c["parent"]]["title"] if c["parent"] in features else "Other work" for c in recent)

    totals = counts(work)
    totals.update(tasks=len(work), bugs=sum(1 for c in open_work if c["type"] == "Bug"))
    return {
        "updated": now.isoformat(),
        # The board lists the work still ahead; what was built before it existed is not on it.
        # The page says so with this date, so "0 done" is not read as "nothing is built".
        "since": min(c["created"] for c in cards),
        "totals": totals,
        "featureStatus": dict(Counter(f["status"] for f in feature_rows)),
        "features": feature_rows,
        "week": week,
        "areas": [{"name": a, "open": sum(1 for c in open_work if c["area"] == a),
                   "counts": counts([c for c in open_work if c["area"] == a])}
                  for a in areas if any(c["area"] == a for c in open_work)],
        "releases": [release_row(r, [c for c in work if (c["release"] or "Not set") == r]) for r in releases
                     if any((c["release"] or "Not set") == r for c in work)],
        "iterations": iteration_rows(iterations, work, today),
        "recent": {"total": len(recent), "byFeature": [{"name": k, "count": v} for k, v in recent_by.most_common()]},
    }


def week_end(date):
    """The Sunday that closes the Monday-to-Sunday week a date falls in."""
    return date + dt.timedelta(days=6 - date.weekday())


def last_closed_sunday(now):
    """The most recent Sunday that has already ended. On a Sunday that is the one before."""
    today = now.astimezone(WEEK_ZONE).date()
    return today - dt.timedelta(days=today.weekday() + 1)


def save_week(status, now):
    """Saves the week's snapshot on the first build after its Sunday ends. A saved week is never rewritten.

    Weeks saved before December 2026 closed on Friday and are named by that Friday. Each
    still stands for its whole Monday-to-Sunday week, so that week is not saved again.
    """
    sunday = last_closed_sunday(now)
    saved = {week_end(dt.date.fromisoformat(f.stem)) for f in WEEKS.glob("*.json")}
    if sunday in saved or sunday.isoformat() < status["since"]:
        return
    WEEKS.mkdir(parents=True, exist_ok=True)
    (WEEKS / f"{sunday}.json").write_text(json.dumps({**status, "closed": sunday.isoformat()}, indent=1, ensure_ascii=False))


def main():
    token = os.environ.get("GOAT_BOARD_TOKEN")
    if not token:
        raise SystemExit("GOAT_BOARD_TOKEN is not set")
    now = dt.datetime.now(dt.timezone.utc)
    status = summarize(*fetch(token), now)
    save_week(status, now)
    # Newest first. The page lists these in its week menu and loads one when it is picked.
    status["weeks"] = sorted((f.stem for f in WEEKS.glob("*.json")), reverse=True)
    template = (ROOT / "scripts" / "template.html").read_text()
    out = ROOT / "site" / "index.html"
    out.parent.mkdir(exist_ok=True)
    out.write_text(template.replace("/*__STATUS__*/", json.dumps(status, ensure_ascii=False).replace("</", "<\\/")))
    (ROOT / "site" / "status.json").write_text(json.dumps(status, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
