//! Closing the questions of a session that stopped or was left before they were answered.

use serde_json::Value;

use crate::app::App;
use crate::commands::submission::new_message_id;
use crate::server::{CallbackAddress, PublicChildSession, SessionStatus};
use crate::transcript::local;

use super::{dismiss, QuestionSource};

const STOPPED_NOTICE: &str = "Question closed: the subagent stopped before you answered";

/// A child without a running turn has no open callback: its questions can no longer be answered.
pub fn on_child_updated(app: &mut App, child: &PublicChildSession) {
    if !matches!(
        child.status,
        SessionStatus::Idle | SessionStatus::Failed | SessionStatus::Archived
    ) {
        return;
    }
    if dismiss_sessions(app, |session| session == Some(child.id.as_str())) {
        local::add_command_warning(&mut app.view.transcript, &new_message_id(), STOPPED_NOTICE);
    }
}

/// Drop a detached question another client settled; blocking questions keep their existing lifecycle.
pub fn on_history_entry_updated(app: &mut App, entry: Option<&Value>) {
    let Some(entry) = entry else {
        return;
    };
    if entry.pointer("/detail/kind").and_then(Value::as_str) != Some("user_input")
        || entry.pointer("/generationStatus").and_then(Value::as_str) != Some("completed")
    {
        return;
    }
    let Some(address) = CallbackAddress::parse(entry) else {
        return;
    };
    let source = QuestionSource::Callback(address);
    let state = &app.question_app;
    let detached = (state.open && state.non_blocking && state.source.as_ref() == Some(&source))
        || state
            .pending_detached
            .iter()
            .any(|(queued, _)| queued == &source);
    if detached {
        dismiss(app, &source);
    }
}

/// Close the questions of the sessions `gone` names, open or queued, unanswered; true when any closed.
pub fn dismiss_sessions(app: &mut App, gone: impl Fn(Option<&str>) -> bool) -> bool {
    let state = &app.question_app;
    // Queued ones first: closing the open one shows the next queued question.
    let stale: Vec<QuestionSource> = state
        .pending
        .iter()
        .chain(state.pending_detached.iter())
        .map(|(source, _)| source)
        .chain(state.source.iter().filter(|_| state.open))
        .filter(|QuestionSource::Callback(address)| gone(address.session_id.as_deref()))
        .cloned()
        .collect();
    for source in &stale {
        dismiss(app, source);
    }
    !stale.is_empty()
}
