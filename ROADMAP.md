# Roadmap

**Policy-first enrichment.** The goal is not to out-feature Comfy's official
`comfy-mcp`; it is to be the MCP server you can point at a shared ComfyUI and
defend in a review.

Last updated: 2026-12-09 · Shipped in **2.4.0** · Tracking issue:
[#214](https://github.com/hybridindie/comfyui_mcp/issues/214)

## Baseline (measured 2026-12-09)

- 63 tools, 7 resources, 4 prompts, 1,158 tests; the `core` profile is 26 tools.
- Tool surface: ~76k chars (~19k tokens) per `tools/list`. That is up from
  ~8.3k tokens at the start of the policy work; the `core` profile is the
  mitigation, and the size is now a tracked concern.
- Verified against ComfyUI **v0.46.3** — the newest tag at measurement time;
  GitHub's "latest release" object is v0.46.0 because 0.46.1–3 were tagged
  without releases.
- The nightly **ComfyUI compatibility** workflow keeps the read-only probes and
  the model-free `/prompt` → `/api/jobs` → `/history` → `/view` round trip
  current.
- Positioning and side-by-side:
  [Why this server](docs/site/why-this-server.md).

## What shipped in 2.4.0

| Area | Item | Issues |
|---|---|---|
| Policy | Named `security.profiles` (allow / deny / require-approval), human approval gate, hash-chained audit with a verifier, policy-decision listing | #271–#273, #275, #289–#292 |
| Targets | Authenticated target registry, pooled clients, session-stable selection, health checks, `comfyui://targets` | #277, #278, #280, #293–#297 |
| Workflow | Canonical slots, structural diff, allowlisted repair, UI-export conversion for run/validate | #283–#285, #298–#301, #305 |
| Hardening | Consent before third-party code/settings, replacement re-inspection, HTTP auth, audit rotation, compatibility probe, sessionless elicitation, declarative policy, core profile | #205–#212 |
| Surface | Media output and upload, bounded batch, outputs/jobs resources, doctor command, upload error messages | #226, #228–#231, #249–#251, #259, #307, #309 |
| Docs | Creator/developer tracks, Why this server, skills reference, media guide | #255, #263, #313 |

## Decisions

| Decision | Choice | Why |
|---|---|---|
| HTTP auth | Static bearer token first; a reverse proxy owns TLS and OIDC | Smallest safe step; no identity provider to operate |
| Multi-replica | Not a goal | Single-tenant per process stays the documented boundary |
| Policy file | Profiles evaluated per submission, with a human gate | Unattended enforce needed a decision that fails closed, not a bigger schema |
| Targets | Named, per-target auth and policy, session-selected | Several instances per operator; still not multi-tenant isolation |
| Core tool profile | Opt-in | Measure the need before changing the default surface — now overdue |

## Next

1. **#227 — official MCP registry listing.** Blocked only on the 2.4.0 release.
2. **Metrics and OTel export.** Calls by tool, rate-limit rejects, audit-write
   failures, queue depth; the audit log is the substrate.
3. **Tool-surface budget.** 19k tokens per `tools/list` is a real context cost;
   decide whether `core` becomes the recommended default, whether generation
   gets its own profile, or whether descriptions can be tightened without
   losing the routing clues.
4. **Pre-install pack check.** Resolve registry requirements and node impact
   before `install_custom_node`.
5. **Asset export.** `/api/assets/export` zip for remote clients, after the
   path and size policy exists.

## Candidate backlog (open an issue when picked up)

- **Shared rate limiting** — only if multi-replica becomes a goal; in-process
  buckets multiply the effective quota per replica.
- **Provider-backed media previews** — contact sheets/waveforms for video and
  audio outputs, without making the server a renderer.
- **Policy profile authoring helper** — generate a starter profile from an
  audit window, beyond `scripts/policy_init.py`'s allowlist slice.

## Non-goals

- **Lifecycle management** (launch, stop, restart, update, version switch) —
  `comfy-cli` and the official server own it; it conflicts with "connect to
  a URL".
- **Partner/cloud generation, billing, credits** — the Comfy Cloud MCP owns it.
- **Template gallery, slot editing, graph routing** — Comfy owns the gallery;
  chasing it is the treadmill.
- **Multi-tenant SaaS** — one process per tenant stays the boundary.
- **A built-in web UI.**

## Gates

Every item follows the repo pipeline: issue → red test → green code →
preflight → PR (closes the issue) → review comments resolved → squash merge.

- Run the **Phase 4 eval** before merging anything that changes a tool
  description, parameter schema, or return shape (rule 22).
- Extend `tests/test_security_invariants.py` whenever an enforcement path
  moves; the invariant is "enforced for every call", not "written inline".
- Re-run the compatibility probe for any change touching `client.py` or the
  security modules that read live state.
- Update `README.md`, `CHANGELOG.md`, and the docs site when a contract,
  default, or setup step changes.
