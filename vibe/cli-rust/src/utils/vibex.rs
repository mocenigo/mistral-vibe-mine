//! Whether this process runs as Vibex, the vibe fork.

/// True when launched through the vibex entry points, which set `VIBEX_MODE=1`.
pub fn is_vibex() -> bool {
    std::env::var_os("VIBEX_MODE").is_some_and(|value| value == "1")
}

/// The command the user typed to run this binary, for hints that tell them
/// what to type next.
pub fn bin_name() -> &'static str {
    if is_vibex() {
        "vibex"
    } else {
        "vibe"
    }
}
