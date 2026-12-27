//! `/h2 <subcommand> [args]` — file-based harness management (ADR 0026).
//!
//! Subcommands: init, status, save <name>, load <name>, reset [backup-id],
//! list, run <task>, adopt <run-id>, report <run-id>.

use std::sync::Arc;

use serde_json::{json, Value};

use crate::app::{App, Severity};
use crate::server::{method, Client, RpcError};
use crate::transcript::local;

/// The result of an H2 RPC call, delivered back to the main thread.
pub struct Event {
    subcommand: String,
    result: Result<Value, RpcError>,
}

pub(super) fn run(app: &mut App, client: &Arc<Client>, args: &str) {
    let mut parts = args.splitn(2, char::is_whitespace);
    let subcommand = parts.next().unwrap_or("").trim().to_string();
    let rest = parts.next().unwrap_or("").trim().to_string();

    if subcommand.is_empty() {
        show_usage(app);
        return;
    }

    let method_name = match subcommand.as_str() {
        "init" => method::H2_INIT,
        "status" => method::H2_STATUS,
        "save" => method::H2_SAVE,
        "load" => method::H2_LOAD,
        "reset" => method::H2_RESET,
        "list" => method::H2_LIST,
        "run" => method::H2_RUN,
        "adopt" => method::H2_ADOPT,
        "report" => method::H2_REPORT,
        _ => {
            show_usage(app);
            return;
        }
    };

    let params = match build_params(&subcommand, &rest) {
        Some(p) => p,
        None => {
            show_usage(app);
            return;
        }
    };

    // The optimization loop runs for minutes (proposer, probes, judges):
    // say it started instead of leaving the screen silent until it ends.
    if subcommand == "run" {
        crate::ui::notice::show(
            app,
            Severity::Information,
            "h2 optimization run started — proposer, probes and judges run in the background; the result lands in the transcript when it finishes.",
            8,
        );
    }

    let client = Arc::clone(client);
    let sc = subcommand.clone();
    crate::ui_event::spawn(app, async move {
        let result = client.request_err(method_name, params).await;
        Event {
            subcommand: sc,
            result,
        }
    });
}

pub fn apply_event(app: &mut App, event: Event) {
    match event.result {
        Ok(response) => {
            let message = format_response(&event.subcommand, &response);
            let ok = response
                .get("ok")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            if ok && (message.contains('\n') || message.contains("**")) {
                // Multi-line markdown: show in transcript for proper rendering
                let id = crate::commands::submission::new_message_id();
                local::add_command_result(&mut app.view.transcript, &id, &message);
            } else {
                let severity = if ok {
                    Severity::Information
                } else {
                    Severity::Warning
                };
                crate::ui::notice::show(app, severity, &message, 6);
            }
        }
        Err(error) => {
            crate::ui::notice::show(
                app,
                Severity::Error,
                &format!("h2/{} failed: {}", event.subcommand, error.message),
                6,
            );
        }
    }
}

fn build_params(subcommand: &str, rest: &str) -> Option<Value> {
    match subcommand {
        "init" | "status" | "list" => Some(json!({})),
        "save" | "load" => {
            if rest.is_empty() {
                None
            } else {
                Some(json!({"name": rest}))
            }
        }
        "reset" => {
            if rest.is_empty() {
                Some(json!({}))
            } else {
                Some(json!({"backupId": rest}))
            }
        }
        "run" => {
            if rest.is_empty() {
                None
            } else {
                Some(json!({"task": rest, "maxCandidates": 3}))
            }
        }
        "adopt" | "report" => {
            if rest.is_empty() {
                None
            } else {
                Some(json!({"runId": rest}))
            }
        }
        _ => None,
    }
}

