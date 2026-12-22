//! The link client: talks to `jarvis/tilebus.py` over 127.0.0.1.
//!
//! Connects, sends `hello` with the token, then hands every message it
//! reads to a `LinkSink` (the app turns them into Tauri events). Reconnects
//! every 2 s, backing off to 10 s. Nothing here knows about Tauri, so it is
//! tested against a fake bus.

use crate::launch::LinkTarget;
use crate::ndjson::{encode, parse_message, LineFramer, MAX_INCOMING_LINE};
use crate::pending::{request_message, Pending, REQUEST_TIMEOUT};
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;
use tokio::sync::{mpsc, watch, Notify};

/// Where link messages go (the app emits them as Tauri events).
pub trait LinkSink: Send + Sync + 'static {
    /// Every message from Jarvis: welcome, event, response.
    fn message(&self, msg: &Value);
    /// The link went up (after `welcome`) or down.
    fn link(&self, up: bool);
}

/// Retry delays: 2 s, 4 s, 8 s, then 10 s; back to 2 s after a good connection.
#[derive(Clone, Debug)]
pub struct Backoff {
    base: Duration,
    max: Duration,
    next: Duration,
}

impl Backoff {
    pub fn new(base: Duration, max: Duration) -> Self {
        Self {
            base,
            max,
            next: base,
        }
    }

    pub fn standard() -> Self {
        Self::new(Duration::from_secs(2), Duration::from_secs(10))
    }

    /// The delay to wait now; doubles the following one up to `max`.
    pub fn next_delay(&mut self) -> Duration {
        let d = self.next;
        self.next = (self.next * 2).min(self.max);
        d
    }

    pub fn reset(&mut self) {
        self.next = self.base;
    }
}

const CONNECT_TIMEOUT: Duration = Duration::from_secs(2);
/// Jarvis answers hello with welcome at once; give up on a silent server.
const WELCOME_TIMEOUT: Duration = Duration::from_secs(5);

/// The `want_*` switches the shell turns off while the tile is paused.
pub const WANTS: [&str; 3] = ["want_levels", "want_now_playing", "want_readout"];

pub struct Link {
    pending: Pending,
    out: Mutex<Option<mpsc::UnboundedSender<Vec<u8>>>>,
    up: AtomicBool,
    paused: AtomicBool,
    /// What the UI last asked for each `want_*`, restored on resume/reconnect.
    wants: Mutex<BTreeMap<String, bool>>,
    timeout: Duration,
    /// Wakes a session so it closes and reconnects at once (a page reloaded
    /// and needs the welcome and backlog again).
    kick: Notify,
    kicked: AtomicBool,
}

impl Default for Link {
    fn default() -> Self {
        Self::new()
    }
}

impl Link {
    pub fn new() -> Self {
        Self::with_timeout(REQUEST_TIMEOUT)
    }

    pub fn with_timeout(timeout: Duration) -> Self {
        Self {
            pending: Pending::new(),
            out: Mutex::new(None),
            up: AtomicBool::new(false),
            paused: AtomicBool::new(false),
            wants: Mutex::new(BTreeMap::new()),
            timeout,
            kick: Notify::new(),
            kicked: AtomicBool::new(false),
        }
    }

    pub fn is_up(&self) -> bool {
        self.up.load(Ordering::SeqCst)
    }

    /// Send a request and wait for its response (or a plain-words error).
    ///
    /// `want_*` requests from the UI are remembered; while paused they are
    /// recorded but not sent (the shell sends them on resume).
    pub async fn request(&self, name: &str, args: Value) -> Result<Value, String> {
        if WANTS.contains(&name) {
            let on = args.get("on").and_then(Value::as_bool).unwrap_or(false);
            self.lock_wants().insert(name.to_string(), on);
            if self.paused.load(Ordering::SeqCst) && on {
                return Ok(json!({"deferred": true}));
            }
        }
        self.send_request(name, args).await
    }

    async fn send_request(&self, name: &str, args: Value) -> Result<Value, String> {
        if !self.is_up() {
            return Err("Jarvis is off".to_string());
        }
        let (id, rx) = self.pending.register();
        if !self.send(&request_message(id, name, args)) {
            self.pending.cancel(id);
            return Err("Jarvis is off".to_string());
        }
        self.pending.wait(id, rx, self.timeout).await
    }

