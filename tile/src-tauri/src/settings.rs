//! Settings the shell owns (layout, screens, pause rules, positions).
//!
//! Saved as JSON in `%LOCALAPPDATA%\Jarvis\tile-settings.json`. No secrets
//! ever go here. A missing or broken file means defaults; unknown fields
//! are ignored so older and newer tiles can share the file.

use crate::geometry::{Layout, SavedPos, SavedSize};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::path::{Path, PathBuf};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AlertsOn {
    #[default]
    Screen2,
    Tile,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PauseWhen {
    Never,
    Hidden,
    #[default]
    HiddenOrFullscreen,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FullscreenScope {
    #[default]
    SameMonitor,
    AnyMonitor,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default)]
pub struct TileSettings {
    pub layout: Layout,
    /// Monitor (device name) the tile was last on; banners dock here.
    pub screen: Option<String>,
    /// Monitor for notices with `alerts_on = screen2`; `None` = the first
    /// monitor that isn't the primary one.
    pub notice_screen: Option<String>,
    pub alerts_on: AlertsOn,
    pub pause_when: PauseWhen,
    pub fullscreen_scope: FullscreenScope,
    pub always_on_top: bool,
    pub remember_position: bool,
    /// Per-layout positions (banners are computed, not saved).
    pub positions: BTreeMap<String, SavedPos>,
    /// The last non-banner layout, used when a banner is dragged off its edge.
    pub last_floating: Layout,
    /// Per-form sizes (logical px) by `form@monitor`, from free resizing.
    pub sizes: BTreeMap<String, SavedSize>,
}

impl Default for TileSettings {
    fn default() -> Self {
        Self {
            layout: Layout::Full,
            screen: None,
            notice_screen: None,
            alerts_on: AlertsOn::default(),
            pause_when: PauseWhen::default(),
            fullscreen_scope: FullscreenScope::default(),
            always_on_top: true,
            remember_position: true,
            positions: BTreeMap::new(),
            last_floating: Layout::Full,
            sizes: BTreeMap::new(),
        }
    }
}

/// Keys the UI may change with `set_tile_setting`.
pub const KEYS: [&str; 8] = [
    "layout",
    "screen",
    "notice_screen",
    "alerts_on",
    "pause_when",
    "fullscreen_scope",
    "always_on_top",
    "remember_position",
];

impl TileSettings {
    /// What `tile_settings` returns: everything except saved positions.
    pub fn public(&self) -> Value {
        let mut v = serde_json::to_value(self).unwrap_or_else(|_| json!({}));
        if let Some(o) = v.as_object_mut() {
            o.remove("positions");
            o.remove("last_floating");
            o.remove("sizes");
        }
        v
    }

    /// Change one key, checking the value. Errors are plain words for the UI.
    pub fn set(&mut self, key: &str, value: Value) -> Result<(), String> {
        fn parse<T: serde::de::DeserializeOwned>(key: &str, v: Value) -> Result<T, String> {
            serde_json::from_value(v).map_err(|_| format!("That isn't a valid value for {key}"))
        }
        fn screen(key: &str, v: Value) -> Result<Option<String>, String> {
            match v {
                Value::Null => Ok(None),
                Value::String(s) if s.is_empty() => Ok(None),
                Value::String(s) if s.len() <= 256 => Ok(Some(s)),
                _ => Err(format!("That isn't a valid value for {key}")),
            }
        }
        match key {
            "layout" => self.layout = parse(key, value)?,
            "screen" => self.screen = screen(key, value)?,
            "notice_screen" => self.notice_screen = screen(key, value)?,
            "alerts_on" => self.alerts_on = parse(key, value)?,
            "pause_when" => self.pause_when = parse(key, value)?,
            "fullscreen_scope" => self.fullscreen_scope = parse(key, value)?,
            "always_on_top" => self.always_on_top = parse(key, value)?,
            "remember_position" => {
                self.remember_position = parse(key, value)?;
                if !self.remember_position {
                    self.positions.clear();
                    self.sizes.clear();
                }
            }
            _ => return Err(format!("Unknown tile setting: {key}")),
        }
        Ok(())
    }

    pub fn position(&self, layout: Layout) -> Option<&SavedPos> {
        if !self.remember_position || layout.is_banner() {
            return None;
        }
        self.positions.get(layout.as_str())
    }

    fn size_key(layout: Layout, monitor: &str) -> String {
        format!("{}@{}", layout.as_str(), monitor)
    }

    /// The size the user gave this form on this monitor, if remembered (logical px).
    pub fn size(&self, layout: Layout, monitor: &str) -> Option<SavedSize> {
        if !self.remember_position || layout.is_banner() {
            return None;
        }
        self.sizes.get(&Self::size_key(layout, monitor)).copied()
    }

    pub fn save_size(&mut self, layout: Layout, monitor: &str, size: SavedSize) {
        if self.remember_position && !layout.is_banner() {
            self.sizes.insert(Self::size_key(layout, monitor), size);
        }
    }

    pub fn save_position(&mut self, layout: Layout, pos: SavedPos) {
        if self.remember_position && !layout.is_banner() {
            self.positions.insert(layout.as_str().to_string(), pos);
        }
    }

    /// Read the file; defaults when it is missing or unreadable.
    pub fn load(path: &Path) -> Self {
        std::fs::read_to_string(path)
            .ok()
            .and_then(|s| serde_json::from_str(&s).ok())
            .unwrap_or_default()
    }

    /// Write atomically (temp file, then rename) so a crash never leaves
    /// half a file.
    pub fn save(&self, path: &Path) -> std::io::Result<()> {
        if let Some(dir) = path.parent() {
            std::fs::create_dir_all(dir)?;
        }
        let tmp = path.with_extension("json.tmp");
        let data = serde_json::to_vec_pretty(self).map_err(std::io::Error::other)?;
        std::fs::write(&tmp, data)?;
        std::fs::rename(&tmp, path)
    }
}

/// `%LOCALAPPDATA%\Jarvis\tile-settings.json`; elsewhere (development on
/// Linux) `$XDG_DATA_HOME/Jarvis` or `~/.local/share/Jarvis`.
pub fn default_path() -> PathBuf {
    let base = std::env::var_os("LOCALAPPDATA")
        .map(PathBuf::from)
        .or_else(|| std::env::var_os("XDG_DATA_HOME").map(PathBuf::from))
        .or_else(|| std::env::var_os("HOME").map(|h| PathBuf::from(h).join(".local/share")))
        .unwrap_or_else(std::env::temp_dir);
    base.join("Jarvis").join("tile-settings.json")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geometry::Corner;

    fn tmp(name: &str) -> PathBuf {
        let dir =
            std::env::temp_dir().join(format!("jarvis-tile-test-{}-{name}", std::process::id()));
        let _ = std::fs::remove_dir_all(&dir);
        dir.join("Jarvis").join("tile-settings.json")
    }

    #[test]
    fn defaults_when_missing_or_broken() {
        let p = tmp("missing");
        assert_eq!(TileSettings::load(&p), TileSettings::default());
        std::fs::create_dir_all(p.parent().unwrap()).unwrap();
        std::fs::write(&p, "{not json").unwrap();
        assert_eq!(TileSettings::load(&p), TileSettings::default());
    }

    #[test]
    fn round_trip_and_unknown_fields() {
        let p = tmp("roundtrip");
        let mut s = TileSettings::default();
        s.set("layout", json!("pill")).unwrap();
        s.set("notice_screen", json!("\\\\.\\DISPLAY2")).unwrap();
        s.save_position(
            Layout::Pill,
            SavedPos {
                monitor: "M".into(),
                dx: 1,
                dy: 2,
                corner: Corner::BottomLeft,
            },
        );
        s.save(&p).unwrap();
        assert_eq!(TileSettings::load(&p), s);
        // A newer tile's extra field and a missing field are both fine.
        std::fs::write(&p, r#"{"layout":"compact","future":1}"#).unwrap();
        let l = TileSettings::load(&p);
        assert_eq!(l.layout, Layout::Compact);
        assert!(l.always_on_top);
    }

    #[test]
    fn set_validates() {
        let mut s = TileSettings::default();
        assert!(s.set("layout", json!("banner_top")).is_ok());
        assert!(s.set("layout", json!("huge")).is_err());
        assert!(s.set("pause_when", json!("hidden")).is_ok());
        assert!(s.set("pause_when", json!(true)).is_err());
        assert!(s.set("fullscreen_scope", json!("any_monitor")).is_ok());
        assert!(s.set("alerts_on", json!("tile")).is_ok());
        assert!(s.set("always_on_top", json!("yes")).is_err());
        assert!(s.set("screen", json!(5)).is_err());
        assert!(s.set("screen", json!("")).is_ok());
        assert_eq!(s.screen, None);
        assert!(s
            .set("positions", json!({}))
            .unwrap_err()
            .contains("Unknown"));
        assert_eq!(s.pause_when, PauseWhen::Hidden);
        assert_eq!(s.alerts_on, AlertsOn::Tile);
    }

    #[test]
    fn public_hides_positions_and_has_every_key() {
        let s = TileSettings::default();
        let v = s.public();
        assert!(v.get("positions").is_none());
        for k in KEYS {
            assert!(v.get(k).is_some(), "{k}");
        }
        assert_eq!(v["pause_when"], "hidden_or_fullscreen");
        assert_eq!(v["alerts_on"], "screen2");
    }

    #[test]
    fn positions_respect_remember_and_banners() {
        let mut s = TileSettings::default();
        let pos = SavedPos {
            monitor: "M".into(),
            dx: 0,
            dy: 0,
            corner: Corner::TopRight,
        };
        s.save_position(Layout::BannerTop, pos.clone());
        assert!(s.positions.is_empty());
        s.save_position(Layout::Full, pos.clone());
        assert!(s.position(Layout::Full).is_some());
        s.set("remember_position", json!(false)).unwrap();
        assert!(s.position(Layout::Full).is_none());
        s.save_position(Layout::Full, pos);
        assert!(s.positions.is_empty());
    }

    #[test]
    fn path_ends_in_jarvis_folder() {
        let p = default_path();
        assert!(
            p.ends_with("Jarvis/tile-settings.json") || p.ends_with("Jarvis\\tile-settings.json")
        );
    }
}
