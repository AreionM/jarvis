# Routines

One phrase, several actions. Add a `[routines]` section to `config.toml`:

```toml
[routines]
"game time" = [
  { tool = "open_app", name = "discord" },
  { tool = "launch_game", name = "Helldivers 2" },
]
"goodnight" = [
  { tool = "music_volume", mode = "level", amount = 20 },
  { tool = "sleep_timer", action = "set", minutes = 20 },
  { tool = "pc", action = "shutdown" },
]
```

Say "game time", "run game time", "start game time mode". Steps use the same tools Claude has
(names and arguments in `jarvis/tools/__init__.py`, `definitions()`). They run in order, with no
Claude call, so a routine is fast and works offline. A step that needs a spoken yes (shutdown,
restart, closing an app, quitting a game) stops the routine there and asks, so put it last.
A routine name wins over a built-in phrase. Typos in a routine are reported when Jarvis starts.
