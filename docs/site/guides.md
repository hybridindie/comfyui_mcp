---
type: index
title: "All guides"
description: "Task-oriented recipes, split by audience — creator flows and operator deployment."
created: 2026-10-06
updated: 2026-12-09
---

# All guides

Task-oriented walks that compose the reference pages. Each shows the
`comfyui_*` calls the **agent** makes on your behalf, so you can follow along
and see where it stalled.

- Making images? Start at [For creators](for-creators.md).
- Running the server? Start at [For developers](for-developers.md).

## Create — creator track

- [Generate images](guides-generate.md) — the generate loop: model discovery, params, thumbnails
- [Edit images](guides-edit.md) — img2img, inpaint, upscale
- [Batch generation](guides-batch.md) — prompt/seed matrices, the 8-variant cap, collecting results
- [Video and audio outputs](guides-media.md) — find media in history, fetch by URL/path/inline, the 8 MiB cap
- [Custom workflows](guides-custom-workflows.md) — templates → modify → validate → run, including partial re-execution
- [Manage models](guides-manage-models.md) — search, download, presets, prompting guidance, and the download lifecycle quirks
- [Skills](reference-skills.md) — the installable recipes behind these flows

## Operate — developer track

- [Which interface?](guides-which-tool.md) — MCP vs CLI vs the official server vs the UI
- [Run securely in production](guides-production.md) — enforce mode, allowlists, reverse proxy, audit hygiene
- [Docker deployment](guides-docker.md) — the GHCR image, config mounting, compose
- [Why this server](why-this-server.md) — the official-server comparison and decision guide
