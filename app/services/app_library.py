"""STREAMING APP LIBRARY (0.24.0): streaming and media applications with their Apple TV bundle ID and their
Google TV launch id, for ticking onto the remotes.

Honesty about where every identifier comes from (`apple_src` / `android_src`):
  * "apple-docs"  Apple's own list "Bundle IDs for Apple TV Apple apps" (Platform Deployment guide).
  * "published"   a public reference that shows the identifier working (Home Assistant guides / forum output of
                  real Apple TVs and Google TVs, launcher reference tables). Listed per entry in `note` where useful.
  * "built-in"    Netflix: confirmed earlier on this fleet's hardware.
  * None          NOT CONFIRMED: the identifier these apps usually have, still to be checked. The Applications page
                  checks it on YOUR devices: "Read from Apple TV" takes the exact bundle ID the Apple TV reports for
                  an app of that name, and "Test on Google TV" opens it and reads back the package the TV reports.

Google TV ids may be a package name (launched as market://launch?id=...) or a launch link the app handles
(https://... or app://); androidtvremote2 sends either.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

CATEGORIES = ("Video", "UK", "International", "Sport", "Free TV", "Music", "Your own media", "Apple", "Other")

DOCS = "apple-docs"
PUB = "published"


def _e(id: str, name: str, cat: str, apple: Optional[str], android: Optional[str],
       apple_src: Optional[str] = None, android_src: Optional[str] = None, note: str = "",
       aliases: tuple = ()) -> Dict[str, Any]:
    return {"id": id, "name": name, "category": cat, "apple_id": apple, "android_id": android,
            "apple_src": apple_src, "android_src": android_src, "note": note, "aliases": list(aliases)}


LIBRARY: List[Dict[str, Any]] = [
    # ---- the big streaming services
    _e("netflix", "Netflix", "Video", "com.netflix.Netflix", "com.netflix.ninja", "built-in", PUB),
    _e("youtube", "YouTube", "Video", "com.google.ios.youtube", "com.google.android.youtube.tv", None, PUB),
    _e("prime", "Prime Video", "Video", "com.amazon.aiv.AIVApp", "com.amazon.amazonvideo.livingroom", None, PUB,
       aliases=("Amazon Prime Video",)),
    _e("disney", "Disney+", "Video", "com.disney.disneyplus", "com.disney.disneyplus", None, PUB, aliases=("Disney Plus",)),
    _e("appletv", "Apple TV", "Video", "com.apple.TVWatchList", "com.apple.atve.androidtv.appletv", DOCS, PUB,
       note="Apple's TV app (Apple TV+). On Apple TV it is called TV.", aliases=("TV", "Apple TV+")),
    _e("hbomax", "HBO Max", "Video", "com.wbd.stream", "https://play.hbomax.com", None, PUB,
       note="Was called Max; the Google TV entry is the app's launch link.", aliases=("Max",)),
    _e("hulu", "Hulu", "Video", "com.hulu.plus", "com.hulu.livingroomplus", None, PUB),
    _e("paramount", "Paramount+", "Video", "com.cbsvideo.app", "com.cbs.ott", None, PUB, aliases=("Paramount Plus",)),
    _e("peacock", "Peacock", "Video", "com.peacocktv.peacock", "com.peacocktv.peacockandroid", aliases=("Peacock TV",)),
    _e("discoveryplus", "discovery+", "Video", "com.discovery.mobile.discoveryplus", "discoveryplus://", None, PUB),
    _e("crunchyroll", "Crunchyroll", "Video", "com.crunchyroll.iphone", "crunchyroll://", None, PUB),
    _e("mubi", "MUBI", "Video", "com.mubi.mubi", "com.mubi"),
    _e("starz", "STARZ", "Video", "com.starz.starzplay", "com.bydeluxe.d3.android.program.starz"),
    _e("youtubetv", "YouTube TV", "Video", "com.google.ios.youtubeunplugged", "https://tv.youtube.com", None, PUB),
    _e("sling", "Sling TV", "Video", "com.dishdigital.sling", "com.sling"),
    _e("twitch", "Twitch", "Video", "tv.twitch", "tv.twitch.android.app", None, PUB),
    _e("vimeo", "Vimeo", "Video", "com.vimeo", "com.vimeo.android.videoapp"),
    # ---- UK
    _e("iplayer", "BBC iPlayer", "UK", "uk.co.bbc.iplayer", "uk.co.bbc.iplayer"),
    _e("itvx", "ITVX", "UK", "com.itv.hub", "itvhomescreenchannels://com.itv.tenft.itvhub/startapp", None, PUB,
       aliases=("ITV Hub", "ITVX: Stream TV")),
    _e("channel4", "Channel 4", "UK", "com.channel4.ondemand", "com.channel4.ondemand", aliases=("All 4", "4oD")),
    _e("my5", "My5", "UK", "com.channel5.my5", "my5://", None, PUB, aliases=("5", "Channel 5")),
    _e("nowuk", "NOW", "UK", "com.nowtv.nowtv", "com.nowtv.tvapp", aliases=("NOW TV",)),
    _e("britbox", "BritBox", "UK", "com.britbox.us", "com.britbox.us"),
    # ---- International
    _e("canal", "CANAL+", "International", "com.canalplus.canalplus", "com.canal.android.canal", aliases=("myCANAL",)),
    _e("skyshowtime", "SkyShowtime", "International", "com.skyshowtime.skyshowtime", "com.skyshowtime.skyshowtime.google"),
    _e("viaplay", "Viaplay", "International", "com.viaplay.ios", "com.viaplay.android"),
    _e("arte", "ARTE", "International", "tv.arte.plus7", "arte://display", None, PUB),
    _e("ard", "ARD Mediathek", "International", "de.swr.ard.mediathek", "https://www.ardmediathek.de", None, PUB),
    _e("abciview", "ABC iview", "International", "au.net.abc.iview", "https://iview.abc.net.au", None, PUB),
    _e("7plus", "7plus", "International", "au.com.seven.sevenplus", "seven://", None, PUB),
    _e("10play", "10 Play", "International", "au.com.ten.tenplay", "tenplay://", None, PUB),
    # ---- Sport
    _e("espn", "ESPN", "Sport", "com.espn.ScoreCenter", "com.espn.score_center"),
    _e("dazn", "DAZN", "Sport", "com.dazn.theApp", "com.dazn"),
    _e("f1tv", "F1 TV", "Sport", "com.formula1.f1tv", "com.formulaone.production"),
    _e("mlb", "MLB", "Sport", "com.mlb.AtBatUniversal", "mlbatbat://", None, PUB),
    _e("nba", "NBA", "Sport", "com.nbadigital.gametimelite", "gametime://", None, PUB),
    _e("foxsports", "FOX Sports", "Sport", "com.foxsports.videogo", "foxsports://live", None, PUB),
    _e("redbull", "Red Bull TV", "Sport", "com.nousguide.rbms", "com.nousguide.android.rbtv", PUB, None,
       note="Apple TV id seen in app_list output from a real Apple TV."),
    _e("fubo", "Fubo", "Sport", "com.fubotv.fubotv", "com.fubo.firetv"),
    # ---- Free TV
    _e("pluto", "Pluto TV", "Free TV", "tv.pluto.ios", "https://pluto.tv/en/live-tv", None, PUB),
    _e("tubi", "Tubi", "Free TV", "com.adrise.tubitv", "https://tubitv.com/", None, PUB),
    # ---- Music
    _e("applemusic", "Music", "Music", "com.apple.TVMusic", "com.apple.android.music", DOCS, None, aliases=("Apple Music",)),
    _e("spotify", "Spotify", "Music", "com.spotify.client", "spotify://", None, PUB),
    _e("youtubemusic", "YouTube Music", "Music", None, "com.google.android.youtube.tvmusic",
       note="No Apple TV app."),
    _e("amazonmusic", "Amazon Music", "Music", "com.amazon.mp3.AmazonCloudPlayer", "com.amazon.music.tv"),
    _e("tidal", "TIDAL", "Music", "com.aspiro.TIDAL", "com.aspiro.tidal"),
    _e("deezer", "Deezer", "Music", "com.deezer.Deezer", "deezer://www.deezer.com", None, PUB),
    _e("podcasts", "Podcasts", "Music", "com.apple.podcasts", None, DOCS),
    # ---- Your own media
    _e("plex", "Plex", "Your own media", "com.plexapp.plex", "com.plexapp.android", None, PUB),
    _e("infuse", "Infuse", "Your own media", "com.firecore.infuse", None, note="No Google TV app."),
    _e("jellyfin", "Jellyfin", "Your own media", "org.jellyfin.swiftfin", "org.jellyfin.androidtv", aliases=("Swiftfin",)),
    _e("emby", "Emby", "Your own media", "emby.media.emby-tvos", "embyatv://tv.emby.embyatv/startapp", None, PUB),
    _e("kodi", "Kodi", "Your own media", None, "org.xbmc.kodi", note="Not in the Apple TV App Store."),
    _e("vlc", "VLC", "Your own media", "org.videolan.vlc-ios", "org.videolan.vlc", aliases=("VLC media player",)),
    _e("homesharing", "Computers (Home Sharing)", "Your own media", "com.apple.TVHomeSharing", None, DOCS, aliases=("Computers",)),
    _e("photos", "Photos", "Your own media", "com.apple.TVPhotos", None, DOCS),
    # ---- Apple's own
    _e("appstore", "App Store", "Apple", "com.apple.TVAppStore", None, DOCS),
    _e("arcade", "Apple Arcade", "Apple", "com.apple.Arcade", None, DOCS, aliases=("Arcade",)),
    _e("fitness", "Fitness", "Apple", "com.apple.Fitness", None, DOCS, aliases=("Apple Fitness+",)),
    _e("facetime", "FaceTime", "Apple", "com.apple.facetime", None, DOCS),
    _e("settings_atv", "Settings", "Apple", "com.apple.TVSettings", "com.android.tv.settings", DOCS, None),
    _e("search", "Search", "Apple", "com.apple.TVSearch", None, DOCS),
    # ---- Other
    _e("geforcenow", "GeForce NOW", "Other", "com.nvidia.geforcenow", "com.nvidia.tegrazone3"),
    _e("steamlink", "Steam Link", "Other", "com.valvesoftware.SteamLink", "com.valvesoftware.steamlink"),
    _e("ted", "TED", "Other", "com.ted.TED", "com.ted.android.tv"),
]

BY_ID = {e["id"]: e for e in LIBRARY}


def norm(name: Any) -> str:
    """Name for matching: lower case, no punctuation, no 'tv'/'app' noise words, '+' kept as 'plus'."""
    s = str(name or "").lower().replace("+", " plus ").replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return " ".join(w for w in s.split() if w not in ("app", "the", "stream", "streaming"))


def match(entry: Dict[str, Any], name: Optional[str], bundle_id: Optional[str]) -> bool:
    """Does an app an Apple TV reports (name, bundle id) belong to this library entry?"""
    if bundle_id and entry.get("apple_id") and bundle_id == entry["apple_id"]:
        return True
    n = norm(name)
    return bool(n) and n in {norm(entry["name"]), *(norm(a) for a in entry.get("aliases") or [])}


def merged(confirmed: Dict[str, Dict[str, Any]], favourites: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The library with what was confirmed on THIS fleet's devices applied, and which entries are on the remote."""
    fav_by_bundle = {f.get("bundle_id"): f for f in favourites}
    fav_by_name = {norm(f.get("name")): f for f in favourites}
    out = []
    for e in LIBRARY:
        c = confirmed.get(e["id"]) or {}
        r = dict(e)
        if c.get("apple_id"):
            r["apple_id"], r["apple_src"] = c["apple_id"], "your-apple-tv"
            r["apple_seen"] = {"device": c.get("apple_device"), "at": c.get("apple_at")}
        if c.get("android_id"):
            r["android_id"], r["android_src"] = c["android_id"], "your-google-tv"
            r["android_seen"] = {"device": c.get("android_device"), "at": c.get("android_at")}
        if c.get("android_package"):
            r["android_package"] = c["android_package"]
        r["apple_confirmed"] = r.get("apple_src") is not None
        r["android_confirmed"] = r.get("android_src") is not None
        f = fav_by_bundle.get(r["apple_id"] or r["android_id"]) or fav_by_name.get(norm(r["name"]))
        r["on_remote"] = f is not None
        r["favourite_key"] = f.get("bundle_id") if f else None
        out.append(r)
    return out


def favourite_for(entry: Dict[str, Any]) -> Dict[str, Optional[str]]:
    """The favourite (remote button) for a library entry. Favourites are keyed by the Apple TV bundle ID; an app
    with no Apple TV version uses its Google TV id as the key (an Apple TV then reports 'not installed')."""
    key = entry.get("apple_id") or entry.get("android_id")
    return {"bundle_id": key, "name": entry["name"], "android_id": entry.get("android_id")}
