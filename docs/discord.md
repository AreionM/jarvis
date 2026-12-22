# Discord link (v1.7)

Jarvis can work with the Discord app on this PC: mute or deafen you, leave or join a call, say
who is in a call, read out the messages Discord pops up, turn "wanna game tonight?" into a
reminder (and a line in the briefing), and tell you quietly on the tile when friends fill a call.

**Status: built and tested against a pretend Discord only. It has not run on a real Discord
account.** It is off (`[discord] enabled = false`) until you set it up below.

## How it works

Discord's desktop app opens a local connection (a Windows pipe, `discord-ipc-0`) for games. Jarvis
uses it through a Discord app *you* register, so it acts only as you, inside your own client. It
does not use your account's web API, send messages or log in with your account token, so it is not
a "self-bot" (the thing Discord closes accounts for).

Code: `jarvis/discordrpc.py` (the connection), `jarvis/discordlink.py` (what it does),
`jarvis/discordcli.py` (`jarvis discord ...`), tests in `tests/test_discord.py`.

## One-time setup (about 10 minutes)

1. Go to https://discord.com/developers/applications, press **New Application**, name it "Jarvis".
2. Copy the **Application ID** (General Information).
3. **OAuth2**: copy the **Client Secret** (press Reset Secret if none shows). Under **Redirects**
   add `http://127.0.0.1` and save.
4. **App Testers** (left menu, or under Installation / Bot depending on the portal's layout): invite
   your own Discord account as a tester and accept the invite. Discord only lets unapproved apps use
   the local connection for their testers (up to 50 people). A friend using their own copy of Jarvis
   makes their own app the same way.
5. In a terminal: `uv run jarvis keys`. Paste the Application ID and Client Secret when asked
   (they go in Windows Credential Manager, never in a file).
6. Open the Discord app, then `uv run jarvis discord login`. A box in Discord asks to allow Jarvis
   ("Access your voice settings", "Receive notifications"...). Press **Authorize**.
7. In `config.toml` under `[discord]` set `enabled = true` and `watch_servers = ["Your server name"]`.
8. Check: `uv run jarvis discord status`, then `uv run jarvis discord watch` (60 seconds; join a call
   or have a friend message you meanwhile). It prints what Discord reported, with no message text.
9. Restart Jarvis (`jarvis run`). Then try "who's in the call", "leave the call", "read my Discord messages".

## Limits Discord sets

- Unapproved apps work only for the app's testers (up to 50 people). Discord's docs mention a limit
  of 10 servers and 10 channels for unapproved apps, but that is about *creating* them. Jarvis
  has no limit by default (`watch_limit = 0`; change it in settings or by voice), taking turns
  between your servers if you set one. If Discord ever refuses a subscription, the channels that
  worked stay watched, a quiet note says so, and `jarvis discord watch` prints Discord's error
  under `subscribe_errors`.
- Choose the monitored servers in the app's settings (Discord page: pick from the servers you're in)
  or by voice: "start monitoring Ace Server", "stop monitoring Afterlife", "which servers are you
  monitoring". Names are matched loosely and Jarvis says which server it picked. It applies at
  once.
- Only one app can control your voice settings at a time.
- Message text comes only from the notifications Discord shows you (for example a DM or a mention);
  Jarvis cannot read old messages or history, and it keeps what it sees only in memory for 24 hours.
  What you act on can reach git-ignored files on this PC: a "wanna game tonight?" reminder is saved
  in `state/reminders.json`, and asks and messages appear in the day's briefing issue. Reading
  messages aloud is kept out of `logs/commands.jsonl` and out of Claude's memory of recent exchanges.
- Joining a call while already in one is refused by Discord; Jarvis says so rather than forcing a move.

## Things to confirm on the real thing

These are the unknowns. `jarvis discord watch` shows most of them (`voice_events_seen`, `rooms`).

