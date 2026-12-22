"""`jarvis briefing ...`: build, open, hear or try the briefing from the command line."""

from __future__ import annotations

from datetime import datetime

from ..config import Config


def run(cfg: Config, action: str, weekly: bool = False, style: str | None = None) -> int:
    from ..tools import Toolbox
    from .build import ISSUES_DIR
    from .page import open_window, render
    from .service import BriefingService

    if action == "sample":
        from .sample import sample_issue

        issue = sample_issue(datetime.now(), ISSUES_DIR.parent, "weekly" if weekly else "daily", style or cfg.briefing.style)
        out = ISSUES_DIR.parent / "sample.html"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(render(issue), encoding="utf-8")
        print(f"Sample page (made-up data): {out}")
        how = open_window(out.resolve().as_uri(), cfg.briefing.screen, wait=True)
        print(f"Opened in {'your browser' if how == 'browser' else f'its own window ({how})'}.")
        return 0
    service = BriefingService(cfg, Toolbox(cfg), serve=False)
    kind = "weekly" if weekly else None
    if action == "build":
        issue = service.current(kind=kind, rebuild=True)
        print(issue["spoken"])
        if issue["errors"]:
            print(f"\n(Couldn't reach: {', '.join(issue['errors'])}. Those sections are left out.)")
        print(f"\nSaved in {ISSUES_DIR}")
        return 0
    if action == "open":
        service.open_page(service.current(kind=kind), wait=True)
        return 0
    if action == "say":
        from ..speech import Speaker

        issue = service.current(kind=kind)
        print(issue["spoken"])
        return 0 if Speaker(cfg.replies).say(issue["spoken"]) else 1
    print("Unknown briefing action.")
    return 1
