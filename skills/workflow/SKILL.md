---
name: workflow
description: Create a ComfyUI workflow from a template, edit by slot, validate, and repair
---

# Create Workflow

Create and optionally run a ComfyUI workflow. Template or description provided by the user as input: "$ARGUMENTS".

## Steps

1. **Pick a template.** If no specific template was requested, choose from the built-in template names accepted by `comfyui_create_workflow`: `txt2img`, `img2img`, `upscale`, `inpaint`, `txt2vid_animatediff`, `txt2vid_wan`, `controlnet_canny`, `controlnet_depth`, `controlnet_openpose`, `ip_adapter`, `lora_stack`, `face_restore`, `flux_txt2img`, `sdxl_txt2img`. The full list is also in `comfyui_create_workflow`'s docstring. (Note: `comfyui_list_workflows` returns server-side `/workflow_templates` from front-end packages — *not* these MCP-built-in templates.) If the user provides a template name that is not in this list, respond with an error message and list the valid options above.

2. **Create the workflow.**
   - If the user did not specify any parameter overrides, call `comfyui_create_workflow` with only the template name (omit `params`; it defaults to `""`, which applies the predefined settings for the selected template).
   - If the user specified overrides (e.g., prompt, dimensions), pass them as a JSON string in the `params` argument:
     ```
     create_workflow(template="txt2img", params='{"prompt": "a sunset", "width": 768}')
     ```

3. **Edit by slot, not by hand.** Prefer template slots over hand-editing graph
   JSON. List the editable inputs, then set the ones you need:
   ```
   comfyui_list_workflow_slots(workflow="<json>")
   comfyui_set_workflow_slots(workflow="<json>", overrides='{"3:steps": 30}')
   ```
   Addresses are `"<node_id>:<field>"` or `"<instance>:<node_id>:<field>"` for a
   subgraph interior. Link inputs cannot be overridden. Use
   `comfyui_modify_workflow` only for structural edits (add/remove/connect nodes),
   and `comfyui_diff_workflows` to confirm what changed.

4. **Validate the edited workflow.** Call `comfyui_validate_workflow` on the
   workflow JSON you will actually run. The response is a dict
   `{valid, errors, warnings, node_count, pipeline}`. Report any entries in
   `errors` (blocking) and `warnings` (non-blocking).

   **Fresh validation rule:** validate after every mutation. A `valid: true`
   from before the edit (or from a different workflow) is not evidence about the
   current graph.

5. **Repair only with an explicit, allowlisted fix list.** If validation fails,
   pass the specific fixes to `comfyui_repair_workflow`; supported codes are
   `missing_required_input`, `dangling_link`, and `node_replacement`. Read
   `applied` and `unfixable`, then check the returned `diff` and the **fresh
   validation** in the same response before running.

6. **Present the workflow.** Show a summary of what the workflow does (nodes, connections, key parameters). Offer the user two options:
   - **Run it** — call `comfyui_run_workflow` with `wait=True`. The response is a dict envelope: `{status, prompt_id, outputs, elapsed_seconds, warnings?}`. Read `status` to confirm completion.
   - **Modify it** — use `comfyui_set_workflow_slots` for value changes or `comfyui_modify_workflow` for structure, then re-validate (fresh validation each time).

## Notes

- Slot and repair mutations return a diff plus a fresh validation result; after a structural `comfyui_modify_workflow`, run `comfyui_diff_workflows` and then validate. Never run a graph on a stale `valid: true`.
- Use `comfyui_summarize_workflow` for a human-readable text or Mermaid overview (`output_format="text"` or `"mermaid"`).
- Use `comfyui_analyze_workflow` if you need the structured analysis as a dict (fields like `pipeline`, `models`, `parameters`) without parsing prose.
- For simple text-to-image generation, `/comfy:gen` is faster.
