//! Persistence rows: the effort each mandates, its ←→ override, and
//! the (default) marker that disappears when the override leaves it.

use crossterm::event::KeyCode;
use serde_json::json;
use vibe_rs::app::App;
use vibe_rs::thinking_picker;

use crate::support::{key, redraw, row, send_key};

fn persistence_runtime(overrides: serde_json::Value) -> serde_json::Value {
    json!({"runtime": {"config": {
        "activeModel": {
            "alias": "m",
            "thinking": "off",
            "thinkingLevels": ["off", "low", "high", "max", "persistent", "persistent-freehand"],
            "persistentEffort": overrides.get("persistent").cloned().unwrap_or(json!("")),
            "freehandEffort": overrides.get("freehand").cloned().unwrap_or(json!(""))
        },
        "defaultModelAlias": "m",
        "models": []
    }}})
}

fn picker(overrides: serde_json::Value, highlighted: usize) -> App {
    let mut app = App::default();
    vibe_rs::event_handler::apply_runtime_value(&mut app, &persistence_runtime(overrides));
    thinking_picker::open(&mut app);
    app.thinking_picker.list.highlight(highlighted);
    app
}

/// The picker row whose text contains `needle`, as one string.
fn row_containing(buffer: &ratatui::buffer::Buffer, needle: &str) -> String {
    (0..buffer.area.height)
        .map(|y| row(buffer, y))
        .find(|text| text.contains(needle))
        .unwrap_or_default()
}

#[test]
fn persistence_rows_show_their_mandated_default_efforts() {
    let rt = persistence_runtime(json!({}));
    let parsed = vibe_rs::server::RuntimeSnapshot::config(&rt);
    println!(
        "parsed config: {:?}",
        parsed.map(|c| c
            .active_model
            .map(|m| (m.thinking, m.thinking_levels.len())))
    );
    let mut app = picker(json!({}), 0);
    println!("levels: {:?}", app.thinking_picker.levels);
    let buffer = redraw(&mut app);
    let persistent = row_containing(&buffer, "Persistent");
    let freehand = row_containing(&buffer, "Persistent-freehand");
    assert!(
        persistent.contains("Persistent [high] (default)"),
        "{persistent}"
    );
    assert!(
        freehand.contains("Persistent-freehand [medium] (default)"),
        "{freehand}"
    );
}

#[test]
fn right_cycles_the_effort_and_the_default_marker_disappears() {
    let mut app = picker(json!({}), 4);
    assert!(thinking_picker::on_persistence_row(&app));
    let buffer = redraw(&mut app);
    assert!(row_containing(&buffer, "Persistent").contains("[high] (default)"));
    send_key(&mut app, key(KeyCode::Right));
    let buffer = redraw(&mut app);
    let persistent = row_containing(&buffer, "Persistent");
    assert!(persistent.contains("[max]"), "{persistent}");
    assert!(!persistent.contains("(default)"), "{persistent}");
}

#[test]
fn left_cycles_back_and_wraps_around() {
    let mut app = picker(json!({}), 4);
    send_key(&mut app, key(KeyCode::Left));
    let buffer = redraw(&mut app);
    assert!(row_containing(&buffer, "Persistent").contains("[low]"));
    send_key(&mut app, key(KeyCode::Left));
    let buffer = redraw(&mut app);
    assert!(row_containing(&buffer, "Persistent").contains("[off]"));
    send_key(&mut app, key(KeyCode::Left));
    let buffer = redraw(&mut app);
    // Wraps to the model's own last level.
    assert!(row_containing(&buffer, "Persistent").contains("[max]"));
}

#[test]
fn a_stored_override_replaces_the_default_and_no_marker_shows() {
    let mut app = picker(json!({"persistent": "low"}), 4);
    let buffer = redraw(&mut app);
    let persistent = row_containing(&buffer, "Persistent");
    assert!(persistent.contains("[low]"), "{persistent}");
    assert!(!persistent.contains("(default)"), "{persistent}");
}

#[test]
fn the_footer_shows_the_change_level_hint_only_on_persistence_rows() {
    let mut app = picker(json!({}), 4);
    let buffer = redraw(&mut app);
    assert!(row_containing(&buffer, "change level").contains("←→"));
    app.thinking_picker.list.highlight(0);
    let buffer = redraw(&mut app);
    assert!(row_containing(&buffer, "change level").is_empty());
}

#[test]
fn arrows_on_a_standard_row_do_nothing() {
    let mut app = picker(json!({}), 0);
    send_key(&mut app, key(KeyCode::Right));
    let buffer = redraw(&mut app);
    assert!(row_containing(&buffer, "Persistent").contains("[high] (default)"));
}

#[test]
fn a_status_line_thinking_with_its_effort_anchors_on_the_level_row() {
    // The status line's thinking carries "persistent, high" once a persistence
    // level runs; the picker must highlight the level, not lose the anchor.
    let mut app = App::default();
    let rt = json!({"runtime": {"config": {"activeModel": {
        "alias": "m",
        "thinking": "persistent, high",
        "thinkingLevels": ["off", "low", "high", "max", "persistent", "persistent-freehand"],
        "persistentEffort": "", "freehandEffort": ""
    }, "defaultModelAlias": "m", "models": []}}});
    vibe_rs::event_handler::apply_runtime_value(&mut app, &rt);
    assert_eq!(app.thinking_picker.current_level, "persistent");
    thinking_picker::open(&mut app);
    let selected = app.thinking_picker.list.selected();
    assert_eq!(app.thinking_picker.levels[selected], "persistent");
}
