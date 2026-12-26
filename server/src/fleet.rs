//! Only the adapter attaches committed source blobs. Keep them out of deck,
//! MCP responses and the append-only event stream.
use super::{Digest, Sha256, V};

fn routed(routes: &str, project: &str, repo: &str) -> bool {
    let digest = format!(
        "{:x}",
        Sha256::digest(format!("{project}\n{repo}").as_bytes())
    );
    routes.split_whitespace().any(|entry| entry == digest)
}

pub fn allowed(project: &str, card: &V) -> bool {
    let Some(repo) = card["fleet_repo"].as_str() else {
        return false;
    };
    routed(
        &std::env::var("CODE_FLEET").unwrap_or_default(),
        project,
        repo,
    )
}

fn profile_valid(s: &V) -> bool {
    let Some(profile) = s.get("profile") else {
        return s.get("context").is_none();
    };
    if !matches!(
        profile.as_str(),
        Some("python" | "node" | "ruby" | "rust" | "go" | "rails")
    ) {
        return false;
    }
    let Some(context) = s["context"].as_object() else {
        return false;
    };
    context.len() <= 32
        && context.iter().all(|(p, t)| {
            super::paths::relative(p)
                && s["files"].get(p).is_none()
                && t.as_str().is_some_and(|text| !text.contains('\0'))
        })
}

fn valid(card: &V, s: &V) -> bool {
    let (Some(paths), Some(files), Some(base), Some(repo)) = (
        card["files"].as_array(),
        s["files"].as_object(),
        s["base"].as_str(),
        s["repo"].as_str(),
    ) else {
        return false;
    };
    !repo.is_empty()
        && repo.len() <= 128
        && base.len() == 40
        && base.bytes().all(|b| b.is_ascii_hexdigit())
        && paths.len() == files.len()
        && (1..=6).contains(&paths.len())
        && files.len() <= 6
        && files.values().all(|x| {
            x.as_str()
                .is_some_and(|text| text.ends_with('\n') && !text.contains('\0'))
        })
        && paths.iter().all(|p| {
            p.as_str()
                .is_some_and(|n| super::paths::relative(n) && files.contains_key(n))
        })
        && s["files"].to_string().len() <= 56000
        && s.to_string().len() <= 450000
        && profile_valid(s)
}

pub fn attach(project: &str, card: &mut V, s: &V) -> Result<(), &'static str> {
    if !valid(card, s) {
        return Err("Expected an exact set of scoped source files");
    }
    card["fleet_repo"] = s["repo"].clone();
    if !allowed(project, card) {
        return Err("Fleet scope mismatch");
    }
    card["source_base"] = s["base"].clone();
    card["test_profile"] = s["profile"].clone();
    Ok(())
}
pub fn clear(card: &mut V) {
    if let Some(fields) = card.as_object_mut() {
        fields.remove("fleet_repo");
        fields.remove("source_base");
        fields.remove("test_profile");
    }
}
pub fn event_args(a: &V) -> V {
    let mut copy = a.clone();
    if let Some(o) = copy.as_object_mut() {
        o.remove("_fleet");
    }
    copy
}
#[cfg(test)]
mod tests {
    use super::super::json;
    use super::*;
    #[test]
    fn bound_to_project() {
        let routes = format!("{:x}", Sha256::digest(b"scope\nrepo"));
        assert!(routed(&routes, "scope", "repo"));
        assert!(!routed(&routes, "scope", "other"));
        assert!(!routed(&routes, "other", "repo"));
    }
    #[test]
    fn profile_cannot_override_sources_or_run_commands() {
        let mut s = json!({"profile":"node","files":{"x.js":"a"},"context":{"x.test.js":"b"}});
        assert!(profile_valid(&s));
        s["context"]["x.js"] = json!("override");
        assert!(!profile_valid(&s));
        s["context"] = json!({"../x.js":"a"});
        assert!(!profile_valid(&s));
        s["context"] = json!({});
        s["profile"] = json!("shell");
        assert!(!profile_valid(&s));
    }
    #[test]
    fn exact_paths_only() {
        let mut s = json!({"repo":"test","base":"a".repeat(40),"files":{"a.rs":"fn f(){}\n"}});
        let card = json!({"files":["a.rs"]});
        assert!(valid(&card, &s));
        assert_eq!(event_args(&json!({"id":"1","_fleet":s})), json!({"id":"1"}));
        s["files"]["b.rs"] = json!("x\n");
        assert!(!valid(&card, &s));
        s["files"] = json!({"../b.rs":"x\n"});
        assert!(!valid(&json!({"files":["../b.rs"]}), &s));
    }
}
