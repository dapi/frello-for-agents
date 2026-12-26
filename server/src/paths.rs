//! Shared validation for editable paths and read-only test context.
pub fn relative(path: &str) -> bool {
    !path.is_empty()
        && path.len() <= 300
        && path
            .split('/')
            .all(|c| !matches!(c, "" | "." | ".." | ".git"))
        && !path.contains('\\')
        && !path.chars().any(char::is_control)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn relative_only() {
        for name in [
            "",
            "/tmp/file",
            "../x",
            "src//name",
            "./x",
            ".git/config",
            "a\\b",
            "a\nb",
        ] {
            assert!(!relative(name));
        }
        assert!(relative("lib/src/main.rs"));
    }
}
