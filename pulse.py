"""pulse — cross-session continuity via a shared append-only JSONL log.

Problem: when an AI assistant runs with multiple concurrent sessions (a voice
thread, a chat thread, a cron thread), each session is typically amnesiac
about what the others have been doing. At best they share a static memory
file; at worst they step on each other.

`pulse` gives every thread a small shared log to announce what it's aware of,
tagged by thread. At the start of each session, the bootstrap reads the
N most-recent entries from OTHER threads — so the chat thread sees what the
voice thread said five minutes ago without interrupting it mid-turn.

This is not IPC. It is not a message bus. It is intentionally coarse:
append-only, human-readable, one line per meaningful moment. Not every turn.

## Design rules

- **CROSS** (belongs in pulse): anything relational — what a person said, how
  they seemed, felt-state shifts, decisions that change how the assistant
  shows up.
- **STAY SILOED** (does NOT belong in pulse): tool execution detail,
  intermediate reasoning, technical scaffolding, in-progress drafts. The
  goal is awareness across threads, not reconstructing every action.

## Read/write frequency

- **Write**: one entry per meaningful relational moment. Coarse on purpose.
- **Read**: at session bootstrap, last N entries (default 20), optionally
  filtered to exclude the current thread.

## Minimal use

```python
from pulse import Pulse

p = Pulse()
p.write(
    session="voice:alice",
    summary="Alice asked about the garden; noticeable pause before 'okay'",
    people=["alice"],
    felt_state_shift=False,
)

# On another thread's bootstrap:
for entry in p.read_recent(n=20):
    if entry.thread != "voice":
        print(f"{entry.ts[:16]} [{entry.thread}] {entry.summary}")
```

See README.md for `render_for_bootstrap()`, `render_bootstrap_for_thread()`
(thread-aware exclusion), and the `detect_thread()` helper.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, asdict, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Optional

# Default path — override via PULSE_PATH env var, or pass path= to Pulse().
_DEFAULT_PATH = Path(
    os.environ.get("PULSE_PATH", str(Path.home() / ".pulse" / "pulse.jsonl"))
)


def _now() -> datetime:
    return datetime.now(timezone.utc).astimezone()


@dataclass
class PulseEntry:
    ts: str
    session: str
    summary: str
    people: list[str] = field(default_factory=list)
    felt_state_shift: bool = False
    carry: Optional[str] = None
    voice_observation: Optional[str] = None
    thread: Optional[str] = None

    def to_line(self) -> str:
        d = asdict(self)
        d = {k: v for k, v in d.items() if v is not None}
        return json.dumps(d, ensure_ascii=False)

    @classmethod
    def from_line(cls, line: str) -> "PulseEntry":
        d = json.loads(line)
        return cls(
            ts=d["ts"],
            session=d["session"],
            summary=d["summary"],
            people=d.get("people", []),
            felt_state_shift=d.get("felt_state_shift", False),
            carry=d.get("carry"),
            voice_observation=d.get("voice_observation"),
            thread=d.get("thread"),
        )


def detect_thread(session_key: str) -> str:
    """Map a session key to a thread name.

    Defaults: if "voice:alice" → "voice". Looks for common thread prefixes.
    Override this function in your own code if your session naming differs.
    """
    k = (session_key or "").lower()
    for name in ("voice", "chat", "webchat", "telegram", "email", "collab",
                 "cron", "subagent"):
        if name in k:
            return name
    return k.split(":", 1)[0] if ":" in k else k


class Pulse:
    """Append-only JSONL store for cross-session continuity."""

    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path) if path else _DEFAULT_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def write(
        self,
        session: str,
        summary: str,
        people: Optional[Iterable[str]] = None,
        felt_state_shift: bool = False,
        carry: Optional[str] = None,
        voice_observation: Optional[str] = None,
        thread: Optional[str] = None,
        force: bool = False,
    ) -> Optional[PulseEntry]:
        """Append one entry. Returns the entry on success, None if deduplicated.

        Dedup: if force=False, skip when the most recent entry has the same
        session + summary-prefix (first 100 chars). Prevents re-writing the
        same relational moment across re-runs.
        """
        entry = PulseEntry(
            ts=_now().isoformat(timespec="seconds"),
            session=session,
            summary=summary,
            people=sorted(set(p.lower() for p in (people or []))),
            felt_state_shift=felt_state_shift,
            carry=carry,
            voice_observation=voice_observation,
            thread=thread or detect_thread(session),
        )
        if not force:
            recent = self.read_recent(n=1)
            if recent and recent[0].session == entry.session:
                if recent[0].summary[:100].lower() == entry.summary[:100].lower():
                    return None
        with self.path.open("a", encoding="utf-8") as f:
            f.write(entry.to_line() + "\n")
        return entry

    def read_recent(self, n: int = 20) -> list[PulseEntry]:
        """Return up to n most-recent entries (newest last)."""
        if not self.path.exists():
            return []
        lines = self.path.read_text(encoding="utf-8").splitlines()
        entries = []
        for line in lines[-n * 2:]:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(PulseEntry.from_line(line))
            except Exception:
                continue
        return entries[-n:]

    def read_for_thread(self, thread: str, n: int = 20) -> list[PulseEntry]:
        """Entries from threads OTHER than this one (so a thread doesn't see its own noise)."""
        all_recent = self.read_recent(n=n * 3)
        filtered = [e for e in all_recent if (e.thread or "") != thread]
        return filtered[-n:]

    def render_for_bootstrap(self, n: int = 20, max_chars: int = 2000) -> str:
        entries = self.read_recent(n=n)
        return _render(entries, max_chars)

    def render_bootstrap_for_thread(
        self, thread: str, n: int = 20, max_chars: int = 2000
    ) -> str:
        entries = self.read_for_thread(thread, n=n)
        if not entries:
            return ""
        header = (
            "## What the other threads have been carrying\n"
            "_(recent entries from threads other than the current one)_\n"
        )
        return header + _render(entries, max_chars, include_header=False)


def _render(entries, max_chars, include_header=True):
    if not entries:
        return ""
    lines = []
    if include_header:
        lines.append("## Recent pulse")
        lines.append("_What all of me has been aware of across threads._\n")
    used = 0
    for e in entries:
        hhmm = e.ts[11:16] if len(e.ts) >= 16 else "??:??"
        thread_label = (e.thread or e.session.split(":", 1)[0])[:14]
        people = f" ({', '.join(e.people)})" if e.people else ""
        markers = ""
        if e.felt_state_shift:
            markers += " [shift]"
        if e.carry:
            markers += " [carry]"
        if e.voice_observation:
            markers += " [voice]"
        line = f"- `{hhmm}` **{thread_label}** — {e.summary}{people}{markers}"
        if used + len(line) > max_chars:
            lines.append(f"- _(truncated after {len(lines) - 1} entries)_")
            break
        lines.append(line)
        used += len(line) + 1
    return "\n".join(lines)


def _cli() -> int:
    import argparse
    ap = argparse.ArgumentParser(
        prog="pulse",
        description="Cross-session continuity via a shared append-only JSONL log.",
    )
    ap.add_argument("--path", help=f"pulse file (default {_DEFAULT_PATH})")
    sub = ap.add_subparsers(dest="cmd", required=True)

    pw = sub.add_parser("write", help="append a pulse entry")
    pw.add_argument("--session", required=True)
    pw.add_argument("--summary", required=True)
    pw.add_argument("--people", nargs="*", default=[])
    pw.add_argument("--shift", action="store_true")
    pw.add_argument("--carry")
    pw.add_argument("--thread")
    pw.add_argument("--force", action="store_true")

    pr = sub.add_parser("read", help="print recent entries")
    pr.add_argument("-n", type=int, default=20)
    pr.add_argument("--thread", help="exclude entries from this thread")

    args = ap.parse_args()
    p = Pulse(path=Path(args.path) if args.path else None)

    if args.cmd == "write":
        entry = p.write(
            session=args.session, summary=args.summary, people=args.people,
            felt_state_shift=args.shift, carry=args.carry,
            thread=args.thread, force=args.force,
        )
        print(entry.to_line() if entry else "(deduplicated)")
        return 0

    if args.cmd == "read":
        if args.thread:
            print(p.render_bootstrap_for_thread(args.thread, n=args.n))
        else:
            print(p.render_for_bootstrap(n=args.n))
        return 0

    return 2


if __name__ == "__main__":
    import sys
    sys.exit(_cli())
