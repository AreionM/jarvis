//! Newline-delimited JSON framing for the link.
//!
//! TCP hands us bytes in arbitrary pieces; `LineFramer` collects them and
//! returns whole lines. A line longer than `max_line` is dropped (up to its
//! newline) instead of growing the buffer without bound.

use serde_json::Value;

pub struct LineFramer {
    buf: Vec<u8>,
    max_line: usize,
    /// True while skipping the rest of an over-long line.
    skipping: bool,
    dropped: usize,
}

/// What Jarvis may send in one line. Settings with their schema are the
/// biggest messages; 1 MiB leaves plenty of room.
pub const MAX_INCOMING_LINE: usize = 1024 * 1024;

impl LineFramer {
    pub fn new(max_line: usize) -> Self {
        Self {
            buf: Vec::new(),
            max_line,
            skipping: false,
            dropped: 0,
        }
    }

    /// Number of over-long lines dropped so far.
    pub fn dropped(&self) -> usize {
        self.dropped
    }

    /// Feed bytes; returns every complete line (without the newline or a
    /// trailing `\r`). Empty lines are skipped. Invalid UTF-8 is replaced.
    pub fn push(&mut self, mut data: &[u8]) -> Vec<String> {
        let mut out = Vec::new();
        while !data.is_empty() {
            match data.iter().position(|&b| b == b'\n') {
                Some(i) => {
                    let (head, rest) = data.split_at(i);
                    data = &rest[1..];
                    if self.skipping {
                        self.skipping = false;
                        continue;
                    }
                    if self.buf.len() + head.len() > self.max_line {
                        self.buf.clear();
                        self.dropped += 1;
                        continue;
                    }
                    self.buf.extend_from_slice(head);
                    let line = std::mem::take(&mut self.buf);
                    let mut s = String::from_utf8_lossy(&line).into_owned();
                    if s.ends_with('\r') {
                        s.pop();
                    }
                    if !s.trim().is_empty() {
                        out.push(s);
                    }
                }
                None => {
                    if !self.skipping {
                        if self.buf.len() + data.len() > self.max_line {
                            self.buf.clear();
                            self.skipping = true;
                            self.dropped += 1;
                        } else {
                            self.buf.extend_from_slice(data);
                        }
                    }
                    break;
                }
            }
        }
        out
    }
}

/// Parse one line into a JSON object; anything else is ignored.
pub fn parse_message(line: &str) -> Option<Value> {
    match serde_json::from_str::<Value>(line) {
        Ok(v @ Value::Object(_)) => Some(v),
        _ => None,
    }
}

/// Serialise a message as one line, newline included.
pub fn encode(msg: &Value) -> Vec<u8> {
    let mut v = serde_json::to_vec(msg).unwrap_or_default();
    v.push(b'\n');
    v
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn whole_lines() {
        let mut f = LineFramer::new(100);
        assert_eq!(
            f.push(b"{\"a\":1}\n{\"b\":2}\n"),
            vec!["{\"a\":1}", "{\"b\":2}"]
        );
    }

    #[test]
    fn partial_reads_byte_by_byte() {
        let mut f = LineFramer::new(100);
        let input = b"{\"type\":\"event\",\"kind\":\"state\"}\r\n{\"x\":\"\xc3\xa9\"}\n";
        let mut lines = Vec::new();
        for b in input.iter() {
            lines.extend(f.push(std::slice::from_ref(b)));
        }
        assert_eq!(
            lines,
            vec!["{\"type\":\"event\",\"kind\":\"state\"}", "{\"x\":\"é\"}"]
        );
    }

    #[test]
    fn line_split_across_chunks() {
        let mut f = LineFramer::new(100);
        assert!(f.push(b"{\"a\":").is_empty());
        assert!(f.push(b"12").is_empty());
        assert_eq!(f.push(b"3}\n{\"b\""), vec!["{\"a\":123}"]);
        assert_eq!(f.push(b":1}\n"), vec!["{\"b\":1}"]);
    }

    #[test]
    fn blank_lines_skipped() {
        let mut f = LineFramer::new(100);
        assert_eq!(f.push(b"\n\r\n  \n{}\n"), vec!["{}"]);
    }

    #[test]
    fn overlong_line_dropped_then_recovers() {
        let mut f = LineFramer::new(10);
        assert!(f.push(b"0123456789abc").is_empty());
        assert!(f.push(b"more junk").is_empty());
        assert_eq!(f.push(b"end\n{\"ok\":1}\n"), vec!["{\"ok\":1}"]);
        assert_eq!(f.dropped(), 1);
        // Over-long inside one chunk, with the newline present.
        assert_eq!(f.push(b"0123456789abcdef\n{}\n"), vec!["{}"]);
        assert_eq!(f.dropped(), 2);
    }

    #[test]
    fn exactly_max_is_kept() {
        let mut f = LineFramer::new(4);
        assert_eq!(f.push(b"ab"), Vec::<String>::new());
        assert_eq!(f.push(b"cd\n"), vec!["abcd"]);
    }

    #[test]
    fn parse_only_objects() {
        assert!(parse_message("{\"type\":\"welcome\"}").is_some());
        assert!(parse_message("[1]").is_none());
        assert!(parse_message("nope").is_none());
    }

    #[test]
    fn encode_is_one_line() {
        let bytes = encode(&json!({"type":"hello","token":"a\nb"}));
        assert_eq!(bytes.iter().filter(|&&b| b == b'\n').count(), 1);
        assert_eq!(*bytes.last().unwrap(), b'\n');
    }
}
