# Packaging Jarvis for a friend

How a friend gets Jarvis: one installer, no admin rights, none of your keys, sign-ins, settings or
recordings inside. Built 2026-12-22; the first-run setup screen is the next step (see the end).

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
4. Starts Jarvis from the Start menu. Until the setup screen exists, keys go in with
   `.venv\Scripts\python -m jarvis keys` from the Jarvis folder.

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

## Next: first-run setup

A setup screen in the tile's look, opened by the installer and from the Start menu: name,
microphone (with a level meter), games and apps found on the PC, voice (with a preview), accounts
(Claude key, Spotify, optional voices), Voicemeeter if present, and a short wake-word test that
suggests a sensitivity and offers recording a few clips if Jarvis misses the friend's voice.
