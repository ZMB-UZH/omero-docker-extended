# Claude Code instructions

Read [AGENTS.md](AGENTS.md) before work; it is the mandatory shared policy.
Do not load other adapters or repeat their policy. Read task contracts only at
the triggers in AGENTS. Choose tools to fit the task. The .agents/skills/
helpers are optional; no tool receipt is required. Verify against primary
evidence. Safety and verification are unchanged; no separate agent session
or implicit Codex Security scan.

Use path-specific rules only for touched files. The catalog at
`docs/reference/ai-agent-skills.md` is for discovery, not a startup reading list.

Existing `.claude/settings.json` hooks remain in force; they do not replace
verification or authorize mutations.
