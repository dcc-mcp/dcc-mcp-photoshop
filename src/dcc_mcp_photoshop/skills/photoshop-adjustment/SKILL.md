---
name: photoshop-adjustment
description: Adobe Photoshop adjustment and batch operations — brightness/contrast, hue/saturation, auto levels, invert, channels, color lookup LUT, and batchPlay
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
    - adjustment
    - brightness
    - contrast
    - hue
    - saturation
    - levels
    - invert
    - channel
    - batchplay
    - color-lookup
    - lut
    - adobe
    search-hint: brightness contrast hue saturation lightness auto levels invert color lookup cube 3d lut channels batch play action descriptor photoshop
    tools: tools.yaml
    recall-context:
      app_type: photoshop
      domain: media
      workflow_stage: authoring
      task_category: mutate
---
# photoshop-adjustment

Adobe Photoshop adjustment and batch operations via the adobepy broker.

## Tools

- `batch_play` — Execute raw ActionDescriptor batchPlay commands
- `get_channels` — List document channels (active and component)
- `add_channel` — Create a new alpha channel
- `remove_channel` — Delete a named channel
- `apply_color_lookup` — Apply a `.cube` 3D LUT as a Color Lookup adjustment layer (parsed/validated locally before any host call)
- `adjust_brightness_contrast` — Adjust brightness (`[-150, 150]`) and contrast (`[-50, 100]`) on an unlocked pixel layer
- `adjust_hue_saturation` — Adjust hue, saturation, and lightness (optional colorize mode) on an unlocked pixel layer
- `auto_levels` — Apply Auto Levels tonal correction on an unlocked pixel layer
- `invert` — Invert colors on an unlocked pixel layer

## Safety & Read-back

Direct pixel adjustment tools (`adjust_brightness_contrast`, `adjust_hue_saturation`,
`auto_levels`, `invert`) never rasterize non-pixel layers automatically. Text layers,
smart objects, layer groups, and locked layers are rejected with structured `error_code`
values (`unsupported_layer_kind`, `layer_locked`, `layer_not_found`, `no_active_document`).
Each mutation runs layer selection and adjustment inside one `batchPlay` call so a single
Undo reverts it. When `verify` is enabled (default `true`), layer metadata and composite
samples are read back; if composite sampling is unavailable on the host, `verification.status`
reports `metadata_only` with `changed: null`.
