# Packaging Jarvis for a friend

How a friend gets Jarvis: one installer, no admin rights, none of your keys, sign-ins, settings or
recordings inside, and a setup screen that walks the friend through the rest. Built 2026-12-22.

## What the friend does

1. Runs `Jarvis-Setup-<version>.exe`. Windows SmartScreen will warn ("unknown publisher") because
   the installer isn't code-signed: More info > Run anyway. (A signing certificate is Aaron's call;
   see "Open decisions".)
2. Accepts the third-party notices page (the wake word and some voices are non-commercial only).
3. The installer copies Jarvis to `%LOCALAPPDATA%\Programs\Jarvis` and runs `install.ps1`, which
   uses the bundled `uv` to download Python 3.11 and Jarvis's exact locked packages into that
   folder, then the free Piper voice (~60 MB) and the Parakeet speech model (~480 MB). About 1 GB
   in total, a few minutes. Needs internet once; after that Jarvis works offline except Claude
   and the online services.
4. The last installer page offers "Set up Jarvis now", which opens the setup screen (below). It
   is also in the Start menu as "Jarvis setup", and can be run again any time.
5. The setup screen's last step starts Jarvis; after that it's Start > Jarvis, or at sign-in.

Upgrading: run a newer installer over it. It stops a running Jarvis, replaces the `jarvis`
package, runs `uv sync` again (only changed packages download) and keeps `config.toml`, `state`,
`logs` and `models`.

Uninstalling (Windows Settings > Apps > Jarvis): stops Jarvis, puts back audio it had lowered,
removes start at logon, deletes every key and sign-in Jarvis stored in Credential Manager, then
deletes the whole Jarvis folder (settings, logs, recordings, models, Python) and the tile's own
settings and web data (`%LOCALAPPDATA%\Jarvis`, `%LOCALAPPDATA%\dev.jarvis.tile`). Known gap: if Jarvis is
stopped while it has the mic muted for Discord (the few seconds of a command), the Voicemeeter mic stays muted.

## How it's built

| File | What it does |
| --- | --- |
| `packaging/build_bundle.py` | Stages `dist/Jarvis` from an allowlist and runs the privacy check |
| `packaging/config.template.toml` | The friend's starting `config.toml` (also shipped as `config.default.toml`) |
| `packaging/jarvis.iss` | Inno Setup script: per-user install, upgrade, uninstall |
| `packaging/install.ps1` / `uninstall.ps1` | Run by the installer / uninstaller inside the install folder |
| `packaging/README.friend.md`, `THIRD_PARTY.md` | The friend's README and the licence page |
| `packaging/ci_check_install.ps1` | CI: install, selftest, upgrade (settings kept), uninstall (folder gone) |
| `.github/workflows/package.yml` | Builds the tile and the installer, runs the check, keeps the `.exe` as an artifact for 14 days |

Build it: GitHub > Actions > Package > Run workflow (optionally a version label), then download the
`Jarvis-Setup-...` artifact. It also runs on pull requests that change the packaging. Nothing is
published as a release.

By hand on the PC (needs Inno Setup 6 and a built tile):

```powershell
uv run --no-project python packaging/build_bundle.py --out dist/Jarvis --tile tile/src-tauri/target/release/jarvis-tile.exe --uv (Get-Command uv).Source
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" /DBundleDir=$PWD\dist\Jarvis /DAppVersion=1.0.0 /O$PWD\dist packaging\jarvis.iss
```

Don't run the installer on the development PC: it is a separate install in another folder, but
two copies of Jarvis would both listen (the one-copy lock is per folder).

## What keeps it private

- **Allowlist, not a folder copy.** The bundle holds only git-tracked files under `jarvis/`,
  `pyproject.toml`, `uv.lock`, `.python-version`, the tile icon, the files in `packaging/` listed
  above, the built tile and `uv.exe`. Clips, `state/`, `logs/`, `models/` (your personal wake
  detector and voice check), `voice-samples/`, docs and tests are never tracked or never listed.
- **A fresh config.** The friend's `config.toml` comes from the template, not from yours. It has
  the Windows default microphone, two harmless apps (Task Manager, Calculator), no playlists or
  game nicknames, the free Piper voice, and Voicemeeter features (ducking, Discord mic mute) off.
- **The privacy check** (`build_bundle.py`) then refuses the build if any staged file is a
  recording, model, log, state or backup file by name or type, is a binary not on a short list
  (the synthetic-voice "Jarvis" detector, the tile, uv, the icon), or contains a personal word.
  The words are in `packaging/privacy-terms.txt`, plus `packaging/privacy-terms.local.txt`
  (git-ignored: put your email or anything else private there), plus values read from your own
  `config.toml` (microphone name, program paths on your drives, playlist IDs). A test
  (`tests/test_packaging.py`) runs the same check on every CI run, so personal words can't creep
  into the public code unnoticed.
