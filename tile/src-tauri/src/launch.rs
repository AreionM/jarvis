//! How the shell learns where Jarvis is listening.
//!
//! Jarvis starts the tile and writes one line on its stdin:
//! `{"port": 51234, "token": "..."}` (see `jarvis/tilebus.py`). The token is
//! kept in memory only. Debug builds also accept `--dev-port P --dev-token T`
//! so the shell can be run by hand against a test bus.

use serde::Deserialize;
use std::fmt;

/// Port and token for the link. `Debug` never prints the token.
#[derive(Clone, PartialEq, Eq, Deserialize)]
pub struct LinkTarget {
    pub port: u16,
    pub token: String,
}

impl fmt::Debug for LinkTarget {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.debug_struct("LinkTarget")
            .field("port", &self.port)
            .field("token", &"<hidden>")
            .finish()
    }
}

/// Longest launch line we accept; anything longer is not from Jarvis.
pub const MAX_LAUNCH_LINE: usize = 4096;

/// Parse the stdin launch line. `None` for an empty, malformed or
/// unreasonable line (the tile then shows "Jarvis is off").
pub fn parse_launch_line(line: &str) -> Option<LinkTarget> {
    let line = line.trim();
    if line.is_empty() || line.len() > MAX_LAUNCH_LINE {
        return None;
    }
    // Only an object: serde would also accept `[port, token]`.
    let value: serde_json::Value = serde_json::from_str(line).ok()?;
    if !value.is_object() {
        return None;
    }
    valid(serde_json::from_value(value).ok()?)
}

/// Parse `--dev-port P --dev-token T` (also `--dev-port=P`). Only called in
/// debug builds.
pub fn parse_dev_args<I, S>(args: I) -> Option<LinkTarget>
where
    I: IntoIterator<Item = S>,
    S: AsRef<str>,
{
    let mut port: Option<u16> = None;
    let mut token: Option<String> = None;
    let mut it = args.into_iter();
    while let Some(arg) = it.next() {
        let arg = arg.as_ref();
        let (key, inline) = match arg.split_once('=') {
            Some((k, v)) => (k, Some(v.to_string())),
            None => (arg, None),
        };
        let mut value = || {
            inline
                .clone()
                .or_else(|| it.next().map(|v| v.as_ref().to_string()))
        };
        match key {
            "--dev-port" => port = value().and_then(|v| v.parse().ok()),
            "--dev-token" => token = value(),
            _ => {}
        }
    }
    valid(LinkTarget {
        port: port?,
        token: token?,
    })
}

fn valid(t: LinkTarget) -> Option<LinkTarget> {
    if t.port == 0 || t.token.is_empty() || t.token.len() > 512 {
        return None;
    }
    Some(t)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_launch_line() {
        let t = parse_launch_line("{\"port\": 51234, \"token\": \"abc\"}\n").unwrap();
        assert_eq!(t.port, 51234);
        assert_eq!(t.token, "abc");
    }

    #[test]
    fn crlf_and_spaces_are_fine() {
        assert!(parse_launch_line("  {\"port\":1,\"token\":\"t\"}\r\n").is_some());
    }

    #[test]
    fn extra_fields_are_ignored() {
        assert!(parse_launch_line(r#"{"port":5,"token":"t","v":1}"#).is_some());
    }

    #[test]
    fn bad_lines_mean_link_down() {
        for bad in [
            "",
            "\n",
            "hello",
            "{}",
            r#"{"port":0,"token":"t"}"#,
            r#"{"port":70000,"token":"t"}"#,
            r#"{"port":5,"token":""}"#,
            r#"{"port":"5","token":"t"}"#,
            r#"[5,"t"]"#,
        ] {
            assert!(parse_launch_line(bad).is_none(), "{bad:?}");
        }
        let long = format!(r#"{{"port":5,"token":"{}"}}"#, "x".repeat(5000));
        assert!(parse_launch_line(&long).is_none());
    }

    #[test]
    fn debug_hides_token() {
        let t = parse_launch_line(r#"{"port":5,"token":"secret"}"#).unwrap();
        assert!(!format!("{t:?}").contains("secret"));
    }

    #[test]
    fn dev_args() {
        let t = parse_dev_args(["tile.exe", "--dev-port", "4000", "--dev-token", "x"]).unwrap();
        assert_eq!((t.port, t.token.as_str()), (4000, "x"));
        let t = parse_dev_args(["--dev-token=y", "--dev-port=4001"]).unwrap();
        assert_eq!((t.port, t.token.as_str()), (4001, "y"));
        assert!(parse_dev_args(["--dev-port", "4000"]).is_none());
        assert!(parse_dev_args(["--dev-port", "nope", "--dev-token", "x"]).is_none());
        assert!(parse_dev_args(Vec::<String>::new()).is_none());
    }
}
