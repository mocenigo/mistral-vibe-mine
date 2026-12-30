//! The one-row tray of non-blocking questions above the composer.

use ratatui::layout::Rect;
use ratatui::text::{Line, Span};
use ratatui::widgets::Paragraph;
use ratatui::Frame;

use super::{hint_line, theme};
use crate::app::App;
use crate::hints::{self, action, key};

/// One row while detached questions wait, none otherwise.
pub fn height(app: &App) -> u16 {
    u16::from(!app.question_app.pending_detached.is_empty())
}

/// Draw the oldest question and the key that opens it.
pub fn draw(app: &App, f: &mut Frame, area: Rect) {
    let Some((_, request)) = app.question_app.pending_detached.front() else {
        return;
    };
    let Some(question) = request.questions.first() else {
        return;
    };
    if area.width == 0 || area.height == 0 {
        return;
    }
    let count = app.question_app.pending_detached.len();
    let noun = if count == 1 { "question" } else { "questions" };
    let hint = [(key::SHIFT_LEFT, action::ANSWER)];
    let prefix = format!("{count} {noun} waiting · {}", question.question);
    let prefix = crate::utils::text::single_line(&prefix);
    let prefix_width = usize::from(area.width.saturating_sub(hints::width(&hint) + 1));
    let prefix = crate::utils::text::ellipsize(&prefix, prefix_width);
    let mut spans = vec![Span::styled(prefix, theme::muted_style()), Span::raw(" ")];
    spans.extend(hint_line::spans(&hint));
    f.render_widget(
        Paragraph::new(Line::from(spans)),
        Rect { height: 1, ..area },
    );
}
