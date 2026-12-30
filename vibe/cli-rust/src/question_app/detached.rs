//! Non-blocking questions waiting for an explicit Shift+Left.

use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};

use crate::app::App;
use crate::server::UserQuestionRequest;

use super::{open_question, QuestionSource, MAX_PENDING_QUESTIONS};

/// Queue one detached callback without taking the composer.
pub fn enqueue(app: &mut App, source: QuestionSource, request: UserQuestionRequest) -> bool {
    if app.question_app.pending_detached.len() >= MAX_PENDING_QUESTIONS {
        tracing::debug!("non-blocking question backlog full; deferring callback delivery");
        return false;
    }
    super::ended::note_asked(app, &source, None);
    app.question_app
        .pending_detached
        .push_back((source, request));
    true
}

/// Open the oldest detached question, returning whether one was waiting.
pub fn show_oldest(app: &mut App) -> bool {
    if app.question_app.open {
        return false;
    }
    let Some((source, request)) = app.question_app.pending_detached.pop_front() else {
        return false;
    };
    open_question(app, source, request, true);
    true
}

/// Whether `key` is Shift+Left and opens a waiting detached question.
pub fn show_oldest_key(app: &mut App, key: KeyEvent) -> bool {
    (key.code == KeyCode::Left && key.modifiers == KeyModifiers::SHIFT) && show_oldest(app)
}
