//! The composer title carries a vibex badge when VIBEX_MODE marks the process, so the fork's terminal is told apart from vibe's.

use vibe_rs::app::App;
use vibe_rs::ui::composer_title;

/// One test, sequential: the two cases share the process environment.
#[test]
fn vibex_badge_marks_only_the_fork() {
    let mut app = App::default();
    app.session.startup_config.active_model = "mistral-medium-3.5[medium]".into();
    let text = |title: &composer_title::Title| {
        title
            .line
            .spans
            .iter()
            .map(|span| span.content.to_string())
            .collect::<String>()
    };

    std::env::set_var("VIBEX_MODE", "1");
    let vibex = composer_title::title(&app, 80);
    std::env::remove_var("VIBEX_MODE");
    let vibe = composer_title::title(&app, 80);

    assert!(
        text(&vibex).contains("vibex · mistral-medium-3.5"),
        "{}",
        text(&vibex)
    );
    assert!(!text(&vibe).contains("vibex"), "{}", text(&vibe));
    // The badge is 8 cells ("vibex · "): the model and mode targets shift by it, the model width does not.
    let shift = vibex.model.0 - vibe.model.0;
    assert_eq!(shift, 8);
    assert_eq!(vibex.model.1, vibe.model.1);
    assert_eq!(vibex.mode.0 - vibe.mode.0, shift);
}
