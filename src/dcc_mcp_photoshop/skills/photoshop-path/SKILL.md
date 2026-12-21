---
name: photoshop-path
description: Adobe Photoshop vector-path operations — create a pen path from anchors and read it back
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
    - path
    - vector
    - adobe
    search-hint: vector path, pen tool, anchor points, create path, path points, clipping path, photoshop
    tools: tools.yaml
    recall-context:
      app_type: photoshop
      domain: modeling
      workflow_stage: authoring
      task_category: mutate
---
# photoshop-path

Vector-path operations via the adobepy broker. `create_path` builds a closed
subpath from three or more ``[x, y]`` anchors and reads back the created path;
invalid names, fewer than three anchors, and missing documents produce explicit
errors rather than silent success.

## Tools

- `create_path` — Create a vector path from anchor points (with read-back)
- `get_path` — Read whether a named path exists and its anchor count