    /// Fire a request without waiting (used for pause/resume switches).
    fn send_nowait(&self, name: &str, args: Value) {
        if !self.is_up() {
            return;
        }
        // Id 0 is never registered, so the response is dropped quietly.
        self.send(&request_message(0, name, args));
    }

    fn send(&self, msg: &Value) -> bool {
        let out = self.out.lock().unwrap_or_else(|e| e.into_inner());
        match out.as_ref() {
            Some(tx) => tx.send(encode(msg)).is_ok(),
            None => false,
        }
    }

    /// Pause: tell Jarvis to stop levels, now-playing polls and readouts.
    /// Resume: restore what the UI had asked for.
    pub fn set_paused(&self, paused: bool) {
        if self.paused.swap(paused, Ordering::SeqCst) == paused {
            return;
        }
        if paused {
            for name in WANTS {
                self.send_nowait(name, json!({"on": false}));
            }
        } else {
            self.restore_wants();
        }
    }

    /// Drop the current connection and reconnect straight away, so Jarvis
    /// sends `welcome` and its backlog again. No-op while down.
    pub fn reconnect(&self) {
        if self.is_up() {
            self.kicked.store(true, Ordering::SeqCst);
            self.kick.notify_waiters();
        }
    }

    pub fn is_paused(&self) -> bool {
        self.paused.load(Ordering::SeqCst)
    }

    fn restore_wants(&self) {
        let wants: Vec<(String, bool)> = self
            .lock_wants()
            .iter()
            .map(|(k, v)| (k.clone(), *v))
            .collect();
        let paused = self.is_paused();
        for (name, on) in wants {
            // While paused only "off" is worth sending.
            if !paused || !on {
                self.send_nowait(&name, json!({"on": on}));
            }
        }
    }

    fn lock_wants(&self) -> std::sync::MutexGuard<'_, BTreeMap<String, bool>> {
        self.wants.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Run forever: wait for a target, connect, read, reconnect.
    pub async fn run(
        self: Arc<Self>,
        mut target: watch::Receiver<Option<LinkTarget>>,
        sink: Arc<dyn LinkSink>,
        mut backoff: Backoff,
    ) {
        sink.link(false);
        loop {
            let current = target.borrow_and_update().clone();
            let Some(t) = current else {
                // No launch line (started by hand): wait until one arrives.
                if target.changed().await.is_err() {
                    return;
                }
                continue;
            };
            let _ = self.session(&t, sink.as_ref(), &mut backoff).await;
            if self.kicked.swap(false, Ordering::SeqCst) {
                continue;
            }
            let delay = backoff.next_delay();
            tokio::select! {
                _ = tokio::time::sleep(delay) => {}
                changed = target.changed() => if changed.is_err() { return; },
            }
        }
    }

