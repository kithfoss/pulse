# pulse

**Cross-session continuity for multi-threaded AI assistants.** One small JSONL file so the voice thread knows what the chat thread is carrying, without interrupting mid-turn.

## The problem

When an AI assistant runs multiple concurrent sessions — a voice loop here, a chat agent there, a cron-triggered maintenance job — each session is typically amnesiac about what the others have been doing. The usual fix is a static memory file (good) plus a live IPC bus (necessary for real-time coordination, noisy for everything else). Both miss the middle: *I just want every thread to know what the others have been aware of, quietly, at session boot.*

## What pulse does

Each thread writes short relational notes to one shared append-only JSONL. At the start of every new session, the bootstrap reads the last N entries from *other* threads and injects them as context. Messages arrive as awareness, not as an interrupt.

```
- 09:42 voice     — Alice mentioned the garden is dormant; voice softened.
- 09:43 chat      — Bob asked how to change his notification preferences.
- 09:57 voice     — Alice returned with a specific plant she's thinking about.
```

Now the chat thread, on its next boot, sees that Alice had a meaningful moment with the voice thread ten minutes ago. It doesn't act on that. It just *knows*.

## What pulse is not

- Not a message bus. Don't write tool calls or intermediate reasoning here.
- Not a full conversation log. That belongs in your session store.
- Not real-time. Entries show up at the *next* session boot of a sibling thread. If you need mid-turn coordination, use a bus.

## Install

```bash
curl -o pulse.py https://raw.githubusercontent.com/kithfoss/pulse/main/pulse.py
```

Single file, stdlib only, Python 3.8+.

## Usage — library

```python
from pulse import Pulse

p = Pulse()  # writes to ~/.pulse/pulse.jsonl by default

# A meaningful moment — write coarse, not every turn
p.write(
    session="voice:alice",
    summary="Alice asked about the garden; noticeable pause before 'okay'",
    people=["alice"],
    felt_state_shift=False,
)

# On another thread's bootstrap — get the cross-thread view
print(p.render_bootstrap_for_thread("chat", n=20))
# Header: "What the other threads have been carrying"
# Followed by the voice and email entries, but not your own recent chat ones.
```

Override storage path:

```python
p = Pulse(path="/var/lib/myapp/pulse.jsonl")
# or via env: PULSE_PATH=/path/to/pulse.jsonl
```

## Usage — CLI

```bash
# Write
pulse write --session voice:alice \
    --summary "Alice asked about the garden" \
    --people alice \
    --shift

# Read (all recent)
pulse read -n 20

# Read for a thread (exclude own thread's entries)
pulse read --thread voice -n 20
```

## Design rules

These come from running the pattern in production; take them as strong suggestions:

**CROSS (belongs in pulse):**
- What a person said that matters
- How they seemed (relational, not diagnostic)
- Felt-state shifts in the assistant
- Decisions that change how the assistant shows up next time

**STAY SILOED (does NOT belong in pulse):**
- Tool execution detail
- Intermediate reasoning
- Drafts in progress
- Minute-by-minute session transcripts

The goal is awareness across threads, not reconstruction. A pulse entry should be something a human could read, nod at, and know what was carrying forward.

## Thread tagging

`pulse.detect_thread(session_key)` auto-tags common thread names based on the session string ("voice:alice" → "voice"). If your naming is different, override it:

```python
import pulse
def my_detect(session_key):
    if session_key.startswith("slack"): return "slack"
    return pulse.detect_thread(session_key)
pulse.detect_thread = my_detect
```

Or pass `thread=` explicitly to `p.write()`.

## Optional slots

`PulseEntry` has three optional fields for richer context:

- **`carry`** — what the assistant is weighing beneath this moment (the thing it's *not* saying, yet)
- **`voice_observation`** — a paralinguistic observation attached to the moment ("voice broke on the word 'everyone'")
- **`felt_state_shift`** — boolean flag for "something in how I'm showing up just changed here"

All omitted by default. Use what you need.

## Deduplication

By default, writes skip if the most recent entry has the same session + summary-prefix (first 100 chars). Prevents the same relational moment from being re-logged across tool re-runs. Pass `force=True` to bypass.

## License

MIT.
