//! `/thinking` picker state: a bottom-panel option list over the model's
//! thinking levels, `›` on the current one, Enter
//! saves and `s` keeps the level for the session. A chained `/model` pick is
//! written with the level in one write.

use std::sync::Arc;

use serde_json::Value;

use crate::app::{App, Severity, ThinkingPicker};
use crate::config_write::{self, Scope};
use crate::model_selection;
use crate::server::Client;
use crate::ui::notice::Notice;

mod write;
use write::{commit, model_writes};

/// Shown when a running turn parks a saved pick until it ends.
pub const PARKED_MESSAGE: &str = "Saved; it applies when the current turn ends.";

/// The server's default set, used until it sends the model's own: a server
/// offers whatever levels the model's config lists, as written.
pub const THINKING_LEVELS: [&str; 5] = ["off", "low", "medium", "high", "max"];

/// A `/model` pick waiting on its thinking level.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ModelPick {
    /// Value written to `/active_model` (`""` for Default).
    pub alias: String,
    /// The model it resolves to, whose `/models/<alias>/thinking` is written.
    pub target: String,
    pub scope: Scope,
    /// Whether a search query filtered the list when the model was picked.
    pub searched: bool,
}

impl Default for ThinkingPicker {
    fn default() -> Self {
        Self {
            open: false,
            list: Default::default(),
            current_level: String::new(),
            // Skew-safe default until the server sends the model's set.
            levels: THINKING_LEVELS.iter().map(|it| it.to_string()).collect(),
            model_pick: None,
            vibex_efforts: Default::default(),
        }
    }
}

/// The Vibex persistence levels and the effort each mandates by default:
/// mirrors the server's `_write_vibex_level` map.
pub const VIBEX_LEVELS: [(&str, &str); 2] =
    [("persistent", "high"), ("persistent-freehand", "medium")];

/// Whether `level` names a Vibex persistence level.
pub fn is_vibex_level(level: &str) -> bool {
    VIBEX_LEVELS.iter().any(|(name, _)| *name == level)
}

/// The level a wire `thinking` names: a status line carries the vibex
/// level with its live effort ("persistent, high"); rows match the level.
pub fn bare_level(level: &str) -> &str {
    level.split(',').next().unwrap_or(level)
}

/// The effort a Vibex row shows: its cycled or stored value, else its default.
fn row_effort(app: &App, level: &str) -> String {
    app.thinking_picker
        .vibex_efforts
        .get(level)
        .filter(|effort| !effort.is_empty())
        .cloned()
        .unwrap_or_else(|| {
            VIBEX_LEVELS
                .iter()
                .find(|(name, _)| *name == level)
                .map_or(String::new(), |(_, default)| (*default).to_owned())
        })
}

/// Whether the effort shown on a Vibex row is the level's default.
pub fn is_default_effort(app: &App, level: &str) -> bool {
    let Some((_, default)) = VIBEX_LEVELS.iter().find(|(name, _)| *name == level) else {
        return false;
    };
    row_effort(app, level) == *default
}

/// The effort a Vibex level row shows, and whether it is the level's default:
/// the picker renders `[effort]` and `(default)` from this.
pub fn vibex_row_effort(app: &App, level: &str) -> (String, bool) {
    (row_effort(app, level), is_default_effort(app, level))
}

/// Whether the highlighted row is a Vibex level.
pub fn on_vibex_row(app: &App) -> bool {
    is_vibex_level(selected_level(app))
}

/// ←/→ on a Vibex row: cycle its effort through the model's own levels.
pub fn cycle_effort(app: &mut App, right: bool) {
    let level = selected_level(app).to_owned();
    if !is_vibex_level(&level) {
        return;
    }
    let standard: Vec<&str> = app
        .thinking_picker
        .levels
        .iter()
        .map(String::as_str)
        .filter(|it| !is_vibex_level(it))
        .collect();
    if standard.is_empty() {
        return;
    }
    let current = row_effort(app, &level);
    let index = standard.iter().position(|it| *it == current).unwrap_or(0);
    let next = match right {
        true => (index + 1) % standard.len(),
        false => (index + standard.len().saturating_sub(1)) % standard.len(),
    };
    app.thinking_picker
        .vibex_efforts
        .insert(level, standard[next].to_owned());
}

