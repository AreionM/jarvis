# Tile end-to-end checks

`layouts.py` drives the real Windows build of the tile with real mouse and keyboard input
(`SendInput`) and the page over the DevTools protocol. See `QA.md` for what is checked and why.

```
cd tile; npm ci; npm --prefix ui ci; npm run tauri build -- --no-bundle   # build the exe
uv run python tile/e2e/layouts.py            # all cases; Jarvis must be stopped
uv run python tile/e2e/layouts.py --only menu,drag
```

- Jarvis must not be running. The tile starts on its own against the real link code
  (`jarvis/tilebus.py`) with nothing behind it: no microphone, no audio, no Spotify.
- Remote debugging (`WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`) is switched on for this run only, by the script.
  It is never on in the shipped app.
- Your `%LOCALAPPDATA%\Jarvis\tile-settings.json` is backed up and restored.
- Results and screenshots go to `logs/tile-e2e/` (git-ignored): `results.json`, `summary.md`, PNGs.
- The mouse and keyboard are really used: don't touch them while it runs (about 4 minutes).
- Not covered (marked MANUAL in `QA.md`): a second monitor, other DPI settings, Windows 10, exclusive
  full-screen games, sleep/resume, explorer restart.
