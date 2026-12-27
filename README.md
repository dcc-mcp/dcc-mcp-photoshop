# DCC Buddy for Photoshop

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/assets/dcc-buddy-photoshop-dark.svg">
    <img src="docs/assets/dcc-mcp-photoshop.svg" alt="DCC Buddy for Photoshop" width="600">
  </picture>
</p>

<!-- dcc-mcp-coverage-pointer:start -->
<!-- Generated from dcc-mcp-catalog.yml by scripts/generate_adapter_pointer.py in dcc-mcp/dcc-mcp-core. Do not edit by hand. -->
## Part of the DCC Buddy host matrix

**dcc-mcp-photoshop** — Core Photoshop adapter for DCC Buddy — Python bridge for a
Photoshop UXP plugin with one-click installer.

It is one of **51 host adapters** in the DCC Buddy catalog. Every adapter speaks the
same MCP protocol and builds on the same core runtime contract; each one exposes the
tools its own host needs on top of that.

- [All host adapters and install metadata](https://dcc-mcp.github.io/ecosystem)
- [Host matrix on the core README](https://github.com/dcc-mcp/dcc-mcp-core#readme)
- [Showcase](https://dcc-mcp.github.io/showcase)

This block is generated from the catalog entry in
[`dcc-mcp-catalog.yml`](https://github.com/dcc-mcp/dcc-mcp-core/blob/main/dcc-mcp-catalog.yml).
Re-run the generator after changing the catalog.
<!-- dcc-mcp-coverage-pointer:end -->

## Why Use It

| What you get | Why it matters |
|---|---|
| **40+ typed Photoshop tools** across 10 bundled skill packages | Agents can call validated tools for document, layer, image, text, selection, filter, smart object, mask, path, and script operations. |
| **adobepy Rust broker** | High-performance local proxy between Python SDK and UXP bridge. |
| **Sidecar isolation** | Python MCP server runs outside Photoshop's UI thread; adobepy broker handles all host communication. |
| **Gateway compatible** | Works with `dcc-mcp-server` sidecar for multi-DCC deployments alongside Maya, Houdini, Blender, etc. |
| **Multi-channel distribution** | Available as a PyPI package or standalone adapter binary; the host bridge ships with adobepy. |
| **Canonical lifecycle** | One cross-platform CLI owns plan, staged install, receipt, repair, rollback, verify, and uninstall. |

## Install and enable with the official CLI

The standard way to install and enable this adapter is the `dccmcp` CLI from
[dcc-mcp/dcc-mcp-cli](https://github.com/dcc-mcp/dcc-mcp-cli). `dcc-mcp-cli`
remains a compatibility alias for existing automation. The CLI is the control
plane for every shell-capable agent; IDE users can keep using the MCP endpoint
described in [MCP client configuration](#mcp-client-configuration).

### Install or update the CLI

Install the latest official CLI release with the published installer. Review
the script before running it; set `DCC_MCP_VERSION` to pin a specific release.

```bash
# Linux/macOS
curl -fL https://raw.githubusercontent.com/dcc-mcp/dcc-mcp-cli/main/scripts/install-cli.sh -o install-cli.sh
cat install-cli.sh
sh ./install-cli.sh
```

```powershell
# Windows PowerShell
Invoke-WebRequest https://raw.githubusercontent.com/dcc-mcp/dcc-mcp-cli/main/scripts/install-cli.ps1 -OutFile .\install-cli.ps1
Get-Content -Raw .\install-cli.ps1
& .\install-cli.ps1
```

Windows users can also use `winget install --id DccMcp.DccMcpCli --exact`, and
macOS users can use `brew tap dcc-mcp/tap && brew install dccmcp`. Keep the CLI
current with `dccmcp update` (or the explicit `dccmcp update check` and
`dccmcp update apply` forms). Updating the CLI does not update a running
`dcc-mcp-server`; update that server in its own environment.

### Install and enable Photoshop

Browse the release catalog, install this adapter, and confirm the running
Photoshop session is registered:

```bash
dccmcp dcc-types
dccmcp list
dccmcp search --query "<task>" --dcc-type photoshop
dccmcp install --dcc-type photoshop --execute --json
dccmcp wait-ready --dcc-type photoshop
dccmcp list
```

`install` builds an auditable plan by default; `--execute` applies it after
consent gating. Use the plan-only form (`dccmcp install --dcc-type photoshop
--json`) to review it first. `dcc-types` reports release-catalog support,
and `list` reports live sessions.
If a tool belongs to an inactive progressive skill, load it before retrying:

```bash
dccmcp load-skill <skill-name> --instance-id <instance-id>
```

Pass the selected hit's `instance_id` so loading targets the right instance
when more than one Photoshop instance is routable.

```bash
dccmcp describe <tool-slug>
dccmcp call <tool-slug> --json '{"key":"value"}'
```

In the default `local` profile, `dccmcp call` connects directly to the target
instance's advertised `mcp_url` and is not counted in gateway statistics. For
calls that must be counted, route them through the gateway with
`--require-gateway --agent-session-id <task-id>`. If `search` returns a
`next_step`, follow it to load a skill, describe the tool, or call it as directed.
If a local result has no executable `next_step` (for example a skill candidate
that is still unloaded, surfaced through a load hint or `load_state`), load the
skill first with `dccmcp load-skill <skill-name> --instance-id <instance-id>`,
then `dccmcp describe <tool-slug>` before calling it.

For post-task improvement, attach a stable session id with `--meta-json`, query
`dccmcp stats --range 24h --session-id <task-id>`, then pass the bounded evidence
to the `review_skill_improvement` prompt from `dcc-mcp-skills-creator`.

## Agent workflow

AI agents should use the shared gateway through `dccmcp` (the `dcc-mcp-cli`
alias also works); IDE users may continue to use the MCP endpoint. Prefer typed
skills and tools over raw scripts.


Bring Adobe Photoshop to MCP-native AI agents.

`dcc-mcp-photoshop` turns Photoshop into a standards-compliant **MCP Streamable HTTP** backend via the [adobepy](https://github.com/dcc-mcp/adobepy) Rust broker and UXP bridge. Agents can inspect documents, create and edit layers, apply text, filters, smart objects, selections, export images, and automate Photoshop workflows through typed tools instead of brittle ad-hoc scripts.

The Python MCP server communicates with Photoshop through the adobepy Rust broker (port 47391), which proxies between the Python SDK and the UXP bridge running inside Photoshop.

[![CI](https://github.com/dcc-mcp/dcc-mcp-photoshop/actions/workflows/ci.yml/badge.svg)](https://github.com/dcc-mcp/dcc-mcp-photoshop/actions/workflows/ci.yml)
[![codecov](https://codecov.io/gh/dcc-mcp/dcc-mcp-photoshop/graph/badge.svg)](https://codecov.io/gh/dcc-mcp/dcc-mcp-photoshop)
[![GitHub release](https://img.shields.io/github/v/release/dcc-mcp/dcc-mcp-photoshop?label=release)](https://github.com/dcc-mcp/dcc-mcp-photoshop/releases)
[![GitHub release date](https://img.shields.io/github/release-date/dcc-mcp/dcc-mcp-photoshop?label=released)](https://github.com/dcc-mcp/dcc-mcp-photoshop/releases)
[![Last commit](https://img.shields.io/github/last-commit/dcc-mcp/dcc-mcp-photoshop?label=last%20commit)](https://github.com/dcc-mcp/dcc-mcp-photoshop/commits/main/)
[![Issues](https://img.shields.io/github/issues/dcc-mcp/dcc-mcp-photoshop?label=issues)](https://github.com/dcc-mcp/dcc-mcp-photoshop/issues)
[![Pull requests](https://img.shields.io/github/issues-pr/dcc-mcp/dcc-mcp-photoshop?label=PRs)](https://github.com/dcc-mcp/dcc-mcp-photoshop/pulls)
[![PyPI](https://img.shields.io/pypi/v/dcc-mcp-photoshop?label=PyPI)](https://pypi.org/project/dcc-mcp-photoshop/)
[![PyPI downloads](https://img.shields.io/pypi/dm/dcc-mcp-photoshop?label=downloads%2Fmonth)](https://pypistats.org/packages/dcc-mcp-photoshop)
[![Downloads](https://static.pepy.tech/badge/dcc-mcp-photoshop)](https://pepy.tech/project/dcc-mcp-photoshop)
[![Python](https://img.shields.io/pypi/pyversions/dcc-mcp-photoshop?label=Python)](https://pypi.org/project/dcc-mcp-photoshop/)
[![Photoshop](https://img.shields.io/badge/Photoshop-2022%2B-001E36)](https://www.adobe.com/products/photoshop.html)
[![MCP](https://img.shields.io/badge/MCP-Streamable%20HTTP-6f42c1)](https://modelcontextprotocol.io/)
[![dcc-mcp-core](https://img.shields.io/badge/dcc--mcp--core-%3E%3D0.22.2-blue)](https://github.com/dcc-mcp/dcc-mcp-core)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

## Quick Start

### Prerequisites

Install and update the official CLI as described in
[Install and enable with the official CLI](#install-and-enable-with-the-official-cli).
Photoshop 2022+ with UXP support must be available. For the legacy host-side
wheel path only, also see the cross-platform [Install SOP](install.md); it
documents the pinned official adobepy CLI checksum release, env-only token
contract, Adobe-signed Photoshop product attestation, and the currently blocked
bounded UXP bootstrap.

### 1. Install and enable the adapter (standard CLI path)

The `dccmcp` CLI owns discovery, installation, and readiness for the whole host
matrix. Install the release catalog entry for this adapter and wait for a live
Photoshop session:

```bash
dccmcp dcc-types
dccmcp install --dcc-type photoshop --execute --json
dccmcp wait-ready --dcc-type photoshop
dccmcp list
```

`install` builds an auditable plan by default; `--execute` applies it after
consent gating. Review it first with `dccmcp install --dcc-type photoshop --json`.

A filesystem bridge link alone is not live readiness; `wait-ready` and `list`
must report the running instance before tool calls will route to it.

### Legacy and host-side paths

These paths are supplementary and only apply when the official CLI cannot own
the host lifecycle:

- **Studio-managed deployment:** an Internal deployment with an approved
  prebuilt UXP bridge uses the studio's approved deployment tooling to create
  the Adobe debug-plugin link. The `dccmcp install` contract does not accept
  bridge source or debug-root arguments, so do not pass undocumented
  `--plugin-source` or `--adobe-debug-root` options, and skip
  `dcc-mcp-photoshop install --json --yes` (it generates a different bridge
  lifecycle). After the link is created, restart Photoshop and confirm live
  readiness with `dccmcp list`, `dccmcp wait-ready --dcc-type photoshop`, and
  `dcc-mcp-photoshop verify --json`.
- **Adapter-owned lifecycle (wheel):** install the wheel and use the adapter CLI
  for host-side staging and verification:

```bash
python -m pip install dcc-mcp-photoshop
dcc-mcp-photoshop install --json --dry-run
dcc-mcp-photoshop install --json --yes
dcc-mcp-photoshop verify --json
```

### 2. Configure your MCP client

Point your MCP client to the **gateway URL**. The gateway auto-discovers which DCC (Photoshop, Maya, etc.) to route each tool call to, so you only need one endpoint:

```json
{
  "mcpServers": {
    "photoshop": {
      "url": "http://127.0.0.1:9765/mcp"
    }
  }
}
```

### 3. Smoke test

```text
Search for Photoshop tools, load the photoshop-document skill, and list layers in the current document.
```

## Architecture

```
AI Agent (Claude Desktop / Cursor / Copilot)
    │  MCP Streamable HTTP (gateway port 9765)
    ▼
dcc-mcp-server Gateway
    │  auto-discovers DCC via capability index
    ▼
PhotoshopMcpServer  [Python sidecar]
    │  HTTP JSON-RPC (port 47391)
    ▼
adobepy Rust Broker  [adobepy broker]
    │  WebSocket (port 47391)
    ▼
adobepy UXP Bridge  [bridges/uxp/photoshop/, TypeScript]
    │  Photoshop UXP API
    ▼
Adobe Photoshop 2022+
```

**Key architectural decisions:**
- The **adobepy Rust broker** (port 47391) is the central hub — Python SDK and UXP bridge both connect to it.
- Python MCP instances use OS-assigned ports; skill scripts use `adobe.photoshop.Photoshop()` facade to call the broker.
- The adobepy UXP bridge (`bridges/uxp/photoshop/`) handles all Photoshop DOM operations with 60+ typed methods.
- All Photoshop automation goes through the [adobepy](https://github.com/dcc-mcp/adobepy) facade layer, which abstracts over the broker.

## Tool Surface

Skills are **lazy-loaded**: only meta-tools are available initially. Use `load_skill` to expand:

```
search_skills / dcc_capability_manifest
  -> load_skill("photoshop-document")
  -> list_layers(...)
```

### photoshop-document

Document information, listing, and lifecycle management.

| Tool | Description | Read-only |
|------|-------------|-----------|
| `get_document_info` | Get metadata about the active Photoshop document (name, size, resolution, color mode) | ✅ |
| `list_documents` | List all currently open Photoshop documents with metadata | ✅ |
| `open_document` | Open an existing local image or Photoshop document and make it active | ❌ |
| `list_layers` | List all layers in the active document. Set `include_hidden=false` to exclude hidden layers | ✅ |
| `close_document` | Close a Photoshop document by ID or the active document | ❌ |

### photoshop-image

Document creation, export, canvas/image resize, flatten, and merge operations.

| Tool | Description | Read-only |
|------|-------------|-----------|
| `create_document` | Create a new document with specified dimensions, resolution and color mode | ❌ |
| `export_document` | Export the active document to PNG, JPG, TIFF, or PSD | ❌ |
| `save_document` | Save the active document in its current format | ❌ |
| `resize_canvas` | Resize canvas without scaling content | ❌ |
| `resize_image` | Scale the image (resamples content) | ❌ |
| `flatten_image` | Flatten all layers into a single background layer | ❌ |
| `merge_visible_layers` | Merge all visible layers | ❌ |

### photoshop-layers

Full CRUD for layers plus visual property changes.

| Tool | Description | Read-only |
|------|-------------|-----------|
| `create_layer` | Create a pixel, group, or adjustment layer | ❌ |
| `delete_layer` | Delete a named layer | ❌ |
| `duplicate_layer` | Duplicate a named layer | ❌ |
| `rename_layer` | Rename a layer | ❌ |
| `set_layer_opacity` | Set opacity (0-100) of a named layer | ❌ |
| `set_layer_visibility` | Show or hide a named layer | ❌ |
| `set_layer_blend_mode` | Set blend mode (normal, multiply, screen, overlay, etc., 27 modes) | ❌ |
| `fill_layer` | Fill a layer with solid color (hex) or transparent | ❌ |

### photoshop-text

Text layer creation, editing, and inspection.

| Tool | Description | Read-only |
|------|-------------|-----------|
| `create_text_layer` | Create a new text layer with content and styling (font, size, color, alignment) | ❌ |
| `update_text_layer` | Update text content or style of an existing text layer | ❌ |
| `get_text_layer_info` | Get text content and style properties of a text layer | ✅ |

### photoshop-selection

Selection creation, modification, and saving.

| Tool | Description | Read-only |
|------|-------------|-----------|
| `get_selection` | Get current selection bounds (top, left, bottom, right) | ✅ |
| `select_all` | Select the entire canvas | ❌ |
| `deselect` | Deselect any active selection | ❌ |
| `select_rectangle` | Create a rectangular selection (top, left, bottom, right in pixels) | ❌ |
| `select_ellipse` | Create an elliptical selection | ❌ |
| `inverse_selection` | Invert the current selection | ❌ |
| `expand_selection` | Expand selection by N pixels | ❌ |
| `contract_selection` | Contract selection by N pixels | ❌ |
| `feather_selection` | Feather selection by N pixels | ❌ |
| `save_selection` | Save selection as a named alpha channel | ❌ |

### photoshop-filter

Apply filters to layers.

| Tool | Description | Read-only |
|------|-------------|-----------|
| `apply_gaussian_blur` | Apply Gaussian Blur (radius in pixels) | ❌ |
| `apply_high_pass` | Apply High Pass filter (radius in pixels) | ❌ |
| `apply_sharpen` | Apply Sharpen filter | ❌ |
| `apply_smart_blur` | Apply Smart Blur (radius + threshold) | ❌ |
| `apply_filter` | Generic filter by method name with arguments | ❌ |

### photoshop-smart-object

Smart Object operations for non-destructive editing.

| Tool | Description | Read-only |
|------|-------------|-----------|
| `convert_to_smart_object` | Convert the active layer to a Smart Object | ❌ |
| `new_smart_object_via_copy` | Create a new Smart Object by duplicating the active layer | ❌ |
| `edit_smart_object_contents` | Open the Smart Object for editing | ❌ |
| `replace_smart_object_contents` | Replace Smart Object contents with an external file | ❌ |

### photoshop-mask

Non-destructive layer-mask operations.

| Tool | Description | Read-only |
|------|-------------|-----------|
| `create_layer_mask` | Add a mask: reveal-all, hide-all, from selection, or flat grayscale fill (`fill` 0-255) | ❌ |
| `get_layer_mask` | Read mask presence, type, and enabled state | ✅ |
| `get_mask_summary` | Read mask bounds and a gray-level pixel summary for review | ✅ |
| `set_mask_enabled` | Enable or disable the mask without deleting it | ❌ |
| `delete_layer_mask` | Remove the mask, leaving layer pixels intact | ❌ |

### photoshop-path

Vector-path operations for precise, editable cutouts.

| Tool | Description | Read-only |
|------|-------------|-----------|
| `create_path` | Create a closed vector path from three or more `[x, y]` anchors (with read-back) | ❌ |
| `get_path` | Read whether a named path exists and its anchor count | ✅ |

### photoshop-script

Execute named Photoshop Actions for advanced automation.

| Tool | Description | Read-only |
|------|-------------|-----------|
| `execute_action` | Execute a named Photoshop Action from an Action Set | ❌ |

### photoshop-adjustment

Channel operations and low-level batchPlay access.

| Tool | Description | Read-only |
|------|-------------|-----------|
| `batch_play` | Execute raw ActionDescriptor batchPlay commands | ❌ |
| `get_channels` | Get channel information for the active document | ✅ |
| `add_channel` | Add a new alpha channel | ❌ |
| `remove_channel` | Remove a named channel | ❌ |

## Runtime Features

| Feature | Surface |
|---|---|
| Capability manifest | `dcc_capability_manifest({"loaded_only": false})` returns a compact index of loaded and unloaded Photoshop skills. |
| adobepy broker | Local Rust proxy (port 47391) with session management and timeout control. |
| Persistent logging | Logs written to `~/.dcc-mcp/logs/` (configurable via `DCC_MCP_PHOTOSHOP_LOG_DIR`). |
| Lazy skill loading | `load_skill` meta-tool expands the tool surface on demand. |

## Canonical Installer

The `dcc-mcp-photoshop` CLI is the only lifecycle owner. The legacy
`photoshop-setup` skill and PowerShell script remain discoverable compatibility
routes, but they delegate operators to the same contract.

```
load_skill("photoshop-setup")
```

### Tools

| Tool | Description |
|------|-------------|
| `check_environment` | Check system prerequisites (Python, pip, Photoshop) |
| `install_package` | Install or upgrade dcc-mcp-photoshop via pip |
| `setup_uxp_plugin` | Redirect legacy calls to the canonical install lifecycle |
| `start_server` | Start server in dev mode for testing |
| `verify_connection` | Verify bridge connection to Photoshop |
| `configure_mcp_client` | Auto-configure MCP client configs for Claude Desktop, Cursor, VS Code |

See [install.md](install.md) for the standard verbs, flags, JSON schema, exit
codes, three-platform host paths, repair behavior, receipt-only uninstall, and
verify-to-usable acceptance gate.

## Installation

Use the [canonical Install SOP](install.md) for host integration. Installing a
wheel alone does not load the UXP bridge or prove Photoshop readiness.

### PyPI

```bash
pip install dcc-mcp-photoshop
```

Or via `uvx`:

```bash
uvx --with dcc-mcp-photoshop dcc-mcp-photoshop --gateway-port 9765
```

From source:

```bash
git clone https://github.com/dcc-mcp/dcc-mcp-photoshop.git
cd dcc-mcp-photoshop
pip install -e ".[dev]"
```

### Standalone Binary

Each [GitHub Release](https://github.com/dcc-mcp/dcc-mcp-photoshop/releases) includes platform-specific binaries built with PyOxidizer. No Python runtime required.

| Platform | Binary name |
|----------|-------------|
| Windows | `dcc-mcp-photoshop-windows.exe` |
| Linux | `dcc-mcp-photoshop-linux` |
| macOS | `dcc-mcp-photoshop-macos` |

```bash
# Download the latest release binary (example: Linux)
curl -LO https://github.com/dcc-mcp/dcc-mcp-photoshop/releases/latest/download/dcc-mcp-photoshop-linux
chmod +x dcc-mcp-photoshop
./dcc-mcp-photoshop --help
```

### adobepy UXP Bridge

The canonical lifecycle uses the approved adobepy CLI through env-only
authentication, stages the generated bridge, commits a redacted receipt, and
then requires a real Photoshop RPC. See [install.md](install.md); direct bridge
generation is not a second supported installer surface.

## Configuration

### MCP Client Configuration

#### Claude Desktop

```json
{
  "mcpServers": {
    "photoshop": {
      "url": "http://127.0.0.1:9765/mcp"
    }
  }
}
```

The gateway URL (`:9765`) is a unified facade that aggregates tools from all registered DCCs. On `tools/call`, the gateway auto-discovers the correct DCC instance via the capability index — no need to specify the DCC type in the URL.

#### Cursor

In Cursor Settings → Features → MCP Servers:

```
Name: photoshop
Type: url
URL: http://127.0.0.1:9765/mcp
```

#### VS Code (via MCP extension)

```json
{
  "mcp": {
    "servers": {
      "photoshop": {
        "type": "http",
        "url": "http://127.0.0.1:9765/mcp"
      }
    }
  }
}
```

### Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `ADOBEPY_BROKER_URL` | adobepy broker HTTP endpoint | `http://127.0.0.1:47391` |
| `ADOBEPY_TOKEN` | Required broker authentication token | — |
| `ADOBEPY_TARGET` | Broker target identifier | `default` |
| `DCC_MCP_PHOTOSHOP_PORT` | Optional fixed MCP instance port | `0` (OS-assigned) |
| `DCC_MCP_GATEWAY_PORT` | Gateway competition port | — |
| `DCC_MCP_PHOTOSHOP_LOG_DIR` | Log directory | `~/.dcc-mcp/logs` |
| `DCC_MCP_PHOTOSHOP_LOG_LEVEL` | Log level (DEBUG/INFO/WARNING/ERROR) | `INFO` |
| `DCC_MCP_PHOTOSHOP_TIMEOUT` | Operation timeout in seconds | `30.0` |
| `DCC_MCP_REGISTRY_DIR` | Shared FileRegistry directory for gateway discovery | `~/.dcc-mcp/registry` |
| `DCC_MCP_PHOTOSHOP_SKILL_PATHS` | Extra skill directories (colon-separated) | — |
| `DCC_MCP_SKILL_PATHS` | Global extra skill directories | — |

## Bridge Protocol

The Python ↔ Photoshop communication goes through the adobepy Rust broker using the adobepy protocol (v0.2.0). The broker handles JSON-RPC 2.0 routing, session management, and timeout control.

For protocol details, see the [adobepy protocol contract](https://github.com/dcc-mcp/adobepy/blob/main/contracts/adobepy_protocol_contract.json).

## Skill Authoring

Skills use the [adobepy](https://github.com/dcc-mcp/adobepy) facade layer:

```python
from adobe.dcc_mcp import action_result
from adobe.photoshop import Photoshop
from dcc_mcp_core.skill import skill_entry


@skill_entry
def list_layers(**kwargs) -> dict:
    """List all layers in the active Photoshop document."""
    app = Photoshop()
    return action_result(
        "Listed active Photoshop layers",
        lambda: {"layers": [layer.name for layer in app.activeLayers]},
        prompt="Use the layer names in the next Photoshop operation.",
    )


def main(**kwargs):
    return list_layers(**kwargs)


if __name__ == "__main__":
    from dcc_mcp_core.skill import run_main
    run_main(main)
```

### Skill directory structure

```
skills/
├── photoshop-document/
│   ├── SKILL.md
│   └── scripts/
├── photoshop-image/
│   ├── SKILL.md
│   └── scripts/
├── photoshop-layers/
│   ├── SKILL.md
│   └── scripts/
├── photoshop-text/
│   ├── SKILL.md
│   └── scripts/
├── photoshop-selection/
│   ├── SKILL.md
│   └── scripts/
├── photoshop-filter/
│   ├── SKILL.md
│   └── scripts/
├── photoshop-smart-object/
│   ├── SKILL.md
│   └── scripts/
├── photoshop-mask/
│   ├── SKILL.md
│   └── scripts/
├── photoshop-path/
│   ├── SKILL.md
│   └── scripts/
├── photoshop-script/
│   ├── SKILL.md
│   └── scripts/
└── photoshop-adjustment/
    ├── SKILL.md
    └── scripts/
```

### Setting custom skill paths

```bash
export DCC_MCP_PHOTOSHOP_SKILL_PATHS=/path/to/my/skills
dcc-mcp-photoshop --skill-paths /path/to/my/skills
```

## CLI Reference

```
dcc-mcp-photoshop [OPTIONS]

Options:
  --mcp-port PORT     Optional fixed MCP instance port (default: OS-assigned)
  --broker-url URL    adobepy broker URL (default: http://127.0.0.1:47391)
  --gateway-port PORT Gateway competition port
  --server-name NAME  Server name in MCP initialize (default: photoshop-mcp)
  --skill-paths PATH  Extra skill directories
  --no-builtins       Do not discover built-in skills
  --verbose, -v       Enable debug logging
  --version           Show version and exit
```

## Python API

```python
import dcc_mcp_photoshop

handle = dcc_mcp_photoshop.start_server(broker_url="http://127.0.0.1:47391")
print(f"MCP URL: {handle.mcp_url()}")

# ... use with Claude Desktop, Cursor, etc.

handle.shutdown()
```

## Ports

| Port | Service | Description |
|------|---------|-------------|
| 47391 | adobepy broker | Rust broker HTTP/WS endpoint (Python SDK ↔ UXP bridge) |
| OS-assigned | MCP instance | Direct Streamable HTTP endpoint discovered through CLI/gateway |
| 9765 | Gateway | Optional multi-DCC gateway proxy |

## Gateway Mode (Recommended for Deployment)

This mode uses the standalone `dcc-mcp-server` for the MCP server with the adobepy broker as the Photoshop communication layer.

**Terminal 1** — Start the adobepy broker:
```bash
adobepy broker
```

**Terminal 2** — Start the MCP server:
```bash
dcc-mcp-photoshop --broker-url http://127.0.0.1:47391
```

**MCP clients** connect to the gateway URL:
- `http://127.0.0.1:9765/mcp` — Gateway proxy (recommended)
- `dcc-mcp-cli list` — discover direct instance URLs

## UXP Bridge Setup

The UXP bridge template is part of adobepy, while the canonical lifecycle owns
its safe generation and receipt:

```bash
dcc-mcp-photoshop install --json --yes
```

This stages receipt-owned bridge files only. The canonical agent lifecycle does
not automate UXP Developer Tool or treat an adobepy doctor call as installation
progress. It remains fail-closed until the bounded Photoshop bootstrap/load
contract in `dcc-mcp/adobepy#67` is available, then continues with
`dcc-mcp-photoshop verify --json`.

For human-controlled development only, outside the Install SOP readiness claim:
1. Open Photoshop
2. Go to **Plugins** → **Development** → **Load Plugin...**
3. Navigate to adobepy's `bridges/uxp/photoshop/` and select `manifest.json`

### Bridge manifest

The bridge manifest is at `bridges/uxp/photoshop/manifest.json` in the adobepy repository:

| Field | Value |
|-------|-------|
| Plugin ID | `com.adobepy.bridge.photoshop` |
| Name | `Adobe Python Bridge` |
| Host app | Photoshop (PS), min version 25.0.0 |
| Network permissions | All domains (required for WebSocket to broker) |
| Local file system | Request (user consent per operation) |

## Development

```bash
git clone https://github.com/dcc-mcp/dcc-mcp-photoshop.git
cd dcc-mcp-photoshop
pip install -e ".[dev]"
pytest tests/
```

## Requirements

- **Photoshop**: Adobe Photoshop 2022+ (UXP support required)
- **Python** (pip path only): Python 3.8+ for this adapter. `dcc-mcp-core` keeps
  Python 3.7 compatibility through 2026-12-31 as an organization policy; this
  adapter's host side requires 3.8+ and does not change that shared contract.
- **Dependencies** (auto-installed with pip):
  - `dcc-mcp-core >= 0.22.2, < 0.23.0`
  - `adobepy == 0.12.0`
  - `websockets >= 12.0`
- **Build** (to build standalone binary from source): Python 3.8+, [Rust toolchain](https://rustup.rs/), and PyOxidizer (`pip install pyoxidizer`)

| Path | Photoshop Required? | Python Required? |
|------|-------------------|-----------------|
| pip install | Yes (UXP plugin) | Yes |
| Standalone binary | Yes (UXP plugin) | No |
| adobepy bridge template | Yes | No |

## Version Compatibility

| dcc-mcp-photoshop | dcc-mcp-core | adobepy | Sidecar Binary |
|-------------------|-------------|---------|----------------|
| current main | >=0.22.2,<0.23.0 | ==0.12.0 | dcc-mcp-server >=0.22.2 |
| 0.1.0-0.1.26 | >=0.12.14,<1.0.0 | >=0.1.0 | dcc-mcp-server >=0.12.14 |

## Distribution

Release artifacts per version:
- `dcc-mcp-photoshop-<version>-py3-none-any.whl` — Python wheel
- `dcc-mcp-photoshop-<version>.tar.gz` — Python sdist
- `dcc-mcp-photoshop-windows.exe` — Windows binary
- `dcc-mcp-photoshop-linux` — Linux binary
- `dcc-mcp-photoshop-macos` — macOS binary

## Roadmap

### Phase 1 — Foundation (shipped on `0.1.x`) ✅
- Package structure and API design
- PhotoshopBridge WebSocket client scaffold
- Skill authoring helpers

### Phase 2 — adobepy Integration (shipped on `0.1.x`) ✅
- adobepy Rust broker integration (port 47391)
- Python SDK facade (adobe.photoshop)
- 40+ Photoshop skills across 10 packages
- Selection, filter, smart object, script, adjustment tools
- UXP code convergence (removed old bridge/uxp-plugin/)
- Configuration externalization (config.py)

### Next — Skills & Polish
- Color adjustments (levels, curves, hue/saturation)
- Layer styles and effects
- Batch processing workflows
- Performance optimizations

### Target — v1.0.0 Production Hardening
- Photoshop 2025+ UXP API compatibility
- Authentication and security hardening
- E2E test coverage

## Troubleshooting

### Broker not reachable

```
adobepy broker not reachable at http://127.0.0.1:47391
```

1. Start the broker: `adobepy broker`
2. Verify the broker is running: `curl http://127.0.0.1:47391/v1/capabilities`
3. Check the `ADOBEPY_BROKER_URL` environment variable matches the broker endpoint

### UXP bridge not connecting

1. Ensure Photoshop 2022+ (min version 23.0.0) is running
2. Run `dcc-mcp-photoshop status --json`, then follow its single structured next step
3. Check the bridge is loaded: **Plugins** → **Adobe Python Bridge**

### No active document error

If skills return "No active document":
1. Open a document in Photoshop (File → New or File → Open)
2. Retry the skill call

### Default ports used

| Port | Service |
|------|---------|
| 47391 | adobepy Rust broker |
| OS-assigned | MCP instance |
| 9765 | Gateway competition port |

## Contributing

Contributions are especially welcome from those with:
- Adobe UXP / ExtendScript experience
- Photoshop automation knowledge
- WebSocket and JSON-RPC protocol experience

Contributions are welcome; open an issue or pull request in this repository
with a clear description of the change and its motivation.

## License

MIT — see [LICENSE](LICENSE), [NOTICE](NOTICE), and [TRADEMARKS.md](TRADEMARKS.md).
