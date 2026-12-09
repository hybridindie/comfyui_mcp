---
type: index
title: "For developers"
description: "Run comfyui-mcp-secure for yourself or others: install, configure policy and targets, connect clients, and operate it with an audit trail."
created: 2026-12-09
updated: 2026-12-09
---

# For developers

**You run ComfyUI — for yourself, a team, or a product.** This track covers
the server: installation, configuration, policy, transports, and the audit
trail.

If you only want to make images, the [creator track](./for-creators.md) is
shorter and skips all of this. You do not need to read the reference or
architecture pages to use the server with an agent.

## Start here

1. **[Install the server](./getting-started-install.md)** — PyPI, source, or
   Docker.
2. **[Configure it](./getting-started-configure.md)** — point it at ComfyUI,
   choose audit or enforce mode, and (optionally) define profiles and targets.
3. **[Add it to your MCP client](./getting-started-clients.md)** — OpenCode,
   Claude Code/Desktop, Cursor, or any MCP host; stdio or authenticated HTTP.
4. **[Hold a first session](./getting-started-first-session.md)** — generate
   an image end to end (shared with the creator track) and watch the audit
   record appear.

Prerequisites: a reachable ComfyUI (local or remote), Python 3.12+ if
installing from source, and no Node.js unless you are building these docs.

## What you are operating

The server is a gatekeeper, not a passthrough. Every call crosses the same
pipeline, and the controls live in the server process where a client cannot
disable them.

| Layer | What it does | Read |
|---|---|---|
| Middleware | Rate limit + entry audit on **every** tool call | [Security model](./security-model.md) |
| Inspector | Parses the workflow: dangerous nodes, suspicious inputs, subgraphs, replacements | [Enforce mode](./security-enforce-mode.md) |
| Policy profiles | Allow / deny / require-approval, evaluated before `/prompt` | [Enforce mode § Policy profiles](./security-enforce-mode.md#policy-profiles-are-the-operator-gate) |
| Approval gate | A require-approval decision pauses for a human; denial or expiry fails closed | [Enforce mode](./security-enforce-mode.md) |
| Targets | Several ComfyUI instances, each with its own URL, auth, and policy profile | [Configuration](./reference-config.md) |
| Transport auth | Static bearer tokens, per-identity rate buckets, non-loopback bind guard | [Production](./guides-production.md) |
| Audit | Structured JSONL, redacted, hash-chained, verifiable | [Audit log](./security-audit-log.md) |

## Choose the shape

| If you … | Start with |
|---|---|
| Run ComfyUI on your own machine and want visibility | Audit mode (the default); read the warnings |
| Share ComfyUI with a team or expose it over HTTP | Enforce mode + an `allowed_nodes` list + transport auth; [production guide](./guides-production.md) |
| Front several GPUs or tenants' instances | Named `targets` with per-target profiles; [configuration](./reference-config.md) |
| Embed the server in a product | MIT license; pin the tool surface with `tools.profile: "core"` if context matters |
| Need to prove what ran | Hash-chained audit + `scripts/verify_audit.py`; [audit log](./security-audit-log.md) |

## Why not the official server?

Comfy's official local [`comfy-mcp`](https://github.com/Comfy-Org/comfy-mcp)
is the right default for a trusted single-user workstation: it wraps
`comfy-cli`, owns lifecycle and partner models, and asks for consent at call
time. This server exists for the cases that need more than a prompt: an
operator policy evaluated before submission, a tamper-evident audit trail,
remote HTTP transport, and multiple named targets.

The full, current comparison — including where the official server is the
better pick — is [Why this server](./why-this-server.md).

## Operate it

- **[Which interface?](./guides-which-tool.md)** — MCP vs the CLI vs the
  official server vs the UI.
- **[Run securely in production](./guides-production.md)** — enforce mode,
  allowlists, reverse proxy, audit hygiene.
- **[Docker deployment](./guides-docker.md)** — the GHCR image, config
  mounting, compose.
- **[Architecture](./architecture/index.md)** — the middleware stack, client,
  target router, workflow pipeline.
- **[Reference](./reference.md)** — every tool, resource, config field, env
  var, and error.
- **[Errors & recovery](./reference-errors.md)** — start with
  `comfyui-mcp-doctor`.

## Contributing

The repo is the source of truth for the surface and the rules:
[`AGENTS.md`](https://github.com/hybridindie/comfyui_mcp/blob/main/AGENTS.md),
[`.claude/rules/`](https://github.com/hybridindie/comfyui_mcp/tree/main/.claude/rules),
and the [changelog](./changelog.md). Issues and PRs are welcome; the docs are
in `docs/site/` and build with `npm run build`.
