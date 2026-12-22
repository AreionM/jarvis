# Jarvis

A voice assistant for your Windows PC. Say "hey Jarvis" and a command in normal words: start a
Steam game, play music on Spotify, open an app, change the volume, set a reminder, ask a quick
question. The listening happens on your PC; only commands that need thinking go to Claude.

## What you need

- Windows 10 or 11 and a microphone.
- Internet during install (about 1 GB of downloads: Python, Jarvis's parts, the speech model and
  the free voice).
- A Claude API key from your own Claude Console account (console.anthropic.com), for commands
  that aren't simple fixed phrases. A command costs a small fraction of a cent. Set a spend limit
  in the Console. Without a key, the fixed phrases (volume, pause, skip, open an app) still work.
- Optional: Spotify Premium (with your own free Spotify developer app), Steam, Voicemeeter Banana,
  an ElevenLabs or Cartesia key for an online voice. Anything you skip simply stays off.

## Setting it up

At the end of the install, "Set up Jarvis now" opens the setup screen: your name, microphone, a
quick wake-word test, the apps Jarvis may open, a voice, and your accounts. You can run it again
any time from the Start menu ("Jarvis setup").

## Using it

- Start it from the Start menu ("Jarvis"). The tile appears; the tray icon is there too.
- Say "hey Jarvis" (or just "Jarvis"), wait for the chime, and give a command.
- Ctrl+Alt+M stops and starts listening. Ctrl+Alt+J starts a command without the wake word.
  Ctrl+Alt+T shows or hides the tile.
- Right-click the tile > Settings to change anything (search with Ctrl+F).

## Privacy

- Your keys and sign-ins are kept in Windows Credential Manager, never in files.
- Commands are logged on your PC only, in the Jarvis folder's `logs` folder.
- Uninstalling (Windows Settings > Apps) removes the Jarvis folder with your settings, logs and
  recordings, and deletes the keys Jarvis saved.

## If something doesn't work

Open PowerShell in the Jarvis folder (`%LOCALAPPDATA%\Programs\Jarvis`) and run
`.venv\Scripts\python -m jarvis selftest`: it checks the microphone, models, keys and apps and
says what to fix. To repair the install, run the installer again.
