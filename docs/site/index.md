---
layout: home

hero:
  name: 'comfyui-mcp-secure'
  text: 'Drive ComfyUI from an AI agent — securely'
  tagline: 'A security-first MCP server for ComfyUI, for creators who want images and operators who need policy, audit, and remote access.'
  actions:
    - theme: brand
      text: I make images
      link: ./for-creators
    - theme: alt
      text: I run the server
      link: ./for-developers
    - theme: alt
      text: Why this server
      link: ./why-this-server

features:
  - title: Security is the product, not a flag
    details: Every workflow submission goes through the inspector. File operations pass through a path sanitizer. Every tool call is rate-limited and audit-logged. Dangerous ComfyUI endpoints are never proxied — enforced by tests, not convention.
  - title: Policy, not just prompts
    details: Operator profiles decide allow / deny / require-approval before /prompt, and a human approval gate fails closed. The official server asks the user; this one enforces what the operator defined.
  - title: Two security modes
    details: Audit mode logs dangerous-node warnings and lets work proceed. Enforce mode hard-blocks nodes outside a non-empty allowlist, and asks the user to confirm (MCP elicitation) before submitting flagged workflows.
  - title: 63 tools, a real surface
    details: Generation, workflow authoring, job management, discovery, file operations, model search/download, and custom-node management — all typed with structured returns, not loose strings.
  - title: Remote-ready
    details: Streamable HTTP with bearer auth, plus named targets — each ComfyUI instance gets its own URL, credentials, and policy profile, selected per MCP session.
  - title: A creator track, with skills
    details: Plain-language guides for generating, editing, batching, and fetching media; installable skills teach the assistant the flows, the parameter judgment, and the security-review sequence.
---

## Choose your path

| I want to … | Start here |
|---|---|
| **Make images** — generate, edit, batch, fetch video/audio | **[For creators](./for-creators.md)** — set up with an AI agent in one prompt, then work in plain language |
| **Run the server** — install, policy, targets, audit, HTTP | **[For developers](./for-developers.md)** — install → configure → connect → operate |

The tracks share the same tools but not the same reading list. Creators do not
need the reference, architecture, or security pages. Operators do not need the
creator guides, though the generation tools are the same.

## Why this server?

Comfy's official local [`comfy-mcp`](https://github.com/Comfy-Org/comfy-mcp) is
the right default for a trusted single-user workstation. This server is for the
cases where "please be careful" is not enough:

- **Operator policy** — named profiles allow, deny, or require approval before
  `POST /prompt`, rather than relying on a per-call prompt.
- **Tamper-evident audit** — structured JSONL, hash-chained, with a verifier —
  not a debug log.
- **Remote by design** — Streamable HTTP with auth, and named targets with
  per-target credentials and policy.
- **MIT licensed** — embeddable without AGPL-or-commercial terms.

The official server remains the better pick for lifecycle management, the
template gallery, partner models, and a single local install.
[Why this server](./why-this-server.md) has the current comparison, the
decision guide, and the "run both" pattern.

## The path an image takes

Every generation crosses three hops — each one inspected, sanitized, and logged:

```mermaid
flowchart LR
    AI["AI client (OpenCode / Claude / any MCP host)"]
    SRV["MCP server (FastMCP 4)\ninspector · policy · sanitizer · limiter · audit"]
    CS[("ComfyUI server\nREST + WebSocket")]
    AI -->|"stdio or Streamable HTTP (MCP)"| SRV
    SRV -->|"httpx, path- and node-vetted"| CS
    CS -.->|"progress events"| SRV
    SRV -.->|"typed results + warnings"| AI
```

The server is a gatekeeper, not a proxy: it understands the workflow JSON it
forwards, evaluates the operator's policy, warns on dangerous nodes, and
refuses endpoints it does not trust.

## The security surface in one example

Submit a workflow containing a code-execution node:

```text
> comfyui_validate_workflow(workflow='{"nodes": {"5": {"class_type": "ExecutePython", ...}}}')

{ "valid": true, "errors": [],
  "warnings": [{ "type": "dangerous_node",
                 "node": "5", "class_type": "ExecutePython",
                 "reason": "code execution node" }] }
```

In audit mode the submission proceeds and the warning lands in the audit log.
In enforce mode the server evaluates the profile and, for a require-approval
decision, **asks the user to confirm before anything runs** — a decline blocks
the submission without calling ComfyUI. That gate is the server's behavior, not
the client's discretion.

> [!WARNING]
> **Security is enforced server-side.** An MCP client that ignores warnings
> cannot bypass enforce mode, a policy decision, or the approval gate —
> blocking happens inside the server. The docs'
> [threat model](./security-threat-model.md) covers what each control does and
> does not defend against.

---

## Where to go next

**Creators**

- [Set up with your AI agent](./getting-started-with-an-agent.md) — one prompt
- [Your first session](./getting-started-first-session.md) — generate an image
- [Generate](./guides-generate.md) · [Edit](./guides-edit.md) ·
  [Batch](./guides-batch.md) · [Media](./guides-media.md)
- [Skills](./reference-skills.md) — the recipes the assistant auto-loads

**Developers**

- [Developer quickstart](./getting-started.md) — the four setup steps
- [Security model](./security-model.md) — the controls and how they compose
- [Architecture](./architecture/index.md) — server, client, targets, pipeline
- [Reference](./reference.md) — every tool, config field, env var, error
- [All guides](./guides.md) — creator and operator recipes in one index