/// A committed selection's server answer, applied on the main thread.
pub enum Event {
    /// The session runs the pick: the write's runtime, and the status to show.
    Applied(Value, String),
    /// The server's turn holds the pick until it ends: the runtime the next turn runs.
    Parked(Value),
    /// The write was rejected or failed; show why.
    Failed(String),
    /// The pick's first write landed, the later one failed: apply the first, then show why.
    Partly(Box<Event>, String),
}

/// Apply the server's answer and release the commit that was in flight.
pub fn apply_event(app: &mut App, event: Event) {
    match event {
        Event::Applied(runtime, status) => {
            turn_ended(app);
            crate::event_handler::apply_runtime_value(app, &runtime);
            let id = crate::commands::submission::new_message_id();
            crate::transcript::local::add_status(&mut app.view.transcript, &id, &status);
        }
        Event::Parked(runtime) => {
            // The pickers offer what the next turn runs; the border and gauges keep the running turn's model.
            crate::model_picker::apply_runtime(app, &runtime);
            apply_runtime(app, &runtime);
            // The write has already landed on disk, so record it in the
            // startup cache as well: without this the next session paints
            // the previous title until its first runtime push corrects it.
            // The border itself still keeps the running turn's model.
            let version = app.session.startup_config.server_version.clone();
            if let Some(config) =
                crate::utils::startup_cache::StartupConfig::from_runtime(&version, &runtime)
            {
                if let Err(err) = config.update_cache() {
                    tracing::warn!(%err, "failed to update startup config cache");
                }
            }
            // Fixed on the loading row, not a transcript row the streamed reply moves.
            let notice = Notice::new(Severity::Information, PARKED_MESSAGE, None);
            app.overlays.next_turn = Some(notice);
        }
        Event::Failed(error) => {
            show_active_model(app);
            crate::notices::inline(app, Severity::Error, &error);
        }
        Event::Partly(landed, error) => {
            apply_event(app, *landed);
            crate::notices::inline(app, Severity::Error, &error);
        }
    }
}

/// Open the picker highlighted on the current thinking level.
pub fn open(app: &mut App) {
    if app.thinking_picker.model_pick.take().is_some() {
        show_active_model(app);
    }
    show(app);
    crate::model_selection::opened(app, crate::model_selection::Picker::ReasoningEffort);
}

/// Open on a `/model` pick's own levels before anything is written.
pub fn open_for_model(app: &mut App, pick: ModelPick, current: String, levels: Vec<String>) {
    app.thinking_picker.levels = levels;
    app.thinking_picker.current_level = current;
    app.thinking_picker.model_pick = Some(pick);
    show(app);
}

fn show(app: &mut App) {
    let selected = index_of(
        &app.thinking_picker.levels,
        &app.thinking_picker.current_level,
    );
    app.thinking_picker.list = crate::option_list::OptionList::new(selected);
    app.thinking_picker.open = true;
}

/// Where Enter commits: a session-only model pick keeps its level for the session too.
pub fn enter_scope(app: &App) -> Scope {
    match &app.thinking_picker.model_pick {
        Some(pick) => pick.scope,
        None => Scope::Saved,
    }
}

/// Move the highlight up/down by one, wrapping at the ends.
pub fn navigate(app: &mut App, down: bool) {
    let len = app.thinking_picker.levels.len();
    app.thinking_picker.list.step(down, len, true, |_| true);
}

/// Esc: nothing is written, a chained `/model` pick included.
pub fn cancel(app: &mut App) {
    app.thinking_picker.open = false;
    if app.thinking_picker.model_pick.take().is_some() {
        show_active_model(app);
    }
}

/// Put back the active model's levels a `/model` pick replaced.
fn show_active_model(app: &mut App) {
    let active = &app.model_picker.current_model;
    let Some(model) = app.model_picker.models.iter().find(|m| &m.alias == active) else {
        return;
    };
    app.thinking_picker.levels = model.thinking_levels.clone();
    app.thinking_picker.current_level = model.thinking.clone();
}