1. **The call alert may not work** if Discord won't report voice channels you haven't joined to an
   unapproved app. If `rooms` stays empty or the counts never change while friends are in a call,
   that is the answer; the alert then only works for the call you are in.
2. The shape of the message notification (author, text). It is read defensively; if "read my
   Discord messages" says nothing, send `jarvis discord watch` output to Claude.
3. The sign-in's redirect address (`http://127.0.0.1`). If Discord rejects it, change `redirect_uri`
   under `[discord]` and the matching entry in the portal.
4. Whether "Discord isn't running" recovers on its own after you start Discord (it should, within 30 s).

## What it says and does

| You say | Result |
| --- | --- |
| "leave the call", "leave Discord" | Leaves your voice call |
| "who's in the call" | Names the people in your call, or in the watched calls |
| "are any of my friends in a call" | Friends only: "Yes, Freya is in Book with two others." A short no if none; says so if your friends list is empty |
| "who is she with" | Right after that: names the others in that call |
| "is anyone in a call" | Everyone in the watched calls |
| "who's in VC in Afterlife" | Only that server (a channel name works too) |

Message reading is proven live (2026-12-22): "what was my most recent message?" read a real Discord message aloud.
The text is kept out of `commands.jsonl` (logged as "(private)") when the `messages` action ran; it only appears on
the tile's live log line on your own screen.

**Nicknames.** "Call that person Metal Wolf" (the person just mentioned: the sender of the message just read, or the one
named in "are my friends in a call") or "call Freya Metal Wolf" saves a nickname under their Discord id, so it survives
a name change. Say "stop calling him that" to remove it and "who has a nickname" to list them. Jarvis then uses the
nickname when it reads messages, says who is in a call, in alerts, reminders and the briefing, and you can say it
("friend volume for Metal Wolf"). Edit them in Settings > Discord > "Nicknames for people". Friends are still matched by
their real Discord name.

Names and channel names are read and shown cleaned: "† Freya †" becomes "Freya" and fancy lettering becomes plain text.
| "read my Discord messages" | The last three popped-up messages |
| "mute / unmute me on Discord", "deafen myself" | Discord's own mute and deafen (not the Voicemeeter mic) |
| "join Squad" | Joins a watched voice channel by name |
| "turn Alex up to 150 on Discord" | One person's volume, 0 to 200 percent |
| "add everyone in Book as Discord friends" | Adds the people in that call to the friends list for the call alert |

A message that looks like an invite ("wanna game tonight?") also gets a quiet tile notice, an
undated reminder ("Answer Sam on Discord: ...") and a line in the briefing.

## The call alert and your friends list

When a friend is in a watched call you aren't in, you get one quiet note on the tile (never spoken):
"1 friend in Book: Sam, plus 2 others: ...". It names who is there, friends first. If more friends
join the same call the note is updated (at most every 30 seconds) instead of a new alert, and a
call you leave and come back to stays quiet for `call_alert_cooldown_min` (30). A call that is
already running when Jarvis starts doesn't alert. `call_alert_friends` (default 1) is how many
friends it takes.

**Discord does not let an app like this read your friends list** (the `relationships.read` scope
needs Discord's approval; the Social SDK access form is the route if you ever want to ask). Nor can
it read your DM list (`dm_channels.read` is for approved partners). So Jarvis keeps its own list,
`friends` under `[discord]`:
- **Settings > Discord > My Discord friends** shows a tick list of the people Jarvis has come
  across: people seen in the calls it watches, and people whose message notifications arrived
  while it was running, the most often seen first. Tick your friends. (Until it has seen anyone the
  box is a plain list of names.) What it remembers is only user id, name, last seen and how many
  times, in `state/discord-people.json` (git-ignored); never message text.
- or by voice while friends are in a call: "add everyone in Book as my Discord friends", "add Sam",
  "remove Sam", "who are my Discord friends";
- or type names or ids under `friends` in `config.toml`.

With nobody on the list, everyone in a watched call counts. No new sign-in is needed.
