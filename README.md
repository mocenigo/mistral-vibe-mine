# Vibex

Vibex is a personal fork of [Mistral Vibe](https://github.com/mistralai/mistral-vibe), an open-source coding agent for your terminal. It installs as `vibex` and runs beside Vibe with separate configuration in `~/.vibex`.

For CLI usage, configuration, commands, approvals, and IDE integrations, see the [upstream README](https://github.com/mistralai/mistral-vibe) and [Vibe documentation](https://docs.mistral.ai/vibe/code/overview). This page covers only the fork's changes.

## Changes in this fork

- Persistent and persistent-freehand thinking levels with durable plans, effort overrides, and subagent monitoring.
- File-based harness snapshots and the `/h2` Propose-Probe-Compose optimization loop.
- Non-blocking user questions with a `Shift+Left` answer tray and restart-safe callbacks.
- Separate config, app-server identity, sockets, and build IDs so Vibe and Vibex can run side by side.

## Install from source

Run these commands from a checkout of this repository:

```bash
uv tool install --python 3.14 .
vibex
```

Use `vibe` for the unmodified upstream app.

## More

- [Vibex feature details](docs/vibex.md)
- [License](LICENSE) — Apache 2.0; upstream copyright Mistral AI.