/// Commit the highlighted level, with the chained `/model` pick if any.
pub fn select(app: &mut App, client: &Arc<Client>, scope: Scope) {
    let level = selected_level(app).to_owned();
    // A Vibex level carries the effort its row shows: ←→'s choice, sent so
    // the server writes it as the level's override.
    let vibex_effort = is_vibex_level(&level).then(|| row_effort(app, &level).to_owned());
    app.thinking_picker.open = false;
    let pick = app.thinking_picker.model_pick.take();
    let target = match &pick {
        Some(pick) => pick.target.clone(),
        None => app.model_picker.current_model.clone(),
    };
    let mut ops = pick.as_ref().map(model_ops).unwrap_or_default();
    let thinking = (!target.is_empty()).then_some(level.as_str());
    if thinking.is_some() {
        let path = format!("/models/{}/thinking", escape_json_pointer(&target));
        ops.extend(config_write::pick_ops(&path, &level, scope));
    }
    let writes = model_writes(pick.as_ref(), thinking, vibex_effort.as_deref(), scope);
    let selections = model_selection::picks(app, pick.as_ref(), Some(&level));
    let reason = match &pick {
        Some(_) => "app-server config update",
        None => "app-server thinking update",
    };
    commit(app, client, (ops, writes), reason, selections);
}

/// Commit a `/model` pick without a thinking level (its model is unresolved).
pub fn commit_model(app: &mut App, client: &Arc<Client>, pick: &ModelPick) {
    let writes = model_writes(Some(pick), None, None, pick.scope);
    let selections = model_selection::picks(app, Some(pick), None);
    let reason = "app-server config update";
    commit(app, client, (model_ops(pick), writes), reason, selections);
}

/// The server's turn ended, or the session changed: no pick waits on it anymore.
pub fn turn_ended(app: &mut App) {
    app.overlays.next_turn = None;
}

fn model_ops(pick: &ModelPick) -> Vec<Value> {
    config_write::pick_ops("/active_model", &pick.alias, pick.scope)
}

/// Escape a JSON pointer token.
fn escape_json_pointer(value: &str) -> String {
    value.replace('~', "~0").replace('/', "~1")
}

/// Whether row `i` is the current thinking level.
pub fn is_current(app: &App, i: usize) -> bool {
    app.thinking_picker.levels[i] == app.thinking_picker.current_level
}

/// The level to persist for the highlighted row.
pub fn selected_level(app: &App) -> &str {
    &app.thinking_picker.levels[app.thinking_picker.list.selected()]
}

/// Refresh the picker from a `runtime/read`/`runtime/updated` value (shape
/// `{runtime: {config: {activeModel: {thinking, thinkingLevels}}}}`).
pub fn apply_runtime(app: &mut App, response: &Value) {
    // A pending `/model` pick shows its own model's levels until it is written.
    if app.thinking_picker.model_pick.is_some() {
        return;
    }
    let Some(model) = crate::server::RuntimeSnapshot::config(response).and_then(|c| c.active_model)
    else {
        return;
    };
    if let Some(level) = model.thinking {
        app.thinking_picker.current_level = bare_level(&level).to_owned();
    }
    // The Vibex rows' efforts come from the server with the rest of the
    // model's set — but only while the picker is closed: a runtime push must
    // not undo the user's ←→ cycling before Enter saves it.
    if !app.thinking_picker.open {
        for (level, effort) in [
            ("persistent", model.vibex_persistent_effort.clone()),
            ("persistent-freehand", model.vibex_freehand_effort.clone()),
        ] {
            // Empty means the level's default: the row derives it, the map
            // keeps only real overrides.
            match effort.is_empty() {
                true => {
                    app.thinking_picker.vibex_efforts.remove(level);
                }
                false => {
                    app.thinking_picker
                        .vibex_efforts
                        .insert(level.to_owned(), effort);
                }
            }
        }
    }
    let levels = model.thinking_levels;
    // An absent or empty array keeps the previous set (defensive only: the
    // server normalizes [] before it reaches the wire). Only a genuinely new
    // set re-anchors the highlight — runtime pushes arrive for unrelated
    // config changes too, and must not move the user's selection — and keeps
    // `selected` indexing into `levels`.
    if !levels.is_empty() && levels != app.thinking_picker.levels {
        let current = &app.thinking_picker.current_level;
        let index = index_of(&levels, current);
        app.thinking_picker.list.highlight(index);
        app.thinking_picker.levels = levels;
    }
}

fn index_of(levels: &[String], level: &str) -> usize {
    levels.iter().position(|it| it == level).unwrap_or(0)
}
