# OnceBitten

**Undo what an AI agent got wrong, then turn the mistake into a rule it can't break.**

Built by Gitika Gangwar for SLAY HACKS 2026.

![A mistaken run with its dependent steps selected](docs/screenshots/2-dependencies.png)

## The problem

AI agents now change real records: they delete customers, cancel orders and issue refunds. When one gets it wrong, most of its work is usually fine and a few steps aren't. Restoring a backup throws away the good work, and everything people did since. Fixing it by hand means tracing what depended on what. And nothing stops the agent doing it again tomorrow.

## What OnceBitten does

1. **Records first.** Every change is written to a journal before it happens.
2. **Undoes precisely.** Pick a wrong step and it finds everything built on top of it. Unrelated work stays.
3. **Never overwrites people.** If a teammate changed the same value since, that step is left alone and you're told why.
4. **Holds what can't be undone.** Emails wait for a person.
5. **Learns.** It compares the steps you undid with the ones you kept, proposes a rule that separates them, and shows how that rule would have performed on past actions. You decide whether to add it.

## Try it

```bash
git clone https://github.com/282206/Oncebitten.git && cd Oncebitten
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
uvicorn backend.main:app --port 8000
```

Open http://localhost:8000, then:

1. Click **Clean up inactive customers**. The agent judges activity by logins, so it deletes three regulars who order by phone or in the shop.
2. Click **Find mistakes**, then **Undo 12 steps**.
3. Click **Add this rule**.
4. Click **Select every step** and undo the rest, so the shop is back to normal. Run the same task again: the four inactive customers go, and the three regulars wait for your approval.

To see a conflict, run **Discount the green teas**, change Himalayan green's price yourself, then click **Find mistakes**.

### Turning on the live agent

The two buttons run scripted agents with a planted mistake, so the demo is the same every time. To give an AI model your own tasks, set `GROQ_API_KEY` before starting (see `.env.example`). The same key turns on the AI reviewer behind **Find mistakes**. Without it, a small built-in check is used.

## How it works

```
agent (Groq model or script)
   │ tool call
   ▼
plan ──► rules ──► journal: intent ──► shop database ──► journal: commit
            │
            └─ held for a person
```

| Part | File | What it does |
|---|---|---|
| Tools | `backend/tools.py` | Each write tool returns a *plan*: rows before and after, rows it relied on, and facts at that moment. It never writes. |
| Engine | `backend/engine.py` | Runs plans, finds dependents, rehearses and performs undo, recovers from crashes. |
| Journal | `backend/journal.py` | Append-only events, each hashed with the one before it. |
| Rules | `backend/guards.py` | Learns and tests rules. |
| Reviewer | `backend/reviewer.py` | Asks the model which steps look wrong. It can only suggest. |
| Agent | `backend/agent.py` | Tool-calling loop, plus the scripted runs. |

**Dependencies.** Step B depends on step A if B read or changed a row that A changed. Undo follows those links forward.

**Undo.** The whole undo is first rehearsed in a transaction that gets rolled back, so the preview is the real result. Updates are reversed field by field. Refunds are voided rather than erased. An undo is itself a journaled step, so it can be reversed too.

**Crash safety.** The journal and the shop are separate databases, as they would be in real life, so they can't share a transaction. On restart, any intent without a commit is compared with the actual rows and marked as done, not done, or in need of a manual check.

**Learning.** This is a one-level decision tree. For each numeric fact shared by the undone and kept steps, it scores every split by balanced accuracy and breaks ties by the widest gap. It needs at least one kept step of the same kind, and it proposes nothing if the best split is weak.

## Where AI is used, and where it isn't

AI decides what the agent does and points out likely mistakes. It never performs an undo, judges conflicts or enforces a rule. Those are ordinary, tested code, because the safety net shouldn't be able to make things up.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

The tests cover dependency chains, conflicts with people's edits, redo, crashes at two points, tampering, rule learning, the model loop (with a simulated model) and separation between visitors.

## Limits

- The shop, its customers and its emails are simulated. Connecting a real service means writing its tools in the same plan format.
- Steps you don't undo count as correct when learning, so review a run before trusting its rule.
- Rules use one fact and a handful of examples. Treat the past performance shown as a sanity check, not a guarantee.
- The hash chain reveals edits to past entries. It can't stop someone with full access from rebuilding the whole chain or cutting off its end.
- Each visitor's shop is temporary and disappears when the server restarts or after 12 idle hours.

## Related work

Undoing agent actions isn't a new idea. [Rubrik Agent Rewind](https://www.rubrik.com/insights/ai-issues-take-control-with-rubrik-agent-rewind) offers it to enterprises, and IBM Research has written about [undo-and-retry for cloud agents](https://researcher.draco.res.ibm.com/blog/undo-agent-for-cloud). OnceBitten focuses on what happens next: turning a correction into a tested rule.

## Credits

Typeface: Schibsted Grotesk, SIL Open Font License (`frontend/fonts/OFL.txt`).
