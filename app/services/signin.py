"""SIGN-IN STATUS CHECK (0.28.0): is each app signed in on each TV, and if not, the code it shows.

For the TVs and apps chosen: open the app, read the screen (screen_read), decide
    SIGNED_IN     a profile picker / the app's own home after sign-in
    NEEDS_CODE    a sign-in screen showing a code (and the web address to enter it at)
    SIGNED_OUT    a sign-in / welcome screen without a code
    UNKNOWN       nothing decisive was read (loading, a screen the rules do not know)
    NOT_OPENED / NOT_READABLE / OFF / BUSY / ERROR
then go back to Home. Several TVs are checked at the same time; each TV's apps one after another.

App knowledge is DATA (APP_RULES): words that mean signed in / signed out for that app, its activation address and
the form of its code. Any app in the app library without its own entry uses the general words, so every app can be
checked; entries make the answer surer and are added as apps are seen on real TVs.

Only the decision, the code and the address are kept (table signin_status). What the screen said is not logged.
"""
from __future__ import annotations

import asyncio
import logging
import re
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

log = logging.getLogger("atvfc.signin")

STATES = ("SIGNED_IN", "NEEDS_CODE", "SIGNED_OUT", "UNKNOWN", "NOT_OPENED", "NOT_READABLE", "OFF", "BUSY", "ERROR")

# words (lower case, matched inside a line) - general first, then per app
SIGNED_OUT_WORDS = ("sign in", "signin", "log in", "login", "sign-in", "activate", "activation", "enter this code",
                    "enter the code", "enter code", "on your phone", "on your computer", "scan the qr", "scan qr",
                    "create account", "create an account", "free trial", "start your", "join now", "subscribe now",
                    "get started", "register", "visit ")
SIGNED_IN_WORDS = ("who's watching", "who’s watching", "whos watching", "who is watching", "choose your profile",
                   "choose a profile", "select a profile", "select profile", "edit profiles", "manage profiles",
                   "continue watching", "my list", "watchlist", "my stuff", "recently watched", "because you watched",
                   "top picks for", "add profile")

APP_RULES: Dict[str, Dict[str, Any]] = {
    "netflix": {"url": "netflix.com/tv8", "domains": ("netflix.com",), "code": "digits",
                "in": ("who's watching", "my list", "continue watching for", "manage profiles"),
                "out": ("sign in", "sign in with code", "use phone", "netflix.com/tv8")},
    "disney": {"url": "disneyplus.com/begin", "domains": ("disneyplus.com",), "code": "digits",
               "in": ("who's watching", "edit profiles", "watchlist", "continue watching"),
               "out": ("log in", "disneyplus.com/begin", "sign up")},
    "prime": {"url": "primevideo.com/mytv", "domains": ("primevideo.com", "amazon.com", "amazon.co.uk"), "code": "alnum",
              "in": ("who's watching", "my stuff", "continue watching", "included with prime"),
              "out": ("sign in", "primevideo.com/mytv", "amazon.com/mytv", "register on the")},
    "youtube": {"url": "youtube.com/activate", "domains": ("youtube.com", "yt.be"), "code": "alnum",
                "in": ("subscriptions", "you", "library", "history"),
                "out": ("sign in", "youtube.com/activate", "sign in with your phone")},
    "max": {"url": None, "domains": ("max.com", "hbomax.com"), "code": "alnum",
            "in": ("who's watching", "my stuff", "continue watching"), "out": ("sign in", "max.com")},
    "paramount": {"url": "paramountplus.com/activate", "domains": ("paramountplus.com",), "code": "alnum",
                  "in": ("who's watching", "continue watching", "my list"), "out": ("sign in", "paramountplus.com/activate")},
    "peacock": {"url": "peacocktv.com/tv", "domains": ("peacocktv.com",), "code": "alnum",
                "in": ("who's watching", "my stuff", "continue watching"), "out": ("sign in", "peacocktv.com/tv")},
    "plex": {"url": "plex.tv/link", "domains": ("plex.tv",), "code": "alnum",
             "in": ("home", "libraries", "continue watching", "recently added"), "out": ("sign in", "plex.tv/link")},
    "spotify": {"url": "spotify.com/pair", "domains": ("spotify.com",), "code": "alnum",
                "in": ("your library", "recently played", "made for you"), "out": ("log in", "spotify.com/pair")},
    "twitch": {"url": "twitch.tv/activate", "domains": ("twitch.tv",), "code": "alnum",
               "in": ("following", "live channels"), "out": ("log in", "twitch.tv/activate")},
    "bbciplayer": {"url": None, "domains": ("bbc.co.uk", "bbc.com"), "code": "alnum",
                   "in": ("continue watching", "added", "my programmes"), "out": ("sign in", "bbc.co.uk")},
    "itvx": {"url": None, "domains": ("itv.com", "itvx.com"), "code": "alnum",
             "in": ("continue watching", "my list"), "out": ("sign in", "itv.com")},
}
LAUNCHERS = {"com.google.android.apps.tv.launcherx", "com.google.android.tvlauncher", "com.google.android.leanbacklauncher",
             "com.apple.TVHomeScreen", "com.apple.HeadBoard", "com.apple.PineBoard"}
