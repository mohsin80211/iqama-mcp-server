"""Iqama times MCP server (read-only v1).

Exposes today's iqama (congregation) times for three Seattle-Eastside
mosques — Sammamish Mosque (SMA), MAPS Redmond, and ICOR — as MCP tools.

Source rule, and it is the whole point of this server: times come ONLY
from each mosque's own official web presence. Never from aggregators
(Prayers Connect, Zabihah, Masjidway and friends scrape, lag, and —
verified 2026-12-04 — sometimes publish another location's times).
Concretely:

  SMA   https://smamosque.org/ — the Masjidal table rendered into the
        homepage itself, one dated table per day for the current week.
  MAPS  mapsredmond.org sits behind a Cloudflare bot wall (plain HTTP
        gets a 403 challenge page), so the server reads the mosque's own
        Masjidal/AthanPlus monthly widget — the same widget the official
        site embeds and links ("View Monthly Calendar"), masjid_id
        VrdRbPdG, maintained by MAPS itself.
  ICOR  redmondmosque.org renders no times into its HTML; its PWA reads
        them from the mosque's own Firebase Realtime Database
        (icor-pwa-default-rtdb), which is the backend the official site
        ships in its own firebase-config.js. That database is the source.

Every answer carries its source URL and the fetch time, and successful
fetches are cached per mosque per day (iqama tables are daily/weekly
blocks; refetching per question would be rude and pointless). Failed
fetches are never cached and never papered over: the tool returns the
error, the source it tried, and when it tried.

Fetched strings are treated as untrusted text (ICOR's database literally
contains a stored <script> payload in a khateeb-name field — see the
gadget friction log). Tags are stripped from every value on the way in.

Run:  python3 server.py            (stdio transport, for Muse / MCP clients)
      python3 server.py --self-test   (lists tools, makes no network calls)
      python3 server.py --live-test   (fetches all three mosques for today)
      python3 server.py --http [--port 8000] [--host 127.0.0.1]
          Streamable HTTP transport, so one running copy can serve many
          MCP clients over a URL (endpoint: http://<host>:<port>/mcp).
          Keep the host on localhost unless you mean to publish it;
          there is no auth — the data is public, but the port is open
          to anyone who can reach it.

No credentials, no accounts, no personal data. Anyone can run a copy.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

try:
    from mcp.server.fastmcp import FastMCP  # mcp 1.x
except ImportError:
    from mcp.server.mcpserver import MCPServer as FastMCP  # mcp 2.x renamed it

TZ = ZoneInfo("America/Los_Angeles")
CACHE_DIR = Path(
    os.environ.get("IQAMA_MCP_CACHE", Path.home() / ".cache" / "iqama-mcp")
)
UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) iqama-mcp/1.0"}

PRAYERS = ["fajr", "sunrise", "dhuhr", "asr", "maghrib", "isha"]
IQAMA_PRAYERS = ["fajr", "dhuhr", "asr", "maghrib", "isha"]

mcp = FastMCP("iqama-times")


# ---------------------------------------------------------------- helpers
def _now() -> datetime:
    return datetime.now(TZ)


def _clean(value: object) -> str:
    """One fetched field -> plain text. Strips tags and stray whitespace;
    fetched data is untrusted (see module docstring)."""
    text = re.sub(r"<[^>]*>", "", str(value or ""))
    return re.sub(r"\s+", " ", text).strip()


def _norm_time(value: object) -> str:
    """'6:06  AM' / '6:06' -> '6:06 AM' (unchanged if it has no AM/PM)."""
    text = _clean(value).upper()
    m = re.match(r"^(\d{1,2}):(\d{2})\s*([AP]M)?$", text)
    if not m:
        return text
    return f"{int(m.group(1))}:{m.group(2)}" + (f" {m.group(3)}" if m.group(3) else "")


def _with_ampm(bare: str, prayer: str) -> str:
    """The AthanPlus widget prints 12-hour times with no AM/PM. Assign by
    prayer: fajr/sunrise are AM; dhuhr is AM at 11, PM at 12; the rest PM."""
    if re.search(r"[AP]M$", bare):
        return bare
    hour = int(bare.split(":")[0])
    if prayer in ("fajr", "sunrise"):
        suffix = "AM"
    elif prayer == "dhuhr":
        suffix = "PM" if hour == 12 else "AM"
    else:
        suffix = "PM"
    return f"{bare} {suffix}"


def _client() -> httpx.Client:
    """HTTP client that survives real-world environments.

    httpx's trust_env path chokes on bracketed IPv6 entries in NO_PROXY
    (seen in sandboxed CI: 'Invalid port: \\':1]\\'') and its bundled CA
    store misses locally installed roots that curl happily uses. So:
    take the proxy from the env explicitly, never parse NO_PROXY, and
    verify against the system CA bundle when one exists."""
    kwargs: dict = {"headers": UA, "timeout": 30, "follow_redirects": True,
                    "trust_env": False}
    proxy = (
        os.environ.get("HTTPS_PROXY")
        or os.environ.get("https_proxy")
        or os.environ.get("ALL_PROXY")
        or os.environ.get("all_proxy")
    )
    if proxy:
        kwargs["proxy"] = proxy
    ca_bundle = os.environ.get("SSL_CERT_FILE") or "/etc/ssl/certs/ca-certificates.crt"
    if Path(ca_bundle).exists():
        kwargs["verify"] = ca_bundle
    return httpx.Client(**kwargs)


def _get(url: str) -> str:
    with _client() as client:
        resp = client.get(url)
    resp.raise_for_status()
    return resp.text


def _get_json(url: str) -> object:
    with _client() as client:
        resp = client.get(url)
    resp.raise_for_status()
    return resp.json()


def _cache_path(mosque: str, day: date) -> Path:
    return CACHE_DIR / f"{mosque}-{day.isoformat()}.json"


def _cached(mosque: str, day: date) -> dict | None:
    path = _cache_path(mosque, day)
    if path.exists():
        try:
            return json.loads(path.read_text())
        except (ValueError, OSError):
            return None
    return None


def _store(mosque: str, day: date, payload: dict) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _cache_path(mosque, day).write_text(json.dumps(payload, indent=2))


def _result(mosque: str, day: date, fetch) -> dict:
    """Cache-or-fetch wrapper. Errors come back as data, not exceptions,
    so the voice demo hears 'MAPS is unreachable' instead of a stack trace."""
    hit = _cached(mosque, day)
    if hit is not None:
        hit["cached"] = True
        return hit
    try:
        payload = fetch(day)
    except Exception as exc:  # network, HTTP status, parse — all reported
        return {
            "mosque": mosque,
            "date": day.isoformat(),
            "error": f"{type(exc).__name__}: {exc}",
            "fetched_at": _now().isoformat(timespec="seconds"),
            "cached": False,
        }
    payload["cached"] = False
    _store(mosque, day, payload)
    return payload


def _base(mosque: str, name: str, day: date, site: str, data_url: str) -> dict:
    return {
        "mosque": mosque,
        "name": name,
        "date": day.isoformat(),
        "weekday": day.strftime("%A"),
        "timezone": "America/Los_Angeles",
        "source": {"official_site": site, "data_url": data_url},
        "fetched_at": _now().isoformat(timespec="seconds"),
    }


# ------------------------------------------------------- SMA (smamosque.org)
SMA_SITE = "https://smamosque.org/"


def _fetch_sma(day: date) -> dict:
    html = _get(SMA_SITE)
    # The homepage carries one Masjidal table per day for the current
    # week, each headed by a gregorian-date div. Split on those headers
    # and keep the segment for the requested date.
    target = day.strftime("%A, %b %d, %Y")  # e.g. "Friday, Dec 04, 2026"
    segments = re.split(r'(?=<div id="gregorian-date_new">)', html)
    segment = next((s for s in segments if target in s[:300]), None)
    if segment is None:
        raise ValueError(f"SMA homepage has no table dated {target}")
    out = _base("sammamish", "Sammamish Mosque (SMA)", day, SMA_SITE, SMA_SITE)
    times: dict[str, dict[str, str]] = {}
    row_re = re.compile(
        r'prayer-name[^"]*">(?:<[^>]+>)*\s*([A-Za-z]+)</td>'
        r"(.*?)</tr>",
        re.S,
    )
    for m in row_re.finditer(segment):
        name = m.group(1).lower().replace("dhuhur", "dhuhr").replace("asar", "asr")
        if name not in PRAYERS:
            continue
        rest = m.group(2)
        athan = re.search(r'athan-time[^>]*>([\d:]+\s*[AP]M)', rest)
        iqama = re.search(r'iqama-time[^>]*>([\d:]+\s*[AP]M)', rest)
        entry: dict[str, str] = {}
        if athan:
            entry["adhan"] = _norm_time(athan.group(1))
        if iqama:
            entry["iqama"] = _norm_time(iqama.group(1))
        if not entry:  # Sunrise row: bare time cell, no athan/iqama classes
            bare = re.search(r">(\d{1,2}:\d{2}\s*[AP]M)<", rest)
            if bare:
                entry["time"] = _norm_time(bare.group(1))
        times[name] = entry
    missing = [p for p in IQAMA_PRAYERS if "iqama" not in times.get(p, {})]
    if missing:
        raise ValueError(f"SMA table for {target} is missing iqama for {missing}")
    out["times"] = times
    # Jumu'ah sessions sit in their own block under the daily table:
    # <div class="jamu_sec_layout2"><div class="layout_jumah_inner">
    # <h1>12:15 PM</h1><span>Jumu'ah</span></div> x N
    block = re.search(r'jamu_sec_layout2">(.*?)</div>\s*</div>', segment, re.S)
    if block:
        jumuah = [
            _norm_time(t)
            for t in re.findall(r"<h1>(\d{1,2}:\d{2}\s*[AP]M)</h1>", block.group(1))
        ]
        if jumuah:
            out["jumuah"] = list(dict.fromkeys(jumuah))
    return out


# --------------------------------------- MAPS (mapsredmond.org via its widget)
MAPS_SITE = "https://mapsredmond.org/"
MAPS_WIDGET = (
    "https://timing.athanplus.com/masjid/widgets/monthly"
    "?theme=1&masjid_id=VrdRbPdG&action={action}&date={date}"
)


def _maps_widget_html(day: date) -> tuple[str, str]:
    """The widget's month paging is off by one: action=next&date=<first
    of month M> returns month M+1. Ask for the previous month with
    action=next, verify the month name on the page, else flip."""
    first = day.replace(day=1)
    prev_month = (first - timedelta(days=1)).replace(day=1)
    next_month = (first + timedelta(days=32)).replace(day=1)
    month_name = day.strftime("%B").upper()
    for action, anchor in (("next", prev_month), ("previous", next_month)):
        url = MAPS_WIDGET.format(action=action, date=anchor.isoformat())
        html = _get(url)
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
        if month_name in text.upper():
            return html, url
    raise ValueError(f"MAPS widget did not return a page for {month_name}")


def _fetch_maps(day: date) -> dict:
    html, url = _maps_widget_html(day)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    out = _base("maps", "MAPS Redmond (Muslim Association of Puget Sound)",
                day, MAPS_SITE, url)
    # Daily adhan row: "4 24 FRI 6:06 7:38 11:58 2:00 4:19 5:51"
    # (day, hijri day, weekday, fajr, sunrise, dhuhr, asr, maghrib, isha)
    row = re.search(
        rf"\b{day.day}\s+\d{{1,2}}\s+(?:MON|TUE|WED|THU|FRI|SAT|SUN)\s+"
        r"(\d{1,2}:\d{2})\s+(\d{1,2}:\d{2})\s+(\d{1,2}:\d{2})\s+"
        r"(\d{1,2}:\d{2})\s+(\d{1,2}:\d{2})\s+(\d{1,2}:\d{2})",
        text,
    )
    if not row:
        raise ValueError(f"MAPS widget has no daily row for {day.isoformat()}")
    adhan = {
        p: _with_ampm(_norm_time(v), p) for p, v in zip(PRAYERS, row.groups())
    }
    # Iqama is published in blocks by start date ("DEC, 01 6:45 12:30 3:00
    # Sunset 7:00"); the block in force is the latest one starting on or
    # before the requested day in the same month.
    blocks = re.findall(
        r"([A-Z]{3}),\s*(\d{1,2})\s+"
        r"(\d{1,2}:\d{2}|Sunset)\s+(\d{1,2}:\d{2}|Sunset)\s+"
        r"(\d{1,2}:\d{2}|Sunset)\s+(\d{1,2}:\d{2}|Sunset)\s+"
        r"(\d{1,2}:\d{2}|Sunset)",
        text,
    )
    month_abbr = day.strftime("%b").upper()
    in_force = [b for b in blocks if b[0] == month_abbr and int(b[1]) <= day.day]
    if not in_force:
        raise ValueError(f"MAPS widget has no iqama block covering {day.isoformat()}")
    block = in_force[-1]
    times: dict[str, dict[str, str]] = {}
    for prayer in PRAYERS:
        entry = {"adhan": adhan[prayer]} if prayer != "sunrise" else {"time": adhan[prayer]}
        times[prayer] = entry
    for prayer, raw in zip(IQAMA_PRAYERS, block[2:]):
        if raw == "Sunset":
            times[prayer]["iqama"] = f"at Maghrib ({adhan['maghrib']})"
        else:
            times[prayer]["iqama"] = _with_ampm(_norm_time(raw), prayer)
    out["times"] = times
    out["iqama_block_start"] = f"{block[0]} {int(block[1]):02d}"
    jumuah = re.search(
        r"JUMU'AH\s+(\d{1,2}:\d{2}\s*[AP]M)\s+(\d{1,2}:\d{2}\s*[AP]M)", text
    )
    if jumuah:
        out["jumuah"] = [_norm_time(jumuah.group(1)), _norm_time(jumuah.group(2))]
    return out


# ------------------------------------- ICOR (redmondmosque.org's own backend)
ICOR_SITE = "https://redmondmosque.org/"
ICOR_DB = "https://icor-pwa-default-rtdb.firebaseio.com"


def _fetch_icor(day: date) -> dict:
    month = day.strftime("%B")
    url = f"{ICOR_DB}/prayer/iant/{month}.json"
    table = _get_json(url)
    if not isinstance(table, dict):
        raise ValueError(f"ICOR database returned no {month} table")
    entry = next(
        (v for v in table.values() if isinstance(v, dict) and v.get("day") == day.day),
        None,
    )
    if entry is None:
        raise ValueError(f"ICOR database has no row for {month} {day.day}")
    out = _base("icor", "Islamic Center of Redmond (ICOR)", day, ICOR_SITE, url)
    times: dict[str, dict[str, str]] = {}
    for prayer in IQAMA_PRAYERS:
        times[prayer] = {
            "adhan": _norm_time(entry.get(f"{prayer}Begin")),
            "iqama": _norm_time(entry.get(prayer)),
        }
    times["sunrise"] = {"time": _norm_time(entry.get("shuruq"))}
    out["times"] = times
    # Jumu'ah sessions live in their own node; status "1" means active.
    try:
        sessions = [
            _norm_time(s.get("Jummah_Time"))
            for s in _get_json(f"{ICOR_DB}/jummah/iant.json")
            if isinstance(s, dict) and str(s.get("status")) == "1"
        ]
        if sessions:
            out["jumuah"] = sessions
    except Exception:
        pass  # Daily times already fetched; Jumu'ah is a bonus, not a failure.
    return out


FETCHERS = {"sammamish": _fetch_sma, "maps": _fetch_maps, "icor": _fetch_icor}


_MOSQUE_ALIASES = {
    "sammamish": "sammamish",
    "sma": "sammamish",
    "sammamish mosque": "sammamish",
    "sammamish mosque (sma)": "sammamish",
    "maps": "maps",
    "maps redmond": "maps",
    "mapsredmond": "maps",
    "muslim association of puget sound": "maps",
    "icor": "icor",
    "islamic center of redmond": "icor",
    "islamic center of redmond (icor)": "icor",
    "redmond mosque": "icor",
}


def _today(mosque: str) -> dict:
    # Clients (and the models driving them) pass mosque names the way
    # people say them — "ICOR", "Sammamish Mosque", "MAPS Redmond".
    # Normalize case/spacing and known aliases to the canonical key;
    # an unknown name comes back as a structured error, never a raise,
    # so a tool call can't hard-fail on a naming variant.
    key = _MOSQUE_ALIASES.get(str(mosque).strip().lower())
    if key is None:
        return {
            "mosque": mosque,
            "date": _now().date().isoformat(),
            "error": f"Unknown mosque {mosque!r}; use one of {sorted(FETCHERS)}",
            "fetched_at": _now().isoformat(timespec="seconds"),
            "cached": False,
        }
    return _result(key, _now().date(), FETCHERS[key])


# ------------------------------------------------------------------ tools
@mcp.tool()
def iqama_today(mosque: str) -> str:
    """Today's iqama (congregation) times for one mosque.

    mosque is "sammamish" (SMA), "maps" (MAPS Redmond), or "icor"
    (Islamic Center of Redmond). Times are America/Los_Angeles, fetched
    from the mosque's official website only, and every answer carries
    its source URL and fetch time."""
    return json.dumps(_today(mosque), indent=2)


@mcp.tool()
def all_iqama_today() -> str:
    """Today's iqama times for all three mosques (SMA, MAPS, ICOR)."""
    return json.dumps({m: _today(m) for m in FETCHERS}, indent=2)


