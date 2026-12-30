//! Non-blocking questions wait for Shift+Left without blocking the composer.

use crossterm::event::{KeyCode, KeyEvent, KeyModifiers};
use serde_json::{json, Value};
use vibe_rs::app::{App, Status};
use vibe_rs::focus::Focus;
use vibe_rs::question_app::{self, QuestionSource, MAX_PENDING_QUESTIONS};
use vibe_rs::server::{method, CallbackAddress};

use crate::support::wired::Wired;
use crate::support::{send_key, with_status};

fn app() -> App {
    with_status(Status::Ready)
}

fn call(callback_id: &str, mode: &str) -> Value {
    json!({"callback": {
        "callbackId": callback_id,
        "detail": {
            "kind": "user_input",
            "mode": mode,
            "request": {"questions": [{
                "question": callback_id,
                "options": [{"label": "Yes"}, {"label": "No"}],
            }]},
        },
    }})
}

fn ask(app: &mut App, callback_id: &str) -> bool {
    question_app::on_callback_call(app, &call(callback_id, "non_blocking"))
}

fn source(callback_id: &str) -> QuestionSource {
    QuestionSource::Callback(CallbackAddress {
        callback_id: callback_id.into(),
        session_id: None,
    })
}

fn shift_left() -> KeyEvent {
    KeyEvent::new(KeyCode::Left, KeyModifiers::SHIFT)
}

#[test]
fn detached_questions_preserve_the_composer_and_open_oldest_first() {
    let mut app = app();
    assert!(ask(&mut app, "first"));
    assert!(ask(&mut app, "second"));
    assert!(!app.question_app.open);
    assert!(!app.callback_waiting());
    assert_eq!(app.question_app.pending_detached.len(), 2);

    crate::support::type_text(&mut app, "draft");
    assert_eq!(app.chat_input.input.as_str(), "draft");
    assert!(!send_key(&mut app, shift_left()));
    assert!(app.question_app.open);
    assert!(app.question_app.non_blocking);
    assert_eq!(app.focus(), Focus::Question);
    assert_eq!(app.question_app.questions[0].question, "first");
    assert_eq!(app.question_app.pending_detached.len(), 1);

    question_app::dismiss(&mut app, &source("first"));
    assert!(!app.question_app.open);
    assert!(!app.question_app.non_blocking);
    assert!(question_app::show_oldest_key(&mut app, shift_left()));
    assert_eq!(app.question_app.questions[0].question, "second");
    assert!(app.question_app.pending_detached.is_empty());
}

#[test]
fn the_detached_backlog_is_bounded() {
    let mut app = app();
    for index in 0..MAX_PENDING_QUESTIONS {
        assert!(ask(&mut app, &format!("q{index}")));
    }
    assert!(!ask(&mut app, "overflow"));
    assert_eq!(
        app.question_app.pending_detached.len(),
        MAX_PENDING_QUESTIONS
    );
    assert!(ask(&mut app, "q0"));
}

#[test]
fn a_resolution_from_another_client_drops_the_detached_question() {
    let mut app = app();
    ask(&mut app, "first");
    ask(&mut app, "second");
    let resolved = json!({
        "callbackId": "first",
        "generationStatus": "completed",
        "detail": {"kind": "user_input"},
        "state": {"status": "answered"},
    });

    question_app::on_history_entry_updated(&mut app, Some(&resolved), &Value::Null);

    assert_eq!(app.question_app.pending_detached.len(), 1);
    assert_eq!(
        app.question_app.pending_detached[0].1.questions[0].question,
        "second"
    );
    assert!(!app.callback_waiting());
}

#[test]
fn a_history_echo_from_before_the_first_ask_does_not_dismiss_a_blocking_question() {
    let mut app = app();
    app.set_session_id("root".into());
    assert!(question_app::on_callback_call(
        &mut app,
        &call("blocking", "blocking")
    ));
    assert!(app.question_app.open);
    assert!(!app.question_app.non_blocking);
    let resolved = json!({
        "callbackId": "blocking",
        "generationStatus": "completed",
        "detail": {"kind": "user_input"},
        "state": {"status": "answered"},
    });
    let params = json!({"sessionId": "root", "eventId": 0});

    question_app::on_history_entry_updated(&mut app, Some(&resolved), &params);

    assert!(app.question_app.open);
    assert_eq!(app.question_app.questions[0].question, "blocking");
}

#[tokio::test]
async fn answering_or_cancelling_returns_to_the_composer_without_opening_the_next() {
    for cancelled in [false, true] {
        let mut wired = Wired::ready();
        ask(&mut wired.app, "first");
        ask(&mut wired.app, "second");
        crate::support::type_text(&mut wired.app, "draft");
        assert!(question_app::show_oldest_key(&mut wired.app, shift_left()));
        wired.app.question_app.mount_time = None;

        if cancelled {
            question_app::cancel(&mut wired.app, &wired.client);
        } else {
            question_app::select(&mut wired.app, &wired.client);
        }

        assert!(!wired.app.question_app.open);
        assert!(!wired.app.question_app.non_blocking);
        assert_eq!(wired.app.focus(), Focus::Composer);
        assert_eq!(wired.app.chat_input.input.as_str(), "draft");
        assert_eq!(wired.app.question_app.pending_detached.len(), 1);
        assert_eq!(
            wired.app.question_app.pending_detached[0].1.questions[0].question,
            "second"
        );
        let frame = wired.next_frame().await;
        assert_eq!(frame["method"], method::CALLBACK_RESULT);
        assert_eq!(frame["params"]["result"]["callbackId"], "first");
        assert_eq!(
            frame["params"]["result"]["output"]["result"]["cancelled"],
            cancelled
        );
    }
}

#[test]
fn plain_left_does_not_open_the_detached_tray() {
    let mut app = app();
    ask(&mut app, "first");

    assert!(!send_key(
        &mut app,
        KeyEvent::new(KeyCode::Left, KeyModifiers::NONE)
    ));

    assert!(!app.question_app.open);
    assert_eq!(app.question_app.pending_detached.len(), 1);
}