WAIT_AFTER_OPEN_S = 7.0
RETRY_READ_S = 4.0
READS = 3

_URL_RE = re.compile(r"\b((?:https?://)?(?:www\.)?[a-z0-9][a-z0-9-]*(?:\.[a-z0-9-]+)+(?:/[a-z0-9_\-]+)*)", re.I)
_CODE_DIGITS = re.compile(r"(?<![\w.])(\d{3,5}(?:[ \-.·•]?\d{3,5}){1,2}|\d{6,10})(?![\w])")
_CODE_ALNUM = re.compile(r"(?<![\w.])([A-Z0-9]{3,5}(?:[ \-.·•][A-Z0-9]{3,5}){1,2}|[A-Z0-9]{4,10})(?![\w])")
_DIGIT_FIX = str.maketrans({"O": "0", "o": "0", "D": "0", "I": "1", "l": "1", "|": "1", "S": "5", "B": "8"})


def _tidy_code(c: str) -> str:
    """A code as the TV shows it: groups separated by a space (a dot the reader saw in the gap becomes a space)."""
    return re.sub(r"\s*[.·•]\s*", " ", c.strip()).strip()


def rule_for(app: Dict[str, Any]) -> Dict[str, Any]:
    r = APP_RULES.get(app.get("id") or "", {})
    return {"url": r.get("url"), "domains": r.get("domains", ()), "code": r.get("code", "alnum"),
            "in": tuple(r.get("in", ())), "out": tuple(r.get("out", ())), "known": bool(r)}


def _find_url(lines: List[str], rule: Dict[str, Any]) -> Optional[str]:
    found = []
    for ln in lines:
        for m in _URL_RE.finditer(ln):
            u = m.group(1).rstrip("/.").lower()
            if "." not in u.split("/")[0] or re.fullmatch(r"[\d.]+", u.split("/")[0]):
                continue
            found.append(u.replace("https://", "").replace("http://", "").replace("www.", ""))
    for u in found:
        if any(u.startswith(d) or ("." + d) in u for d in rule["domains"]):
            return u
    return found[0] if found else None


def _find_code(lines: List[str], rule: Dict[str, Any]) -> Optional[str]:
    """The code a sign-in screen shows: on the line after 'code' (or the same line), else a line that is only a code."""
    digits = rule["code"] == "digits"
    pat = _CODE_DIGITS if digits else _CODE_ALNUM
    if digits:                                  # the reader sometimes sees O for 0 / I for 1 in a number
        lines = [" ".join(w.translate(_DIGIT_FIX) if sum(ch.isdigit() for ch in w) >= len(w) * 0.6 else w for w in ln.split(" "))
                 for ln in lines]

    def ok(c: str) -> bool:
        bare = re.sub(r"[ \-.·•]", "", c)
        return len(bare) >= 4 and (any(ch.isdigit() for ch in bare) or (rule["code"] != "digits" and len(bare) >= 6))

    idx = [i for i, ln in enumerate(lines) if "code" in ln.lower()]
    for i in idx:
        after = lines[i].lower().split("code", 1)[1]
        for cand in [lines[i][len(lines[i]) - len(after):], *lines[i + 1:i + 4]]:
            for m in pat.finditer(cand):
                if ok(m.group(1)) and not _URL_RE.fullmatch(m.group(1).lower()):
                    return _tidy_code(m.group(1))
    for ln in lines:
        m = pat.fullmatch(ln.strip())
        if m and ok(m.group(1)):
            return _tidy_code(m.group(1))
    return None


def classify(lines: List[str], app: Dict[str, Any]) -> Dict[str, Any]:
    """What a screen means for this app's sign-in. Signed-out words win over signed-in ones."""
    rule = rule_for(app)
    low = [ln.lower() for ln in lines]
    text = "\n".join(low)
    out_hits = [w for w in (*rule["out"], *SIGNED_OUT_WORDS) if w in text]
    in_hits = [w for w in (*rule["in"], *SIGNED_IN_WORDS) if w in text]
    code = _find_code(lines, rule) if out_hits or "code" in text else None
    url = _find_url(lines, rule) if (out_hits or code) else None
    if code:
        return {"state": "NEEDS_CODE", "code": code, "url": url or rule["url"], "why": "a sign-in code is shown"}
    if out_hits:
        return {"state": "SIGNED_OUT", "code": None, "url": url or rule["url"], "why": f"sign-in screen ({out_hits[0]})"}
    if in_hits:
        return {"state": "SIGNED_IN", "code": None, "url": None, "why": f"signed-in screen ({in_hits[0]})"}
    return {"state": "UNKNOWN", "code": None, "url": None,
            "why": "nothing decisive on screen" if lines else "no text on screen (loading, or protected video)"}


