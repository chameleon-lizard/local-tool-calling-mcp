# local-command-run-mcp

A stdio/HTTP MCP server for clean, isolated Docker command sessions.

Current behavior:

- `create_docker` creates a persistent clean Docker session and returns `container_uuid`.
- Reuse the same `container_uuid` across multi-turn dialogues while it remains valid; do not create a new Docker container every turn.
- No host directories are mounted into the container.
- `/workspace` is an empty tmpfs inside the container.
- Network is disabled by default.
- Containers are removed after 15 minutes of inactivity.
- All other tools require `container_uuid` and operate only inside that container.
- MCP resources are disabled so host paths/config are not exposed to the model.

Tools:

- `create_docker`
- `list_files`
- `read_file`
- `present_file`
- `write_file`
- `apply_patch`
- `search_files`
- `run_command`
- `git_status`
- `git_diff`

## Run

```bash
local-command-run-mcp --config ~/.config/local-command-run-mcp/config.json
```

HTTP bridge endpoint:

```text
http://127.0.0.1:8766/mcp
```

## Workflow

Call `create_docker` first only if you do not already have a valid `container_uuid`:

```json
{"tool":"create_docker","arguments":{}}
```

Then pass the returned `uuid` as `container_uuid`:

```json
{"tool":"run_command","arguments":{"container_uuid":"...","cmd":"pwd"}}
```

Expected output:

```text
/workspace
```

`list_files` initially returns an empty list because nothing from the host is mounted.
