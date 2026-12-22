# Briefings (v1.6)

Two parts, as Aaron asked:

1. **Spoken**: 30 to 45 seconds, most important first, a dry and calm butler, empty parts left out.
2. **The page**: a fuller "issue" with tabs (Today, Games, News, Discord, Recap), opened by voice,
   by the "Your briefing's ready" yes, or with `jarvis briefing open`. It opens in its own window
   on the second screen.

Every day there's a daily issue; on `[briefing] weekly_day` (Sunday) it's the bigger weekly recap.

## How you get it

- **The offer.** The first time you're at the PC on a new day (keyboard or mouse used in the last
  minute, not before `offer_from_hour`, 5 AM), Jarvis says "Your briefing's ready. Want to hear it?"
  and listens for a yes, like closing an app (the tile's YES / NO work too). Yes reads it and opens
  the page; no says "Whenever you're ready". Asked once a day. It waits while a Steam game is
  running or an app in `call_apps` (Discord, Teams, Zoom) is using the microphone, and asks when
  that ends. The issue is built in the background first, so the offer never waits on the internet.
- **By voice, any time.** "Brief me" (say it and show it), "read my briefing" (say it), "show my
  briefing" (page only), "weekly recap". Asking counts as today's offer. Reading it out works
  in quiet mode too, since you asked.
- **Command line.** `jarvis briefing build` (make today's issue now and print the spoken version),
  `open`, `say`, and `sample` (the page with made-up data, to check the look; `--style cyan|ghost|banner`).

## Reminders

"Remind me to call the bank at ten", "remind me tomorrow to return the mic stand", "remind me to
look at chairs" (no time). Claude turns the time into a date and time (it gets the current date and
time with every command). A reminder with a time is said out loud when it comes due ("Reminder: call
the bank.") and pops up on the tile; one with only a day, or none, waits on the briefing. "What are
my reminders", "I called the bank" (done). Kept in `state/reminders.json`; done ones stay 30 days.
Discord asks ("on tonight?") show on the Discord tab and in the spoken version; later a calendar
(Outlook or Google) can feed the same section.

## What's in it, and where it comes from

| Section | Source | Notes |
| --- | --- | --- |
| Reminders | `state/reminders.json` | Today, the week, undated |
| Weather | Open-Meteo (free, no key) | Location: Windows location service first (`location = "auto"`), then `city`; cached 6 h; only coordinates are sent |
| Your games | Steam's files on this PC | Installed games played in the last 30 days, all-time hours |
| Updates | Steam news API (`ISteamNews/GetNewsForApp`, no key) | Official announcements and patch notes only, last 3 days (7 weekly) |
| Wishlist sales | `IWishlistService/GetWishlist` + `IStoreBrowseService/GetItems` (no key) | Needs the Steam profile's Game details to be public; otherwise the page says so |
| News | RSS feeds in `news_feeds` (PC Gamer, Rock Paper Shotgun, Eurogamer) | Deduplicated, last 2 days (7 weekly) |
| Because you asked | Your recent questions in `logs/commands.jsonl` and `topics` | Matched on this PC, never sent anywhere |
| Recap | `state/briefing/stats.json` + logs | Play time per day, top songs, what you asked, false wakes, restarts, GPU/CPU peaks |
| Discord | `discordlink.DiscordLink.briefing_section` (docs/discord.md) | Asked to play, Squad radar (busy calls), DMs and mentions from the last hours. "Not linked" with setup steps while the link is off; "offline" note when the Discord app wasn't reachable |

**Recap data is gathered while Jarvis runs** (`jarvis/briefing/stats.py`, one background thread):
an hourly snapshot of Steam's lifetime play times (hours per day = today's total minus the day
before), GPU and CPU temperature each minute (LibreHardwareMonitor or HWiNFO, same as "what's my GPU
temp"; every 10 minutes when neither is running), and Spotify's last 50 plays every 30 minutes
(Spotify only remembers 50). So the first day's recap says "hours start counting today", and the
weekly one fills in over its first week.

**Any source can fail on its own.** Each runs in parallel with a 6 s timeout; a failure leaves its
section out (the page shows why) and the rest still comes. With no internet at all you still get
reminders and the recap.

## The spoken version

`jarvis/briefing/build.py: spoken()`. In order: greeting, today's reminders (or the next one),
weather ("4 degrees and clear, rain from 6 PM"), news about your games (two at most, the second
short), the best wishlist sale, one "because you asked" story, yesterday's (or the week's) play time,
the week's top song (weekly), then PC health only when it's worth saying (GPU over 85°, Jarvis had to
restart). Trimmed from the end to about 115 words. Game names are made speakable ("HELLDIVERS™ 2" →
"Helldivers 2"), small numbers are words, times are "6:30 PM". No Claude call: it's instant, free
and works offline.

## The page

`jarvis/briefing/page.html` is one self-contained file (styles and code inline); the issue's JSON is
put inside it. Every piece of text from the internet is set with `textContent`, never as HTML; links
must be `https://`; a Content Security Policy blocks everything else. The look is B2 "Black Ice in
Redline" from the mockups: the tile's palette and Orbitron labels, VT323 headlines, a terminal body,
clipped cells, scan lines. Colours are CSS variables, and `[briefing] style` swaps them: `redline`
(default), `cyan` (colours swapped, B4), `ghost` (open cells, Orbitron title, B3), `banner` (red
header bar, filled labels, B5). Real game art (Steam's header images) and news photos get a glitch
treatment (colour band, scan lines, a jitter on hover; none with reduced motion).

Keys: 1-5 tabs, R read aloud, ←/→ past issues, Esc close.

**Window.** With the desktop tile running, the tile shows the page in a WebView2 window of its own
(no browser needed; `tile/PROTOCOL.md`, "Briefing window"), on `screen = "second"` (a portrait
screen is preferred; the main one when there's only one). Without a tile that can, a Chromium
browser in app mode (no tabs or address bar): Edge, Chrome, Brave, Vivaldi or Chromium, with its own
small profile in `state/briefing/window/` so it doesn't touch any browser you use, moved into place
once it shows up. Opera and Opera GX ignore app mode (checked on the PC), so they're not used; with
none of those, the page opens as a tab in the default browser.

**While Jarvis runs** the page comes from a tiny server on 127.0.0.1 (random port, random token
in every path, Host header checked), so "HEAR IT" makes Jarvis read it out and story links open in
your normal browser. It only opens `https://` links that are in a saved issue. Without Jarvis
(`jarvis briefing open`), the saved `.html` file opens directly.

**Past issues** are `state/briefing/issues/<date>.json` and `.html`, kept `keep_days` (30) days, on
this PC only (git ignores `state/`).

## Asking about one thing (2026-12-22)

A question about one topic gets a short answer on just that topic, never the whole briefing.
"Brief me" (or asking for the daily briefing or weekly recap) is the only way to hear all of it.

- **Weather** has its own `weather` tool (`jarvis/briefing/weather.py`, `WeatherNow`), with
  `when` now | today | tonight | tomorrow | week and `focus` general | rain | temperature | wind.
  Common phrasings ("what's the weather like outside", "will it rain tonight", "do I need an umbrella",
  "forecast for tomorrow") skip Claude through router rules. Every question fetches Open-Meteo fresh
  (its `current` block is the latest 15-minute reading, `as_of` in the result); the briefing's saved copy
  is never used. If the fetch fails Jarvis says so and gives the last reading with its age:
  "I can't reach the weather service. As of 12 minutes ago: ...".
- **Game news, sales, headlines** are `briefing` actions `game_news` (with `game`), `sales`, `headlines`.
  They read today's issue; for a game that isn't in it, Steam news for the last 14 days is fetched live.
- **Reminders** stay on the `reminder` tool.

## Play time

- Steam gives two figures per game in `localconfig.vdf`: all time (`Playtime`) and its own last two
  weeks (`Playtime2wks`). The Games table shows the two-week figure as the main number and bar, with all
  time as a small dim column. All time is never shown as recent.
- While Jarvis runs, the stats sampler records play sessions of the running Steam game
  (`sessions` in `state/briefing/stats.json`, gaps under 3 minutes join a session). This gives
  "played yesterday" and a 30-day count. A switch on the Games table picks 14 days (Steam) or 30 days
  (Jarvis's own count, labelled "hours since <date>" until tracking is a month old).
- When hours aren't known yet, "Played" names the games Steam saw since yesterday instead of a dash.
- Non-Steam games aren't detected yet.

## PC health and "regenerate"

- The recap covers the last full day, so the PC health cell also shows temperatures read when the
  issue was built and today's peak, labelled "now" and "today's peak". If no temperature source
  answers it says the monitor isn't running instead of staying blank. The sampler looks for a monitor
  every 2 minutes after three misses (was 10).
- "Regenerate / refresh / update my briefing" (router rule, action `refresh`) rebuilds from fresh data,
  reloads the open page and says "Done, it's updated" (plus any source it couldn't reach). It is not read out.

## Briefing button on the tile

The full tile has a briefing button (tile side: PR 93). It sends `open_briefing`; Jarvis opens the page
(not read aloud) and answers `{ok, message}`. A `briefing` event `{ready, seen}` lights a dot while
today's issue is ready and unopened; it is replayed to a tile that joins later. Contract:
`tile/PROTOCOL.md`, "Briefing button".

## Settings

All in `[briefing]` (see `BriefingConfig` in `jarvis/config.py`), and in the tile's console under
Settings > Briefing. None are needed: the defaults work. To set a city for the weather without the
tile:

```toml
[briefing]
city = "Leeds"
```

## Checking it on the PC (not done yet)

1. `uv sync` (adds the Windows location package), then `uv run jarvis briefing sample`: the page
   with made-up data opens on the second screen. Check the look, the tabs, the window position.
2. `uv run jarvis briefing build`: a real issue. Note what it says is offline, if anything. The
   wishlist needs Steam > Profile > Privacy > Game details: Public.
3. `uv run jarvis briefing open`, then `uv run jarvis briefing say`.
4. Windows location: Settings > Privacy & security > Location > "Let desktop apps access your
   location" on. If it stays off, set a city.
5. With `jarvis run` going: "remind me to stretch in two minutes" and wait; "brief me"; the HEAR IT
   button; a story link (should open in your normal browser).
6. Next morning: the offer, with and without a game running.

Not yet verified against the live services: Open-Meteo, Steam news, wishlist and store prices (the
request shapes follow their documentation and are unit tested), app-window placement on a
portrait screen with display scaling, the microphone-in-use check for Discord calls.

## Later

- Calendar: Outlook or Google feeding the reminders section.
- News "because you asked" could use Claude to judge relevance instead of shared words.
- The tile could get a briefing button (today: say it, or type "brief me" in the console).