fn format_response(subcommand: &str, response: &Value) -> String {
    let ok = response
        .get("ok")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let message = response
        .get("message")
        .and_then(|v| v.as_str())
        .unwrap_or("");

    if !ok {
        return format!("h2/{subcommand}: {message}");
    }

    match subcommand {
        "status" => {
            let digest = response
                .get("digest")
                .and_then(|v| v.as_str())
                .unwrap_or("");
            let matches = response
                .get("matchesFactory")
                .and_then(|v| v.as_bool())
                .unwrap_or(false);
            let empty: Vec<Value> = vec![];
            let saves = response
                .get("saves")
                .and_then(|v| v.as_array())
                .unwrap_or(&empty)
                .len();
            let backups = response
                .get("backups")
                .and_then(|v| v.as_array())
                .unwrap_or(&empty)
                .len();
            format!("Harness digest: `{digest}`  \nMatches factory: {matches}  \nSaves: {saves}, Backups: {backups}")
        }
        "list" => {
            let empty: Vec<Value> = vec![];
            let saves = response
                .get("saves")
                .and_then(|v| v.as_array())
                .unwrap_or(&empty);
            let backups = response
                .get("backups")
                .and_then(|v| v.as_array())
                .unwrap_or(&empty);
            let runs = response
                .get("runs")
                .and_then(|v| v.as_array())
                .unwrap_or(&empty);

            let mut text = String::new();
            if !saves.is_empty() {
                text.push_str("**Saves:**\n\n");
                for s in saves {
                    let name = s.get("name").and_then(|v| v.as_str()).unwrap_or("?");
                    let digest = s.get("digest").and_then(|v| v.as_str()).unwrap_or("");
                    let files = s.get("files").and_then(|v| v.as_u64()).unwrap_or(0);
                    text.push_str(&format!("- `{name}` ({files} files, digest: `{digest}`)\n"));
                }
            }
            if !backups.is_empty() {
                if !text.is_empty() {
                    text.push('\n');
                }
                text.push_str("**Backups:**\n\n");
                for b in backups {
                    let name = b.get("name").and_then(|v| v.as_str()).unwrap_or("?");
                    let digest = b.get("digest").and_then(|v| v.as_str()).unwrap_or("");
                    text.push_str(&format!("- `{name}` (digest: `{digest}`)\n"));
                }
            }
            if !runs.is_empty() {
                if !text.is_empty() {
                    text.push('\n');
                }
                text.push_str("**Runs:**\n\n");
                for r in runs {
                    if let Some(id) = r.as_str() {
                        text.push_str(&format!("- `{id}`\n"));
                    }
                }
            }
            if text.is_empty() {
                text = "No saves, backups, or runs.".to_string();
            }
            text
        }
        "run" => {
            let run_id = response.get("runId").and_then(|v| v.as_str()).unwrap_or("");
            let winner = response
                .get("winner")
                .and_then(|v| v.as_str())
                .unwrap_or("none");
            let cost = response
                .get("totalCostUsd")
                .and_then(|v| v.as_f64())
                .unwrap_or(0.0);
            format!("Run `{run_id}`: winner={winner}, cost=${cost:.4}  \nUse `/h2 adopt {run_id}` to apply.")
        }
        _ => message.to_string(),
    }
}

fn show_usage(app: &mut App) {
    let text = concat!(
        "Usage: `/h2 <subcommand> [args]`\n",
        "\n",
        "- `init` — Initialize harness from current prompts\n",
        "- `status` — Show current harness status\n",
        "- `save <name>` — Snapshot current harness as named save\n",
        "- `load <save|backup>` — Load a save or backup by name or digest (backs up current)\n",
        "- `reset [save|backup]` — Restore a snapshot, or factory defaults with no argument\n",
        "- `list` — List saves, backups, and runs\n",
        "- `run <task>` — Run optimization loop on a task\n",
        "- `adopt <run-id>` — Adopt a run's results into live harness\n",
        "- `report <run-id>` — Show run report",
    );
    let id = crate::commands::submission::new_message_id();
    local::add_command_result(&mut app.view.transcript, &id, text);
}
