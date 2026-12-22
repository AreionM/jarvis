# Interrupting Jarvis while he talks (barge-in)

Ways to cut a spoken reply short, all at once:

| How | What happens |
| --- | --- |
| Say "stop" (also "shut up", "enough", "that's enough", "quiet", "hush", "cancel", "never mind") | He stops and says nothing more. Needs Parakeet (the fast recognizer). |
| Say "Jarvis" and a new command | He stops, the command is recorded and run as usual. "Jarvis, stop" just silences him: it does not pause the music. |
| Hotkey `[hotkeys] stop_talking` (Ctrl+Alt+S), tray "Stop talking", the tile's `stop_talking` request | Same silence, no microphone needed (works with speakers that feed back into the mic). |

When he is silent, "stop" keeps its old meaning (pause the music), and "stop talking" still means quiet mode.

## How it works

`jarvis/bargein.py`. While a reply plays, the voice loop is busy, so a side thread reads the mic until the reply ends:

- the wake word detector runs as usual (switched off for a line that contains "Jarvis" itself);
- every `check_every_s` while the mic hears speech, the last 1.4 s go to Parakeet (about 0.16 s). The text must **end** with a stop phrase, and the phrase must not be a word in his own reply ("the bus stop");
- the frames after a "Jarvis" go back to the mic (`MicStream.unread`) so the command recorder hears what you said next.

`Speaker.stop()` aborts the playing stream, ends a download in progress and keeps a cut-off reply out of the voice cache. A cut-off answer does not open a follow-up window.

## Settings

`[bargein] enabled | stop_words | wake | check_every_s` (also on the Settings page, "Follow-ups"). Aaron prefers a false stop to being ignored, so the matching is loose.

## To check on the PC

1. Ask a long question ("tell me about Helldivers 2") and say "stop" mid-answer, then "Jarvis, stop", then "Jarvis, what time is it".
2. Do it on speakers and on headphones. If he cuts himself off on speakers, turn off `stop_words`, or lower his volume.
3. The log shows `Interrupted by ...` and the console `(stopped: heard ...)`. Normal commands are unchanged: the side thread only runs while he speaks.