# ------------------------------------------------------------------------------------------ storage -----
SCHEMA = """CREATE TABLE IF NOT EXISTS signin_status (
    device_id INTEGER NOT NULL, app_id TEXT NOT NULL, state TEXT NOT NULL, code TEXT, url TEXT, why TEXT,
    checked_at TEXT NOT NULL, PRIMARY KEY (device_id, app_id))"""


def _ensure(db) -> None:
    with db._conn() as c:
        c.execute(SCHEMA)


def save(db, device_id: int, app_id: str, res: Dict[str, Any]) -> None:
    _ensure(db)
    with db._conn() as c:
        c.execute("INSERT OR REPLACE INTO signin_status(device_id, app_id, state, code, url, why, checked_at) VALUES (?,?,?,?,?,?,?)",
                  (device_id, app_id, res["state"], res.get("code"), res.get("url"), res.get("why"),
                   time.strftime("%Y-%m-%dT%H:%M:%S")))


def status(db) -> List[Dict[str, Any]]:
    _ensure(db)
    with db._conn() as c:
        return [dict(r) for r in c.execute("SELECT * FROM signin_status ORDER BY device_id, app_id").fetchall()]


# ------------------------------------------------------------------------------------------ the check ----
def app_target(app: Dict[str, Any], provider: str) -> Optional[str]:
    return app.get("apple_id") if provider == "APPLE_TV" else app.get("android_id")


class CheckJob:
    def __init__(self, device_ids: List[int], app_ids: List[str], skip_busy: bool, concurrency: int, origin: str) -> None:
        self.id = uuid.uuid4().hex[:10]
        self.device_ids, self.app_ids = device_ids, app_ids
        self.skip_busy, self.concurrency, self.origin = skip_busy, max(1, min(int(concurrency), 10)), origin
        self.started = time.strftime("%Y-%m-%dT%H:%M:%S")
        self.total = len(device_ids) * len(app_ids)
        self.done = 0
        self.current: Dict[int, str] = {}
        self.results: List[Dict[str, Any]] = []
        self.finished: Optional[str] = None
        self.cancelled = False

    def view(self) -> Dict[str, Any]:
        return {"id": self.id, "origin": self.origin, "started": self.started, "finished": self.finished,
                "total": self.total, "done": self.done, "current": {str(k): v for k, v in self.current.items()},
                "results": self.results, "cancelled": self.cancelled}


JOBS: Dict[str, CheckJob] = {}
_jobs_lock = threading.Lock()


def _busy(row: Dict[str, Any]) -> bool:
    app = (row.get("app_id") or row.get("current_app") or "").strip()
    return bool(app) and app not in LAUNCHERS and (row.get("power_state") or "").upper() not in ("OFF", "STANDBY")


