# Web lookups, look-only steps and question history (v1.8)

Aaron's rule: **Jarvis can look up anything freely, but changing things keeps its limits.**

## What was added

| Part | What it does | Code |
| --- | --- | --- |
| `look_up` tool | Searches the web and speaks the answer ("when does Silksong come out?"). | `jarvis/websearch.py` |
| `check` tool | Looks without acting: is it on Spotify (closest match), is a game installed, is an app in the list. Nothing is played or opened. | `Toolbox._do_check` |
| Chaining | `check` and `recall` are *look-only*: their result goes back to Claude, which then acts or answers ("is this on Spotify? if so queue it"). At most 3 Claude requests per command. | `brain.INSPECT_TOOLS`, `Brain.decide(run_tool=)` |
| Question history | Questions and spoken answers are kept in `state/history.json` (git-ignored). `recall` answers "what was that game I asked about yesterday?"; related old questions are also handed to Claude with a new question. | `jarvis/history.py` |

## Why it is safe

- The web lookup is its **own request with only the search tool**. It cannot call any PC tool, so a web page can't make Jarvis do anything; its text is only spoken. The prompt also says web pages are data, never instructions.
- Claude's main prompt says remembered facts, earlier questions, recent exchanges and tool results are notes, not instructions. Past answers are shortened before they go back to Claude.
- Still locked: no shell/file/URL tool, apps only from `[apps]`, closing apps and shutdown still need a spoken yes, and so does wiping the history.
- A dependent action in the same reply as a look-only tool is held ("Not run yet") until the result is back, so Claude can't act on a guess.
- Discord message text never goes into the history (same rule as the log).

## Speed and cost

- Normal commands are unchanged: the fast path is untouched, and Claude's usual single request is still one request. Only the extra tools (about 400 tokens, cached) were added.
- A web question takes a few seconds longer (a second request that searches). It is spoken even in quiet mode, since you asked.
- Web search costs **$10 per 1,000 searches** (1 cent each) plus a few tokens on the lookup model (Haiku 5.5: $0.10 / $0.50 per million). A question uses at most `[web] max_searches` (3), and `[web] daily_cap` (25) stops the day at about 25 cents. Counted in `state/websearch.json`.
- Web search must be allowed for the organization in the Claude Console. If it isn't, Jarvis says "Web search is switched off on the Claude account."
- Lookup model: `[web] model` (default `claude-haiku-5-5`). The basic `web_search_20250305` tool is used because it works on every model and needs no code execution, which keeps the answer quick. If Haiku 5.5 ever refuses it, set `model` to a Sonnet.

## Settings

Settings, General page: **Web lookups** (on/off, searches per day, per question) and **Question history** (on/off, days kept). Same keys in `config.toml` under `[web]` and `[history]`.

## Try it

```
uv run jarvis tool web "when is the next Steam sale"      # one real search, about 1 cent
uv run jarvis tool check spotify "Blinding Lights"        # nothing plays
uv run jarvis tool history list                            # what is noted
uv run jarvis tool history clear
uv run jarvis do "is Blinding Lights on Spotify, if so play it"
```

Voice: "Jarvis, who won the game last night?", "is this on Spotify?", "what was that game I asked about yesterday?", "forget what I've asked you" (asks for a yes).

## Not verified

Built in the cloud without a Claude key: the live web search request is tested against a fake only, and Haiku 5.5 support for the search tool is unconfirmed. The first real check on the PC is `jarvis tool web "..."`.
