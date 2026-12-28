//! `shared_only` API keys: the `/mcp` warning and the connectors they block.

use crate::server::{MCPSourceKind, MCPSourceStatus, MCPSourceSummary, MCPState};

use super::rows::Row;

/// The warning shown when an API key only gives access to shared connectors.
/// A function, not a const: the command it names depends on the binary.
pub fn shared_only_warning() -> String {
    format!(
        "Your API key only gives access to shared connectors: your private connectors are hidden, and connectors that need your login are blocked. To use them, run `{} --setup` and create a new API key from the link it shows.",
        crate::utils::vibex::bin_name()
    )
}
pub const BLOCKED_STATUS: &str = "needs a personal API key";

/// Connecting would create a personal connection that a `shared_only` key can't use.
pub fn blocked(state: &MCPState, source: &MCPSourceSummary) -> bool {
    state.private_connectors_hidden
        && source.kind == MCPSourceKind::Connector
        && matches!(
            source.status,
            MCPSourceStatus::NeedsAuth | MCPSourceStatus::NeedsConnect
        )
}

/// Detail view of a blocked connector, in place of its auth flow.
pub fn blocked_hint(source: &MCPSourceSummary) -> Row {
    let need = if source.status == MCPSourceStatus::NeedsConnect {
        "a personal connection"
    } else {
        "your login"
    };
    Row::Hint {
        before: format!(
            "This connector needs {need}, but your API key only gives access to shared connectors. Run "
        ),
        key: format!("{} --setup", crate::utils::vibex::bin_name()),
        after: " and create a new API key from the link it shows.".to_owned(),
    }
}
