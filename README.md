# Iqama MCP Server — Sammamish · MAPS · ICOR

Ask your AI **"when's iqama?"** and get a real answer — from the
mosque's own website, not a scraper site.

This is a small [MCP](https://modelcontextprotocol.io) server that
returns today's iqama (congregation) times for three Seattle-Eastside
mosques:

- **Sammamish Mosque (SMA)** — from smamosque.org
- **MAPS Redmond** — from MAPS's own prayer-times widget, the one
  mapsredmond.org embeds
- **ICOR (Islamic Center of Redmond)** — from redmondmosque.org's own
  prayer-times backend

**No accounts. No API keys. No personal data.** The times are public;
the server just knows where each mosque actually publishes them —
none of the three offers an API — and caches them once a day so it
never hammers a small community website.

## Quick start (2 minutes)

You need Python 3.10+.

**macOS / Linux**

```sh
unzip iqama-mcp-server.zip
cd iqama-mcp-server
./install.sh
```

**Windows (PowerShell)**

```powershell
Expand-Archive iqama-mcp-server.zip
cd iqama-mcp-server
powershell -ExecutionPolicy Bypass -File install.ps1
```

The installer sets everything up, self-tests, and prints the exact
config to paste for your AI app:

- **Muse** — hand this folder to your Muse and say *"Install the
  iqama MCP connector from this folder."* It follows
  `SETUP-FOR-MUSE.md` and verifies itself before reporting back.
- **Claude Desktop** — paste the printed block into
  `claude_desktop_config.json` (template in `configs/`), restart.
- **Claude Code** — `claude mcp add iqama -- <printed command>`, or
  use `configs/claude_code.mcp.json` as your project's `.mcp.json`.
- **Any other MCP client** — point it at
  `.venv/bin/python server.py` (stdio transport).

## Ask it things like

- "When's Asr iqama at Sammamish Mosque today?"
- "What's the next iqama at ICOR, and how long do I have?"
- "Which of the three mosques has the latest Isha tonight?"
- "What are the Jumu'ah times at MAPS on Friday?"

## Tools

| Tool | What it returns |
| --- | --- |
| `iqama_today(mosque)` | Today's adhan + iqama for `"sammamish"`, `"maps"`, or `"icor"`, plus Jumu'ah times where published |
| `all_iqama_today()` | All three mosques in one call |
| `next_iqama(mosque)` | The next iqama still ahead today, and in how many minutes |

Every response includes the source URL and fetch time. Successful
fetches are cached per mosque per day under `~/.cache/iqama-mcp/`
(override with `IQAMA_MCP_CACHE`); failures are returned as errors
and never cached — **the server would rather say "couldn't fetch"
than guess a prayer time.**

## Share one copy with everyone (optional)

Instead of everyone running their own, one person can host a copy
and the rest just connect by URL:

```sh
.venv/bin/python server.py --http --host 0.0.0.0 --port 8000
# endpoint: http://<host>:8000/mcp   (see configs/remote_http.mcp.json)
```

The daily cache is shared, so one hosted copy fetches each mosque
once a day for the whole group. Note: there is **no authentication**
(the data is public) — anyone who can reach the port can use it, so
keep it on a trusted network or behind your own tunnel/VPN.

## Why not just use an aggregator site?

Prayer-time aggregators scrape, lag, and have been caught publishing
one masjid's times under another's name. Each fetcher here follows
the mosque's own publishing path, and fetched text is treated as
untrusted (tags stripped) before it reaches your AI.

## Troubleshooting

- **`ModuleNotFoundError: mcp`** — you ran the system Python. Use the
  bundle's venv python: `.venv/bin/python server.py`.
- **A mosque returns an error** — its site is down or changed layout.
  The other two keep working; try again tomorrow (failures aren't
  cached, so a later ask retries).
- **Times look a day old** — check the `fetched_at` in the answer and
  the files in `~/.cache/iqama-mcp/`; delete a day's file to force a
  refetch.

Times are America/Los_Angeles. Be a good citizen: these are small
community sites, and the daily cache exists on purpose — don't
defeat it.
