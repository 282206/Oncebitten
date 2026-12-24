# Devpost submission

Replace anything in [brackets].

**Project name:** OnceBitten

**Tagline:** Undo what an AI agent got wrong, then turn the mistake into a rule it can't break.

**Built with:** python, fastapi, sqlite, groq, javascript, html, css, docker, render

**Try it out:** [Render link], [GitHub link]

## Inspiration
AI agents have moved from answering questions to changing real records. When one makes a mistake, most of its work is usually right and a few steps are badly wrong. A backup throws away the good with the bad, and nothing stops the same mistake next week. I'd been building a small database engine, and databases have handled a version of this problem for decades with write-ahead logs and rollback. I wanted to see how far those ideas could go for agents.

## What it does
OnceBitten sits between an AI agent and the systems it changes. The demo is a small tea shop.

An agent is asked to remove inactive customers. It judges activity by logins, so it also deletes three regulars who order by phone or in the shop, cancelling and refunding their open orders on the way. In OnceBitten you:

1. **Find the mistake.** A reviewer flags steps that don't fit the facts.
2. **Undo only that.** Pick a step and it brings along everything that depended on it. Correct work stays.
3. **Teach it.** It compares what you undid with what you kept and proposes a rule: "Ask me before you cancel an order, delete a customer or issue a refund when days since the customer's last order is under 259." It also shows how that rule would have done on past actions: in this demo, 9 of 9 mistaken steps stopped and 0 of 4 good ones.
4. **Run it again.** The inactive customers are removed. The regulars wait for your approval.

Emails can't be unsent, so they always wait for a person. If a teammate has edited the same value since, OnceBitten leaves it alone and says why.

## How I built it
The backend is Python and FastAPI, with two SQLite databases: one for the shop and one for the journal. Every tool returns a plan instead of writing directly. The engine checks the plan against the rules, journals the intent, applies it, then journals the commit. The interface is plain JavaScript.

The agent uses tool calling on Groq, and a second model call reviews its work. Rules are learned with a one-level decision tree, which is small enough to explain in a sentence.

## Responsible AI
AI chooses actions and suggests what looks wrong. It never performs the undo, judges conflicts or enforces rules. Those are ordinary, tested code. A person approves every rule and every irreversible action, and each visitor gets a separate shop with invented data.

## Challenges
- **Crashes.** The journal and the shop can't share a transaction, so a crash can land between them. On restart, OnceBitten compares the unfinished step with the actual rows to work out what happened.
- **Dependencies.** If one step can't be undone, the steps beneath it must stay too, or the data stops making sense.
- **Learning from few examples.** Several rules can fit a handful of steps. I choose the one with the widest gap between good and bad, and show its results so a person can judge.

## Accomplishments
The preview isn't an estimate: it performs the undo in a transaction and rolls it back. The automated tests include crashes at two points and tampering with the journal.

## What I learned
[Write two or three sentences of your own here. Judges can tell.]

## What's next
Connecting real services, rules that combine two facts, and packaging the engine so other agent builders can use it.

## Notes for judges
The two buttons run **scripted** agents with a planted mistake, so the demo is repeatable. The text box runs a live AI model. Undoing agent actions exists elsewhere, including in Rubrik's Agent Rewind. The focus here is learning a tested rule from the correction. [Describe how you used AI coding tools.]