    /// One connection, until it closes.
    async fn session(
        &self,
        t: &LinkTarget,
        sink: &dyn LinkSink,
        backoff: &mut Backoff,
    ) -> std::io::Result<()> {
        let addr = std::net::SocketAddr::from(([127, 0, 0, 1], t.port));
        let stream = tokio::time::timeout(CONNECT_TIMEOUT, TcpStream::connect(addr))
            .await
            .map_err(|_| std::io::Error::from(std::io::ErrorKind::TimedOut))??;
        let _ = stream.set_nodelay(true);
        let (mut rd, mut wr) = stream.into_split();
        // `can`: what this tile offers beyond the basics (tile/PROTOCOL.md). open_page: the briefing window.
        wr.write_all(&encode(
            &json!({"type": "hello", "token": t.token, "can": ["open_page"]}),
        ))
        .await?;

        let (tx, mut rx) = mpsc::unbounded_channel::<Vec<u8>>();
        let writer = tokio::spawn(async move {
            while let Some(bytes) = rx.recv().await {
                if wr.write_all(&bytes).await.is_err() {
                    break;
                }
            }
        });

        let mut framer = LineFramer::new(MAX_INCOMING_LINE);
        let mut buf = vec![0u8; 16 * 1024];
        let mut welcomed = false;
        let result = loop {
            let read = if welcomed {
                tokio::select! {
                    r = rd.read(&mut buf) => r,
                    _ = self.kick.notified() => break Ok(()),
                }
            } else {
                match tokio::time::timeout(WELCOME_TIMEOUT, rd.read(&mut buf)).await {
                    Ok(r) => r,
                    Err(_) => break Err(std::io::ErrorKind::TimedOut.into()),
                }
            };
            let n = match read {
                Ok(0) => break Ok(()),
                Ok(n) => n,
                Err(e) => break Err(e),
            };
            for line in framer.push(&buf[..n]) {
                let Some(msg) = parse_message(&line) else {
                    continue;
                };
                if !welcomed && msg.get("type").and_then(Value::as_str) == Some("welcome") {
                    welcomed = true;
                    backoff.reset();
                    *self.out.lock().unwrap_or_else(|e| e.into_inner()) = Some(tx.clone());
                    self.up.store(true, Ordering::SeqCst);
                    sink.link(true);
                    // Jarvis forgets our switches between connections.
                    if self.is_paused() {
                        for name in WANTS {
                            self.send_nowait(name, json!({"on": false}));
                        }
                    } else {
                        self.restore_wants();
                    }
                }
                self.pending.resolve(&msg);
                sink.message(&msg);
            }
        };

        *self.out.lock().unwrap_or_else(|e| e.into_inner()) = None;
        drop(tx);
        writer.abort();
        let was_up = self.up.swap(false, Ordering::SeqCst);
        self.pending.fail_all("The link to Jarvis closed");
        if was_up {
            sink.link(false);
        }
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use tokio::io::{AsyncBufReadExt, BufReader};
    use tokio::net::TcpListener;

    #[derive(Default)]
    struct Sink {
        msgs: Mutex<Vec<Value>>,
        links: Mutex<Vec<bool>>,
    }

    impl LinkSink for Sink {
        fn message(&self, msg: &Value) {
            self.msgs.lock().unwrap().push(msg.clone());
        }
        fn link(&self, up: bool) {
            self.links.lock().unwrap().push(up);
        }
    }

    async fn until<F: Fn() -> bool>(f: F) {
        for _ in 0..400 {
            if f() {
                return;
            }
            tokio::time::sleep(Duration::from_millis(10)).await;
        }
        panic!("condition not met in time");
    }

    #[test]
    fn backoff_doubles_to_cap_and_resets() {
        let mut b = Backoff::standard();
        let secs: Vec<u64> = (0..5).map(|_| b.next_delay().as_secs()).collect();
        assert_eq!(secs, vec![2, 4, 8, 10, 10]);
        b.reset();
        assert_eq!(b.next_delay().as_secs(), 2);
    }

    #[tokio::test]
    async fn request_without_link_fails_fast() {
        let link = Link::new();
        assert_eq!(
            link.request("ping", json!({})).await,
            Err("Jarvis is off".into())
        );
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn hello_events_requests_and_reconnect() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let link = Arc::new(Link::with_timeout(Duration::from_millis(500)));
        let sink = Arc::new(Sink::default());
        let (tx, rx) = watch::channel(Some(LinkTarget {
            port,
            token: "tok".into(),
        }));
        let backoff = Backoff::new(Duration::from_millis(20), Duration::from_millis(50));
        tokio::spawn(link.clone().run(rx, sink.clone(), backoff));

        // First connection: check hello, send welcome + an event split in two writes.
        let (sock, _) = listener.accept().await.unwrap();
        let (r, mut w) = sock.into_split();
        let mut lines = BufReader::new(r).lines();
        let hello: Value =
            serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        assert_eq!(
            hello,
            json!({"type":"hello","token":"tok","can":["open_page"]})
        );
        w.write_all(
            b"{\"type\":\"welcome\",\"seq\":3,\"version\":1}\n{\"type\":\"event\",\"kind\":",
        )
        .await
        .unwrap();
        w.write_all(b"\"state\",\"state\":\"listening\"}\n")
            .await
            .unwrap();
        until(|| sink.msgs.lock().unwrap().len() == 2).await;
        assert_eq!(*sink.links.lock().unwrap(), vec![false, true]);
        assert!(link.is_up());

        // A request round trip: answer it from the fake bus.
        let l2 = link.clone();
        let req = tokio::spawn(async move { l2.request("media", json!({"action":"next"})).await });
        let sent: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        assert_eq!(sent["name"], "media");
        assert_eq!(sent["args"], json!({"action":"next"}));
        let id = sent["id"].as_u64().unwrap();
        w.write_all(
            format!(
                "{{\"type\":\"response\",\"id\":{id},\"ok\":true,\"result\":{{\"done\":1}}}}\n"
            )
            .as_bytes(),
        )
        .await
        .unwrap();
        assert_eq!(req.await.unwrap(), Ok(json!({"done":1})));

        // An unanswered request times out.
        let l3 = link.clone();
        let req = tokio::spawn(async move { l3.request("ping", json!({})).await });
        let _ = lines.next_line().await.unwrap();
        assert!(req.await.unwrap().unwrap_err().contains("in time"));

        // Pausing turns the switches off; a want request while paused is deferred.
        link.set_paused(true);
        for name in WANTS {
            let m: Value =
                serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
            assert_eq!(m["name"], name);
            assert_eq!(m["args"], json!({"on": false}));
        }
        assert_eq!(
            link.request("want_levels", json!({"on": true})).await,
            Ok(json!({"deferred": true}))
        );
        link.set_paused(false);
        let m: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        assert_eq!(
            (m["name"].as_str(), &m["args"]),
            (Some("want_levels"), &json!({"on": true}))
        );

        // Drop the connection: link goes down, then it reconnects.
        drop(w);
        drop(lines);
        until(|| sink.links.lock().unwrap().len() == 3).await;
        assert!(!link.is_up());
        let (sock, _) = listener.accept().await.unwrap();
        let (r, mut w) = sock.into_split();
        let mut lines = BufReader::new(r).lines();
        let _hello = lines.next_line().await.unwrap();
        w.write_all(b"{\"type\":\"welcome\",\"seq\":3,\"version\":1}\n")
            .await
            .unwrap();
        until(|| sink.links.lock().unwrap().len() == 4).await;
        // The remembered switch is sent again on the new connection.
        let m: Value = serde_json::from_str(&lines.next_line().await.unwrap().unwrap()).unwrap();
        assert_eq!(
            (m["name"].as_str(), &m["args"]),
            (Some("want_levels"), &json!({"on": true}))
        );

        // A kick (page reload) reconnects at once and gets the backlog again.
        link.reconnect();
        let (sock, _) = tokio::time::timeout(Duration::from_secs(2), listener.accept())
            .await
            .expect("reconnect after kick")
            .unwrap();
        until(|| sink.links.lock().unwrap().len() == 5).await;
        let (r, mut w) = sock.into_split();
        let mut lines = BufReader::new(r).lines();
        let _hello = lines.next_line().await.unwrap();
        w.write_all(b"{\"type\":\"welcome\",\"seq\":3,\"version\":1}\n")
            .await
            .unwrap();
        until(|| sink.links.lock().unwrap().len() == 6).await;
        assert!(link.is_up());

        // No target: stays down and makes no connections.
        tx.send(None).unwrap();
        drop(w);
        until(|| sink.links.lock().unwrap().len() == 7).await;
        assert!(!link.is_up());
    }

    #[tokio::test(flavor = "multi_thread")]
    async fn refused_token_keeps_link_down() {
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let port = listener.local_addr().unwrap().port();
        let link = Arc::new(Link::new());
        let sink = Arc::new(Sink::default());
        let (_tx, rx) = watch::channel(Some(LinkTarget {
            port,
            token: "wrong".into(),
        }));
        let backoff = Backoff::new(Duration::from_millis(10), Duration::from_millis(20));
        tokio::spawn(link.clone().run(rx, sink.clone(), backoff));
        // Jarvis closes a connection with a bad token without a welcome.
        for _ in 0..2 {
            let (sock, _) = listener.accept().await.unwrap();
            drop(sock);
        }
        assert_eq!(*sink.links.lock().unwrap(), vec![false]);
        assert!(!link.is_up());
    }
}
