---
name: photoshop-mask
description: Adobe Photoshop layer-mask operations — create, read, toggle, summarize, and delete masks
license: MIT
allowed-tools:
- Bash
- Read
metadata:
  dcc-mcp:
    dcc: photoshop
    version: 0.1.0
    layer: domain
    tags:
    - photoshop
    - mask
    - non-destructive
    - adobe
    search-hint: layer mask, reveal selection, hide all, mask from selection, grayscale mask, enable disable mask, delete mask, photoshop
    tools: tools.yaml
    recall-context:
      app_type: photoshop
      domain: modeling
      workflow_stage: authoring
      task_category: mutate
---
# photoshop-mask

Non-destructive layer-mask operations via the adobepy broker. All mutating
tools read back the resulting mask state; failure (no document, no active
layer, no selection, no mask) is reported as an explicit error rather than a
silent success.

## Tools

- `create_layer_mask` — Add a mask (reveal-all, hide-all, from selection, or grayscale)
- `get_layer_mask` — Read mask presence, type, and enabled state
- `get_mask_summary` — Read mask bounds and a gray-level pixel summary for review
- `set_mask_enabled` — Enable or disable the mask without deleting it
- `delete_layer_mask` — Remove the mask, leaving layer pixels intact
