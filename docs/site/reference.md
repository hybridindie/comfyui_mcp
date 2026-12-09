---
type: index
title: "Reference"
description: "The surface in detail — every tool, resource, config knob, env var, and error."
created: 2026-10-06
updated: 2026-12-04
---

# Reference

Authoritative tables for the surface. The source of truth is the code +
`README.md` in the repo — these pages are the readable map.

> **Audience: developers.** If you are here to make images, the
> [creator track](./for-creators.md) covers the same tools without the
> schemas. The [developer track](./for-developers.md) explains where these
> pages fit.

- [Tools](reference-tools.md) — all 63, grouped by module
- [Resources & prompts](reference-resources-prompts.md) — the `comfyui://` URIs and the 4 recipes
- [Configuration](reference-config.md) — every config field with defaults
- [Environment variables](reference-env-vars.md) — every override
- [Server capability flags](reference-server-features.md) — the `/features` keys worth reasoning about
- [Errors & recovery](reference-errors.md) — the failure shapes and how to recover
- [Changelog](changelog.md) — what shipped in each release

!!! note "For LLM agents"
    The site serves [`llms.txt`](https://hybridindie.github.io/comfyui_mcp/llms.txt)
    (page index) and
    [`llms-full.txt`](https://hybridindie.github.io/comfyui_mcp/llms-full.txt)
    (everything as one markdown document) — point agents at those instead of
    crawling HTML.