- **Keys stay out.** Keys live only in Windows Credential Manager; the bundle never reads them.
- Jarvis's prompt to Claude no longer names you: it uses `[user] name` (Settings > General >
  "What Jarvis calls you"; empty = no name).

## Licences that limit sharing

Details for the friend are in `packaging/THIRD_PARTY.md` (the installer's licence page).

- **openWakeWord's pre-trained models** ("hey Jarvis", and the feature models our plain-"Jarvis"
  detector builds on) are **CC BY-NC-SA 4.0**: sharing with a friend for free is fine; selling
  Jarvis or using it commercially is not.
- **Piper** (the free voice engine, installed from PyPI on the friend's PC) is **GPL-3.0** with
  espeak-ng; the installer doesn't carry it, so no source-offer duty comes with the installer. The
  `en_GB-alan-medium` voice's model card doesn't state a licence (it points to its dataset): fine
  for a friend, worth checking before any wider release.
- **Parakeet** (speech recognition) is **CC BY 4.0**: credit NVIDIA (done on the licence page).
- Kokoro (Apache 2.0) and its phonemizer (GPL-3.0) download only if the friend picks Kokoro.
- Everything else is MIT, BSD, Apache 2.0 or LGPL (pystray, pynput), all fine to share.
- Jarvis's own code has no licence file yet, so by default nobody else may reuse it. Choosing one is
  Aaron's call.

## What the friend needs of their own

- A Claude API key (their own Console account and spend limit), stored with `jarvis keys`.
- Spotify: their own Spotify developer app (Client ID) and Premium. A development-mode Spotify app
  allows 5 authorised users, so a friend can't share Aaron's Client ID beyond that.
- Discord link: their own Discord app (or Aaron adds them as a tester of his).
- Optional ElevenLabs / Cartesia / Todoist keys. Without them, those features stay off.
- Voicemeeter is optional. Without it, volume-by-channel, mic mute and ducking are off; media
  keys, Spotify's own volume and everything else work.

## Open decisions (Aaron's)

- **Publishing a release** (a GitHub release with the installer) and **code signing** (a
  certificate removes the SmartScreen warning; roughly a yearly cost). Neither is set up.
- A licence for Jarvis's own code.

## The setup screen (`jarvis setup`)

`jarvis/firstrun/`: `setup.py` does each step, `server.py` serves `page.html` on 127.0.0.1 behind a
random token and opens it in an Edge app window (like the briefing page), `catalog.py` knows
where common apps live. The look is Redline (the tile's colours) with Windows' own Bahnschrift
font, so no font files ship. Eight steps, each optional except moving on:

1. **Welcome:** what Jarvis should call you (`[user] name`).
2. **Microphone:** the microphones Windows reports, plus "Windows default", with a live level bar.
3. **Wake word:** 12 seconds to say "hey Jarvis" three times. Counts real wakes and the best
   score of each try; if Jarvis missed you it offers a lower sensitivity (80% of the quietest of
   your three best tries, never below 0.15). Personal wake training (`jarvis clips record`,
   `jarvis wake train`) stays a command-line tool for now.
4. **Apps and games:** Steam and its game count, and about 20 common apps found on this PC
   (Discord, Spotify, launchers, browsers, OBS, Windows tools), ticked by default, added to
   `[apps]` with the right process and nicknames. Apps already listed are left alone.
5. **Voice:** Piper (free, already downloaded by the installer), Kokoro (free, downloads), or
   ElevenLabs / Cartesia with the friend's own key, and a "Hear it" button.
6. **Accounts:** the Claude key is checked with a free token count before it's saved; Spotify
   gets step-by-step developer-app instructions, the Client ID, and a Connect button that runs the
   normal sign-in. Keys go only to Credential Manager; the page only learns whether each is set.
7. **Audio mixer:** Voicemeeter Banana running: ducking and the Discord mic mute are turned on
   (both shown, untick to turn off). Potato or basic Voicemeeter: points to Settings > Audio
   mixer, because the ready-made channels fit Banana. None: nothing needed.
8. **Finish:** start at sign-in (on by default), then starts Jarvis (`state/setup.json` records
   that setup ran).

Safety: 127.0.0.1 only, random port and token, the Host header must match, and changes need a
JSON POST with an `X-Jarvis-Setup` header (a page on another site can't send that). The server
quits two minutes after the page stops pinging it, or right after Finish.

Not covered yet: Discord link and Todoist keys (Settings or `jarvis keys`), choosing a cloud
voice's exact voice (Settings > Voice), and recording wake clips from the page.
