# Prompt for each build session

Start a new session in the project folder for each phase, choose Haiku with `/model`, and paste this. Change only the phase number.

```
Build Phase 2 of this project.

Read these first:
1. .claude/plans/recon_plan_v2.md: the status, the working rules and the section for this phase
2. .claude/specs/recon_spec_v2.md: the sections that phase lists. This is the source of truth.
3. The existing files you will change or call

Check that every earlier phase is ticked and that its tests pass. If not, stop and tell me.

Then build only this phase:
- Follow the working rules in the plan.
- Copy the code snippets, SQL and skill texts from the spec as written. They were tested or chosen to avoid known failures.
- Write the tests listed for the phase, then run the full pytest suite and fix the code until it passes. Never weaken or skip a test to get there.
- If the spec is unclear, contradicts the code, or a library behaves differently, stop and ask me.
- Ask me before running anything that uses my API key, and when I need to run SQL in pgAdmin.
- Do not commit, push or start the next phase.

When finished, update the status in the plan and tell me: what you built, the actual pytest result, anything you did differently from the spec, and what I need to do before the next phase.
```
