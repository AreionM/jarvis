//! Matching requests to responses on the link.
//!
//! Each `bus_request` gets a fresh id; the response with that id completes
//! it. Unanswered requests fail after a timeout, and all fail at once when
//! the link drops.

use serde_json::Value;
use std::collections::HashMap;
use std::sync::Mutex;
use std::time::Duration;
use tokio::sync::oneshot;

pub const REQUEST_TIMEOUT: Duration = Duration::from_secs(5);

pub type Reply = Result<Value, String>;

#[derive(Default)]
pub struct Pending {
    inner: Mutex<Inner>,
}

#[derive(Default)]
struct Inner {
    next_id: u64,
    waiting: HashMap<u64, oneshot::Sender<Reply>>,
}

impl Pending {
    pub fn new() -> Self {
        Self::default()
    }

    /// Reserve an id and a receiver for its reply.
    pub fn register(&self) -> (u64, oneshot::Receiver<Reply>) {
        let (tx, rx) = oneshot::channel();
        let mut inner = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        inner.next_id = inner.next_id.wrapping_add(1).max(1);
        let id = inner.next_id;
        inner.waiting.insert(id, tx);
        (id, rx)
    }

    /// Forget a request (timed out or never sent).
    pub fn cancel(&self, id: u64) {
        self.lock().waiting.remove(&id);
    }

    /// If `msg` is a response to a waiting request, complete it and return
    /// true. Responses with unknown ids (late, after a timeout) are dropped.
    pub fn resolve(&self, msg: &Value) -> bool {
        if msg.get("type").and_then(Value::as_str) != Some("response") {
            return false;
        }
        let Some(id) = msg.get("id").and_then(Value::as_u64) else {
            return false;
        };
        let Some(tx) = self.lock().waiting.remove(&id) else {
            return false;
        };
        let reply = if msg.get("ok").and_then(Value::as_bool) == Some(true) {
            Ok(msg.get("result").cloned().unwrap_or(Value::Null))
        } else {
            Err(msg
                .get("error")
                .and_then(Value::as_str)
                .unwrap_or("Jarvis couldn't do that")
                .to_string())
        };
        let _ = tx.send(reply);
        true
    }

    /// Fail everything still waiting (the link dropped).
    pub fn fail_all(&self, reason: &str) {
        let waiting: Vec<_> = self.lock().waiting.drain().collect();
        for (_, tx) in waiting {
            let _ = tx.send(Err(reason.to_string()));
        }
    }

    pub fn len(&self) -> usize {
        self.lock().waiting.len()
    }

    pub fn is_empty(&self) -> bool {
        self.len() == 0
    }

    /// Wait for the reply to `id`, failing after `timeout`.
    pub async fn wait(&self, id: u64, rx: oneshot::Receiver<Reply>, timeout: Duration) -> Reply {
        match tokio::time::timeout(timeout, rx).await {
            Ok(Ok(reply)) => reply,
            Ok(Err(_)) => Err("The link to Jarvis closed".to_string()),
            Err(_) => {
                self.cancel(id);
                Err("Jarvis didn't answer in time".to_string())
            }
        }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Inner> {
        self.inner.lock().unwrap_or_else(|e| e.into_inner())
    }
}

/// The request line for the link.
pub fn request_message(id: u64, name: &str, args: Value) -> Value {
    let args = if args.is_object() {
        args
    } else {
        Value::Object(Default::default())
    };
    serde_json::json!({"type": "request", "id": id, "name": name, "args": args})
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[tokio::test]
    async fn matches_by_id_out_of_order() {
        let p = Pending::new();
        let (a, ra) = p.register();
        let (b, rb) = p.register();
        assert_ne!(a, b);
        assert!(p.resolve(&json!({"type":"response","id":b,"ok":true,"result":{"n":2}})));
        assert!(p.resolve(&json!({"type":"response","id":a,"ok":false,"error":"Nope"})));
        assert_eq!(p.wait(b, rb, REQUEST_TIMEOUT).await, Ok(json!({"n":2})));
        assert_eq!(
            p.wait(a, ra, REQUEST_TIMEOUT).await,
            Err("Nope".to_string())
        );
        assert!(p.is_empty());
    }

    #[tokio::test]
    async fn ignores_non_responses_and_unknown_ids() {
        let p = Pending::new();
        let (id, _rx) = p.register();
        assert!(!p.resolve(&json!({"type":"event","id":id})));
        assert!(!p.resolve(&json!({"type":"response","id":id+100,"ok":true})));
        assert!(!p.resolve(&json!({"type":"response","id":null,"ok":false,"error":"Not JSON"})));
        assert_eq!(p.len(), 1);
    }

    #[tokio::test]
    async fn missing_result_is_null_and_missing_error_has_text() {
        let p = Pending::new();
        let (a, ra) = p.register();
        let (b, rb) = p.register();
        p.resolve(&json!({"type":"response","id":a,"ok":true}));
        p.resolve(&json!({"type":"response","id":b,"ok":false}));
        assert_eq!(p.wait(a, ra, REQUEST_TIMEOUT).await, Ok(Value::Null));
        assert!(p.wait(b, rb, REQUEST_TIMEOUT).await.unwrap_err().len() > 3);
    }

    #[tokio::test(start_paused = true)]
    async fn times_out_and_forgets() {
        let p = Pending::new();
        let (id, rx) = p.register();
        let err = p.wait(id, rx, REQUEST_TIMEOUT).await.unwrap_err();
        assert!(err.contains("in time"));
        assert!(p.is_empty());
        // A late answer is dropped quietly.
        assert!(!p.resolve(&json!({"type":"response","id":id,"ok":true})));
    }

    #[tokio::test]
    async fn fail_all_on_disconnect() {
        let p = Pending::new();
        let (a, ra) = p.register();
        let (b, rb) = p.register();
        p.fail_all("Jarvis is off");
        assert_eq!(
            p.wait(a, ra, REQUEST_TIMEOUT).await,
            Err("Jarvis is off".into())
        );
        assert_eq!(
            p.wait(b, rb, REQUEST_TIMEOUT).await,
            Err("Jarvis is off".into())
        );
    }

    #[test]
    fn request_shape() {
        let m = request_message(7, "media", json!({"action":"next"}));
        assert_eq!(
            m,
            json!({"type":"request","id":7,"name":"media","args":{"action":"next"}})
        );
        assert_eq!(request_message(1, "ping", Value::Null)["args"], json!({}));
    }
}
