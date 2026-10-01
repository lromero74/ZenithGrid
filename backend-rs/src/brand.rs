//! Port of app/services/brand_service.py: branding/custom/brand.json, else
//! branding/template/brand.json, else built-in defaults, merged over the
//! defaults one level deep. Loaded once at startup (Python caches the first
//! load for the process lifetime).

use std::path::Path;

use serde_json::{Map, Value, json};

fn defaults() -> Value {
    json!({
        "name": "Zenith Grid",
        "shortName": "Zenith Grid",
        "tagline": "Multi-Strategy Trading Platform",
        "loginTitle": "Zenith Grid",
        "loginTagline": "Multi-Strategy Trading Platform",
        "company": "",
        "companyLine": "",
        "copyright": "Zenith Grid",
        "defaultTheme": "classic",
        "colors": {"primary": "#3b82f6", "primaryHover": "#2563eb"},
        "images": {"loginBackground": ""},
    })
}

fn load_json(path: &Path) -> Option<Value> {
    if !path.is_file() {
        return None;
    }
    let text = std::fs::read_to_string(path).ok()?;
    match serde_json::from_str::<Value>(&text) {
        Ok(v) => Some(v),
        Err(e) => {
            tracing::warn!("Failed to read {}: {e}", path.display());
            None
        }
    }
}

pub fn load(repo_root: &Path) -> Value {
    let config = load_json(&repo_root.join("branding/custom/brand.json"))
        .or_else(|| load_json(&repo_root.join("branding/template/brand.json")))
        .unwrap_or_else(|| {
            tracing::warn!("No brand.json found, using built-in defaults");
            defaults()
        });
    let mut merged: Map<String, Value> = defaults().as_object().cloned().unwrap_or_default();
    if let Value::Object(cfg) = config {
        for (key, value) in cfg {
            match (merged.get(&key), &value) {
                (Some(Value::Object(base)), Value::Object(over)) => {
                    let mut m = base.clone();
                    for (k, v) in over {
                        m.insert(k.clone(), v.clone());
                    }
                    merged.insert(key, Value::Object(m));
                }
                _ => {
                    merged.insert(key, value);
                }
            }
        }
    }
    Value::Object(merged)
}
