//! Restoring option cursors for answered questions.

use crate::app::App;

/// The option index to restore the cursor to for a previously answered question.
pub(super) fn restore_cursor(app: &App, question_idx: usize) -> usize {
    let question = &app.question_app.questions[question_idx];
    if question.multi_select {
        return app
            .question_app
            .multi_selections
            .get(&question_idx)
            .and_then(|selections| selections.iter().min().copied())
            .unwrap_or(0);
    }
    answered_option(app, question_idx).unwrap_or(0)
}

/// The option a single-select question was last answered with, the free-text row for a typed answer.
pub fn answered_option(app: &App, question_idx: usize) -> Option<usize> {
    let question = &app.question_app.questions[question_idx];
    if question.multi_select {
        return None;
    }
    let (answer_text, is_other) = app.question_app.answers.get(&question_idx)?;
    if *is_other {
        return Some(question.options.len());
    }
    question
        .options
        .iter()
        .position(|option| &option.label == answer_text)
}