async def _check_device(job: CheckJob, db, manager, row: Dict[str, Any], apps: List[Dict[str, Any]],
                        read: Callable[[Dict[str, Any]], Dict[str, Any]]) -> None:
    from app.services import screen_read
    from app.services.fleet import device_for_row
    did = int(row["id"])
    device = device_for_row(manager, row)

    def put(app: Dict[str, Any], res: Dict[str, Any]) -> None:
        save(db, did, app["id"], res)
        job.results.append({"device_id": did, "device": row.get("room_name"), "app_id": app["id"], "app": app["name"], **res})
        job.done += 1

    if (row.get("power_state") or "").upper() in ("OFF", "STANDBY") or (row.get("status") or "").lower() == "offline":
        for a in apps:
            put(a, {"state": "OFF", "code": None, "url": None, "why": "the TV is off or offline"})
        return
    if job.skip_busy and _busy(row):
        for a in apps:
            put(a, {"state": "BUSY", "code": None, "url": None, "why": "someone is using this TV"})
        return
    unreadable: Optional[str] = None
    try:
        for app in apps:
            if job.cancelled:
                return
            if unreadable:                               # this TV's screen cannot be read: no point opening more apps
                put(app, {"state": "NOT_READABLE", "code": None, "url": None, "why": unreadable})
                continue
            job.current[did] = app["name"]
            target = app_target(app, row.get("provider") or "APPLE_TV")
            if not target:
                put(app, {"state": "NOT_OPENED", "code": None, "url": None, "why": "no launch id for this platform"})
                continue
            r = await manager.command(device, "launch_app", {"bundle_id": target})
            if not getattr(r, "ok", False):
                put(app, {"state": "NOT_OPENED", "code": None, "url": None,
                          "why": (getattr(r, "message", "") or "could not open the app (installed?)")[:120]})
                continue
            await asyncio.sleep(WAIT_AFTER_OPEN_S)
            res: Dict[str, Any] = {"state": "UNKNOWN", "code": None, "url": None, "why": "not read"}
            for attempt in range(READS):
                try:
                    seen = await asyncio.to_thread(read, dict(row))
                except screen_read.ReadError as exc:
                    res = {"state": "NOT_READABLE", "code": None, "url": None, "why": str(exc)[:140]}
                    unreadable = res["why"]
                    break
                res = classify(seen["lines"], app)
                del seen
                if res["state"] != "UNKNOWN" or attempt == READS - 1:
                    break
                await asyncio.sleep(RETRY_READ_S)          # still loading: look again
            put(app, res)
    except Exception as exc:  # noqa: BLE001
        log.warning("sign-in check on device %s failed: %s", did, type(exc).__name__)
        for a in apps[len([x for x in job.results if x["device_id"] == did]):]:
            put(a, {"state": "ERROR", "code": None, "url": None, "why": type(exc).__name__})
    finally:
        job.current.pop(did, None)
        try:
            await manager.command(device, "home")
        except Exception:  # noqa: BLE001
            pass


async def run_check(db, manager, device_ids: List[int], app_ids: List[str], skip_busy: bool = True,
                    concurrency: int = 4, origin: str = "manual",
                    read: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None) -> CheckJob:
    from app.services import app_library, screen_read
    read = read or screen_read.read_screen
    lib = {a["id"]: a for a in app_library.LIBRARY}
    apps = [lib[a] for a in app_ids if a in lib]
    rows = [r for r in (db.get_device(d) for d in device_ids) if r]
    job = CheckJob([int(r["id"]) for r in rows], [a["id"] for a in apps], skip_busy, concurrency, origin)
    with _jobs_lock:
        JOBS[job.id] = job
        for old in sorted(JOBS.values(), key=lambda j: j.started)[:-20]:
            JOBS.pop(old.id, None)
    sem = asyncio.Semaphore(job.concurrency)

    async def one(row):
        async with sem:
            await _check_device(job, db, manager, row, apps, read)

    async def all_():
        try:
            await asyncio.gather(*(one(r) for r in rows))
        finally:
            job.finished = time.strftime("%Y-%m-%dT%H:%M:%S")
    job.task = asyncio.ensure_future(all_())
    return job


# ------------------------------------------------------------------------------------------ the schedule --
SCHEDULE_KEY = "signin_schedule"


def get_schedule(db) -> Dict[str, Any]:
    import json
    try:
        s = json.loads(db.get_settings().get(SCHEDULE_KEY) or "{}")
    except ValueError:
        s = {}
    return {"enabled": bool(s.get("enabled")), "time": s.get("time") or "03:00", "device_ids": list(s.get("device_ids") or []),
            "app_ids": list(s.get("app_ids") or []), "skip_busy": s.get("skip_busy", True) is not False,
            "concurrency": int(s.get("concurrency") or 4), "last_run": s.get("last_run")}


def set_schedule(db, s: Dict[str, Any]) -> Dict[str, Any]:
    import json
    cur = get_schedule(db)
    t = str(s.get("time", cur["time"]))
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", t):
        raise ValueError("THE TIME MUST BE HH:MM (24-HOUR)")
    cur.update({k: s[k] for k in ("enabled", "device_ids", "app_ids", "skip_busy", "concurrency") if k in s}, time=t)
    db.set_setting(SCHEDULE_KEY, json.dumps(cur))
    return get_schedule(db)


async def schedule_tick(db, manager) -> Optional[CheckJob]:
    """Called every few seconds by the app's background loop: starts the daily check once, at its time."""
    import json
    s = get_schedule(db)
    if not s["enabled"] or not s["device_ids"] or not s["app_ids"]:
        return None
    now = time.localtime()
    today = time.strftime("%Y-%m-%d", now)
    if time.strftime("%H:%M", now) < s["time"] or s.get("last_run") == today:
        return None
    raw = json.loads(db.get_settings().get(SCHEDULE_KEY) or "{}")
    raw["last_run"] = today
    db.set_setting(SCHEDULE_KEY, json.dumps(raw))
    return await run_check(db, manager, s["device_ids"], s["app_ids"], s["skip_busy"], s["concurrency"], origin="schedule")
