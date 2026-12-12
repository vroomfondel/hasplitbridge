# AGENTS.md

Security-critical MQTT bridge between a main Home Assistant instance and per-user satellite instances (CLI
`hasplitbridge`). Code, docs and commit messages are in English.

## Commit messages

Format:

```
<summary>

- <change 1>
- <change 2>
```

Rules:

- Subject: just the summary, no type or scope prefix (no `feat:`, `fix:`, `docs:`, no `feat(<area>):`), no trailing
  period, at most 72 characters.
- Summary in English, imperative mood, capitalized: `Add`, `Update`, `Remove`, `Fix`, `Bump`.
- One blank line, then a bullet list (`- `), one bullet per logical change, each starting with a capitalized imperative
  verb and ending with a period.
- Put file names, modules, classes, functions, config keys and env vars in backticks: `hasplitbridge/acl.py`,
  `satellite-yaml`, `HASPLITBRIDGE_HA_TOKEN`.
- A version bump is its own bullet: `- Bump version to X.Y.Z.`
- Describe what the diff changes. Do not invent motivation, test results or deployment state.
- No emojis, no em dashes, no `Co-Authored-By` or other trailers, no closing remarks.
- Never copy secret values (tokens, passwords, private keys) or personal data (names, addresses, IPs, hostnames) from
  the diff into the message; name the variable or file instead.
- Output only the commit message, without a code fence.

Example:

```
Harden configuration and runtime after security review

- Reject unknown keys in the configuration model.
- Refuse to start when the ACL allows wildcard writes.
- Document the hardening rules in the README.
```

## Code

- Code comments: one line, only for constraints (what breaks, which version, which upstream bug), no em dashes.
- Ruff format and ruff check, mypy strict (`make prepare` or `make commit-checks` before committing).
- Markdown tables are column-aligned.
- Never put real credentials in this repo; secrets live in untracked `*.local.*` files (`repo_scripts/include.local.sh`,
  `.env`), which are never committed or printed.