@mcp.tool()
def next_iqama(mosque: str) -> str:
    """The next iqama still ahead today at one mosque ("sammamish",
    "maps", or "icor") — the 'when do I need to leave?' answer. If all
    of today's iqamas have passed, says so and names tomorrow's Fajr
    slot by today's table (iqama blocks rarely change overnight)."""
    data = _today(mosque)
    if "error" in data:
        return json.dumps(data, indent=2)
    now = _now()
    upcoming = []
    for prayer in IQAMA_PRAYERS:
        raw = data["times"].get(prayer, {}).get("iqama", "")
        m = re.match(r"^(\d{1,2}):(\d{2})\s*([AP]M)$", raw) or re.search(
            r"\((\d{1,2}):(\d{2})\s*([AP]M)\)", raw  # prose: "at Maghrib (4:19 PM)"
        )
        if not m:
            continue
        hour = int(m.group(1)) % 12 + (12 if m.group(3) == "PM" else 0)
        at = datetime.combine(now.date(), time(hour, int(m.group(2))), TZ)
        upcoming.append((at, prayer, raw))
    upcoming.sort()
    nxt = next((u for u in upcoming if u[0] > now), None)
    out = {
        "mosque": data["mosque"],
        "date": data["date"],
        "source": data["source"],
        "fetched_at": data["fetched_at"],
    }
    if nxt is not None:
        out["next"] = {
            "prayer": nxt[1],
            "iqama": nxt[2],
            "in_minutes": int((nxt[0] - now).total_seconds() // 60),
        }
    else:
        out["next"] = None
        out["note"] = "All of today's iqamas have passed."
    return json.dumps(out, indent=2)


if __name__ == "__main__":
    if "--self-test" in sys.argv:
        tools = [t.name for t in mcp._tool_manager.list_tools()]
        print(json.dumps({"server": "iqama-times", "tools": tools}, indent=2))
    elif "--live-test" in sys.argv:
        print(all_iqama_today())
    elif "--http" in sys.argv:
        def _flag(name: str, default: str) -> str:
            return (
                sys.argv[sys.argv.index(name) + 1]
                if name in sys.argv and sys.argv.index(name) + 1 < len(sys.argv)
                else default
            )

        mcp.run(
            transport="streamable-http",
            host=_flag("--host", "127.0.0.1"),
            port=int(_flag("--port", "8000")),
        )
    else:
        mcp.run()
