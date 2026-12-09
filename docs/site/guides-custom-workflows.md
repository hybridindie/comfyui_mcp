---
type: guide
title: "Work with custom workflows"
description: "Template → slots/diff → validate → run, plus repair, partial re-execution, subgraphs, and reading existing PNGs."
created: 2026-10-06
updated: 2026-12-04
---

# Work with custom workflows

An agent can author and iterate on full graphs — not just fire the canned
generators. The loop: **create** from a template, **list/set slots**, **diff**,
**validate**, **run** (or re-run partially). When validation fails, **repair**
with an explicit fix list and **re-validate**.

Prefer template slots over hand-editing raw graph JSON. Template parameters go
through type checking and path sanitization, and a slot edit comes back with a
diff plus a fresh validation instead of an unreviewed blob.

## 1. Create from a template

```text
comfyui_create_workflow(template="txt2img",
                        params='{"prompt": "...", "model": "..." }')
```

14 templates: txt2img, img2img, upscale, inpaint, txt2vid_animatediff,
txt2vid_wan, controlnet_canny, controlnet_depth, controlnet_openpose,
ip_adapter, lora_stack, face_restore, flux_txt2img, sdxl_txt2img.

`comfyui_create_workflow` returns **API format**. If you already have a UI
export, `comfyui_run_workflow`, `comfyui_run_workflow_stream`, and
`comfyui_validate_workflow` accept it directly: the server converts it with the
live `object_info` schema. UI subgraph instances and bypassed nodes are rejected
with a clear error; expand the subgraph or export the API prompt first.

## 2. Edit by slot address (preferred) or batch operations

List the editable inputs first; every input gets a stable address:

```text
comfyui_list_workflow_slots(workflow="<json>")
→ {"format": "api", "count": 42, "slots": [
     {"address": {"node_id": "6", "field": "text", "path": [], "qualified_id": "6"},
      "class_type": "CLIPTextEncode", "value": "...", "value_type": "string", "is_link": false},
     ...]}
```

API graphs and UI exports use the same address shape. `qualified_id` joins a
subgraph instance path with the node id (`105:11`); link inputs report
`is_link: true` and cannot be overridden.

Set values with an address → value object:

```text
comfyui_set_workflow_slots(workflow="<json>",
    overrides='{"3:steps": 30, "105:11:seed": 42}')
→ {"workflow": {...}, "diff": {"changes": [...], "count": 2},
   "validation": {"valid": true, "errors": [], "warnings": []}}
```

The input is never mutated — the tool works on a deep copy and raises (naming
the address) on an unknown field or a link. The response includes both the diff
and a **fresh validation** of the edited document.

Batch graph surgery (`add_node`, `remove_node`, `set_input`, `connect`,
`disconnect`) is still available when the change is structural rather than a
value edit:

```text
comfyui_modify_workflow(workflow_id="...",
    operations='[
      {"op": "add_node", "node": {"id": "12", "class_type": "LoraLoader",
                                  "inputs": {...}}},
      {"op": "connect", "from_node": "12", "input_name": "...", "to_node": "3"},
      {"op": "set_input", "node": "6", "input_name": "text", "value": "..."}
    ]')
```

Every operation's per-op JSON shape is spelled out in the tool's docstring —
read it in your client's tool list rather than guessing field names.

## 3. Diff before you trust a change

`comfyui_diff_workflows` compares any two workflows (create-vs-edited,
before-vs-after a repair, or two UI exports):

```text
comfyui_diff_workflows(left="<json>", right="<json>")
→ {"added_nodes": [], "removed_nodes": [], "changed_inputs": [...],
   "changed_links": [], "has_changes": true}
```

Value changes and link rewiring are reported separately, so a seed bump is
distinguishable from a rewire. Make the diff part of every mutation: for a slot
or repair call it is already in the response; after `comfyui_modify_workflow`,
run the diff yourself. Confirm the change is the one you intended, then validate
the edited document.

## 4. Validate before spending a GPU-second

```text
comfyui_validate_workflow(workflow_id="<edited json>")
→ { "valid": true, "errors": [], "warnings": [{ "type": "dangerous_node", ... }] }
```

Checks: graph structure, broken links, server compatibility, security
(inspector), and **loop integrity** — orphaned `StartLoop`/`EndLoop`,
ambiguously nested loops, edges escaping a loop body, accumulate-from-body
errors. Mirrors ComfyUI's own `validate_loops`, so errors here mean errors
at `/prompt` too.

**Fresh validation rule:** validate the document you are about to run, after
every mutation. A `valid: true` from before the edit — or from a different
workflow — is not evidence about the current graph.

See also `comfyui_analyze_workflow` (structured dict: node count, class
types, data flow, models) and `comfyui_summarize_workflow(output_format="mermaid")`
(renderable diagram).

## 5. Run — or re-run partially

```text
comfyui_run_workflow(workflow_id="...", wait=True)
```

Iteration trick: after a full run, re-launch only the parts that depend on
a change — `partial_execution_targets=[node_id, ...]` runs just those nodes
and serves everything else from the server's execution cache:

```text
comfyui_run_workflow(workflow_id="...",
                     partial_execution_targets=["6"],
                     wait=True)
```

Node IDs are validated locally first; empty lists are rejected.

## 6. Repair with an explicit fix list

Repair is narrow by design: it does not redesign the graph. Read the validation
errors, then pass the fixes you want applied. Only three classes are allowed:

| Code | What it fixes |
|------|---------------|
| `missing_required_input` | Adds a required input the node omits, using the `object_info` default. |
| `dangling_link` | Replaces a link to a node that is not in the graph with the field's default. |
| `node_replacement` | Renames a node's `class_type` (checked against `/node_replacements` when advertised). |

```text
comfyui_repair_workflow(workflow="<json>",
    validation="<last validation report>",
    fixes='[{"code": "missing_required_input", "node_id": "6", "field": "text"}]')
→ {"workflow": {...}, "applied": [...], "unfixable": [...],
   "diff": {...}, "validation": {"valid": ..., "errors": [...]}}
```

Anything not on the allowlist — or a fix that needs a default the server does
not advertise, which happens offline — comes back under `unfixable` with a
reason. The tool never guesses. Read the diff and the **fresh validation** in the
same response before running the repaired document; if `validation.valid` is
false, fix the remaining errors or stop.

## Subgraphs

Reusable subgraph templates (custom-node + blueprint subgraphs) list via
`comfyui_list_subgraphs`; `comfyui_get_subgraph` fetches one's JSON. The
inspector recurses into embedded subgraph node maps — dangerous nodes
inside subgraphs are caught — and warns explicitly when a reference is
unexpanded and inspection is incomplete.

## Starting from an existing PNG

ComfyUI embeds the workflow in generated PNGs. Recover it instead of
recreating:

```text
comfyui_get_workflow_from_image(filename="ComfyUI_00001_.png", subfolder="")
```

Then modify/validate/run as above.

## Security posture along the way

Every submit path inspects — including template-modified and
subgraph-embedded graphs. Audit mode attaches `warnings` to every result;
enforce mode elicits you before flagged submissions. Security-shaped
failures are listed under [errors & recovery](./reference-errors.md).
