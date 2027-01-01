//! Agent 1.2. A separate, authenticated loopback client. No v1 fallback.
//! The socket thread never takes the game thread's mailbox lock.

use std::fs::File;
use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::{Ipv4Addr, SocketAddrV4, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{sync_channel, Receiver, SyncSender, TryRecvError};
use std::sync::{Arc, Mutex, OnceLock};
use std::time::{Duration, Instant};

use serde::de::{self, Deserialize, Deserializer, MapAccess, SeqAccess, Visitor};
use serde_json::{json, Value};

const CONTRACT: &str = "1.2";
const MAX_LINE: usize = 65_536;
const CAPACITY: usize = 128;
const HANDSHAKE: Duration = Duration::from_secs(5);
const LEASE: Duration = Duration::from_secs(2);
const RECONNECT: Duration = Duration::from_secs(2);

pub(crate) struct Batch {
    pub session_id: String,
    pub active: bool,
    pub slots: u16,
    pub lease_seq: u64,
    pub messages: Vec<Value>,
}

struct Link {
    session_id: String,
    slots: u16,
    open: Arc<AtomicBool>,
    outgoing: SyncSender<Value>,
    active: bool,
    lease_seq: u64,
    expires: Option<Instant>,
}

impl Link {
    fn expire(&mut self, now: Instant) {
        if self.expires.is_some_and(|deadline| now >= deadline) {
            self.active = false;
            self.lease_seq += 1;
            self.expires = None;
        }
    }

    fn renew(&mut self, active: bool, received: Instant) {
        // A pause and a new lease can both occur between two game frames.
        self.expire(received);
        if self.active != active {
            self.lease_seq += 1;
            self.active = active;
        }
        self.expires = Some(received + LEASE);
    }
}

enum Update {
    Connected(Link),
    Lease(bool, Instant),
    Message(Value),
}

struct Mailbox {
    updates: Receiver<Update>,
    current: Option<Link>,
}

impl Mailbox {
    fn poll(&mut self) -> Option<Batch> {
        let mut messages = Vec::new();
        // A continuously refilled queue must not monopolize a game frame.
        for _ in 0..=CAPACITY {
            match self.updates.try_recv() {
                Ok(Update::Connected(link)) => {
                    messages.clear();
                    self.current = Some(link);
                }
                Ok(Update::Lease(active, received)) => {
                    if let Some(link) = &mut self.current {
                        link.renew(active, received);
                    }
                }
                Ok(Update::Message(msg)) => messages.push(msg),
                Err(TryRecvError::Empty) => {
                    let link = self.current.as_mut()?;
                    if !link.open.load(Ordering::Acquire) {
                        break;
                    }
                    link.expire(Instant::now());
                    return Some(Batch {
                        session_id: link.session_id.clone(),
                        slots: link.slots,
                        active: link.active,
                        lease_seq: link.lease_seq,
                        messages,
                    });
                }
                Err(TryRecvError::Disconnected) => break,
            }
        }
        self.disconnect();
        None
    }

    fn disconnect(&mut self) {
        if let Some(link) = self.current.take() {
            link.open.store(false, Ordering::Release);
        }
    }

    fn send(&mut self, session: &str, msg: Value) {
        if let Some(link) = &self.current {
            if link.session_id == session
                && link.open.load(Ordering::Acquire)
                && link.outgoing.try_send(msg).is_err()
            {
                // Never silently discard a receipt or continue a partial stream.
                self.disconnect();
            }
        }
    }
}

static MAILBOX: OnceLock<Mutex<Mailbox>> = OnceLock::new();

pub(crate) fn poll() -> Option<Batch> {
    MAILBOX.get()?.lock().ok()?.poll()
}

pub(crate) fn send(session: &str, msg: Value) {
    if let Some(mut mailbox) = MAILBOX.get().and_then(|m| m.lock().ok()) {
        mailbox.send(session, msg);
    }
}

fn loopback(addr: &str) -> Option<SocketAddrV4> {
    addr.parse::<SocketAddrV4>()
        .ok()
        .filter(|a| *a.ip() == Ipv4Addr::LOCALHOST && a.port() != 0)
}

pub(crate) fn start(addr: String, dir: PathBuf) {
    let Some(addr) = loopback(&addr) else {
        log::warn!("Agent v2 requires 127.0.0.1 and a nonzero port");
        return;
    };
    let (tx, updates) = sync_channel(CAPACITY);
    if MAILBOX
        .set(Mutex::new(Mailbox {
            updates,
            current: None,
        }))
        .is_err()
    {
        return;
    }
    std::thread::spawn(move || {
        let mut previous = None;
        loop {
            let error = connect(addr, &dir, &tx).err().map(|e| e.kind());
            if error != previous {
                if let Some(kind) = error {
                    log::warn!("Agent v2 link failed ({kind:?}), retrying. Check game.key and v2 Bridge. Legacy IPC is unsupported.");
                }
                previous = error;
            }
            std::thread::sleep(RECONNECT);
        }
    });
}

fn invalid() -> io::Error {
    io::ErrorKind::InvalidData.into()
}

fn connect(addr: SocketAddrV4, dir: &Path, tx: &SyncSender<Update>) -> io::Result<()> {
    let mut text = String::new();
    File::open(dir.join("game.key"))?
        .take(67)
        .read_to_string(&mut text)?;
    if text.len() > 66 {
        return Err(invalid());
    }
    let key = unhex(&text.trim_end_matches(['\r', '\n']).to_ascii_lowercase())?;
    let stream = TcpStream::connect_timeout(&addr.into(), Duration::from_secs(1))?;
    let deadline = Instant::now() + HANDSHAKE;
    stream.set_nodelay(true)?;
    stream.set_write_timeout(Some(Duration::from_millis(250)))?;
    stream.set_read_timeout(Some(Duration::from_millis(15)))?;
    let mut reader = BufReader::new(stream);
    let session = random_session()?;
    write_line(reader.get_mut(), &hello(&session))?;
    let welcome = handshake_line(&mut reader, deadline)?;
    if !reader.buffer().is_empty() {
        // The Bridge must wait for our proof before sending the first lease.
        return Err(invalid());
    }
    let ready = authenticate(&welcome, &session, &key)?;
    write_line(reader.get_mut(), &ready)?;
    // First lease is the Bridge's acknowledgement of our proof, even in read-only mode.
    let mut first = handshake_line(&mut reader, deadline)?;
    let slots = take_slots(&mut first)?;
    let active = parse_lease(&first, &session)?;
    let open = Arc::new(AtomicBool::new(true));
    let (outgoing, rx) = sync_channel(CAPACITY);
    let mut link = Link {
        session_id: session.clone(),
        slots,
        open: open.clone(),
        outgoing,
        active: false,
        lease_seq: 0,
        expires: None,
    };
    link.renew(active, Instant::now());
    tx.try_send(Update::Connected(link))
        .map_err(|_| invalid())?;
    log::info!("Agent v2 connected to {addr}");
    let result = exchange(&mut reader, &session, &open, tx, rx);
    // Out-of-band invalidation also works when the incoming queue is full.
    open.store(false, Ordering::Release);
    log::info!("Agent v2 disconnected");
    result
}

fn exchange(
    reader: &mut BufReader<TcpStream>,
    session: &str,
    open: &AtomicBool,
    tx: &SyncSender<Update>,
    rx: Receiver<Value>,
) -> io::Result<()> {
    let mut partial = Vec::new();
    while open.load(Ordering::Acquire) {
        for msg in rx.try_iter().take(CAPACITY) {
            if !open.load(Ordering::Acquire) {
                return Ok(());
            }
            write_line(reader.get_mut(), &msg)?;
        }
        loop {
            if let Some(msg) = read_line(reader, &mut partial)? {
                let update = dispatch(msg, session)?;
                tx.try_send(update).map_err(|_| invalid())?;
            }
            if reader.buffer().is_empty() {
                break;
            }
        }
    }
    Ok(())
}

fn dispatch(msg: Value, session: &str) -> io::Result<Update> {
    let fields = msg.as_object().ok_or_else(invalid)?.len();
    if msg["v"] != 2 {
        return Err(invalid());
    }
    match msg["type"].as_str() {
        Some("lease") => Ok(Update::Lease(parse_lease(&msg, session)?, Instant::now())),
        // Only forward requests that can receive a reply. The game checks
        // command contexts, arguments and grants before execution.
        Some("command") if fields == 3 && request_id(&msg["call"]["arguments"]["request_id"]) => {
            if let Some(key) = msg["call"]["arguments"]["request_id"].as_str() {
                crate::agent_timing::request("receive", key);
            }
            Ok(Update::Message(msg))
        }
        Some("query")
            if fields == 4 && msg["session_id"] == session && request_id(&msg["request_id"]) =>
        {
            Ok(Update::Message(msg))
        }
        _ => Err(invalid()),
    }
}

fn request_id(value: &Value) -> bool {
    value.as_str().is_some_and(|id| {
        (1..=64).contains(&id.len())
            && id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
    })
}

// The Bridge's configured subset is immutable for this connection. Only
// intersect it with the local grant, never treat the remote list as authority.
fn take_slots(first: &mut Value) -> io::Result<u16> {
    let slots = first.as_object_mut().and_then(|m| m.remove("slots")).ok_or_else(invalid)?;
    let mut mask = 0u16;
    for slot in slots.as_array().ok_or_else(invalid)? {
        let n = slot.as_u64().filter(|n| (1..=10).contains(n)).ok_or_else(invalid)?;
        if mask & (1 << n) != 0 {
            return Err(invalid());
        }
        mask |= 1 << n;
    }
    Ok(mask)
}

fn parse_lease(msg: &Value, session: &str) -> io::Result<bool> {
    if msg.as_object().is_some_and(|m| m.len() == 5)
        && msg["v"] == 2
        && msg["type"] == "lease"
        && msg["session_id"] == session
        && msg["controller_id"] == "local_role"
    {
        return msg["active"].as_bool().ok_or_else(invalid);
    }
    Err(invalid())
}

fn write_line(writer: &mut impl Write, msg: &Value) -> io::Result<()> {
    let mut bytes = serde_json::to_vec(msg)?;
    if bytes.len() > MAX_LINE {
        return Err(invalid());
    }
    bytes.push(b'\n');
    writer.write_all(&bytes)
}

fn handshake_line(reader: &mut impl BufRead, deadline: Instant) -> io::Result<Value> {
    let mut partial = Vec::new();
    while Instant::now() < deadline {
        if let Some(msg) = read_line(reader, &mut partial)? {
            if Instant::now() < deadline {
                return Ok(msg);
            }
            break;
        }
    }
    Err(io::ErrorKind::TimedOut.into())
}

/// Consume at most one buffer per step. A partial line survives read timeouts,
/// but never a socket replacement or a parse error.
fn read_line(reader: &mut impl BufRead, partial: &mut Vec<u8>) -> io::Result<Option<Value>> {
    let block = match reader.fill_buf() {
        Ok([]) => return Err(io::ErrorKind::UnexpectedEof.into()),
        Ok(block) => block,
        Err(e)
            if matches!(
                e.kind(),
                io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted
            ) =>
        {
            return Ok(None)
        }
        Err(e) => return Err(e),
    };
    let lf = block.iter().position(|&b| b == b'\n');
    let count = lf.unwrap_or(block.len());
    if partial.len() + count > MAX_LINE {
        return Err(invalid());
    }
    partial.extend_from_slice(&block[..count]);
    reader.consume(count + usize::from(lf.is_some()));
    if lf.is_none() {
        return Ok(None);
    }
    let Checked(msg) = serde_json::from_slice(partial).map_err(|_| invalid())?;
    partial.clear();
    Ok(Some(msg))
}

// Value's default deserializer overwrites duplicate keys. Reject them at every
// level, including escaped spellings. Only a weighted policy has a null enemy_id.
struct Checked(Value);

impl<'de> Deserialize<'de> for Checked {
    fn deserialize<D: Deserializer<'de>>(d: D) -> Result<Self, D::Error> {
        struct Strict;
        impl<'de> Visitor<'de> for Strict {
            type Value = Checked;
            fn expecting(&self, f: &mut std::fmt::Formatter) -> std::fmt::Result {
                f.write_str("Agent v2 input")
            }
            fn visit_map<M: MapAccess<'de>>(self, mut map: M) -> Result<Checked, M::Error> {
                let mut fields = serde_json::Map::new();
                while let Some(key) = map.next_key::<String>()? {
                    if fields.len() >= 8 || fields.contains_key(&key) {
                        return Err(de::Error::custom("oversized object or duplicate key"));
                    }
                    let value = map.next_value::<Checked>()?.0;
                    if value.is_null() && key != "enemy_id" {
                        return Err(de::Error::custom("unexpected null"));
                    }
                    fields.insert(key, value);
                }
                Ok(Checked(Value::Object(fields)))
            }
            fn visit_seq<S: SeqAccess<'de>>(self, mut seq: S) -> Result<Checked, S::Error> {
                let mut items = Vec::new();
                while let Some(Checked(item)) = seq.next_element()? {
                    if items.len() >= 10 || item.is_null() {
                        return Err(de::Error::custom("too many targets"));
                    }
                    items.push(item);
                }
                Ok(Checked(Value::Array(items)))
            }
            fn visit_unit<E: de::Error>(self) -> Result<Checked, E> {
                Ok(Checked(Value::Null))
            }
            fn visit_str<E: de::Error>(self, s: &str) -> Result<Checked, E> {
                Ok(Checked(Value::from(s)))
            }
            fn visit_bool<E: de::Error>(self, b: bool) -> Result<Checked, E> {
                Ok(Checked(Value::from(b)))
            }
            fn visit_u64<E: de::Error>(self, n: u64) -> Result<Checked, E> {
                Ok(Checked(Value::from(n)))
            }
            fn visit_i64<E: de::Error>(self, n: i64) -> Result<Checked, E> {
                Ok(Checked(Value::from(n)))
            }
        }
        d.deserialize_any(Strict)
    }
}

fn hello(session: &str) -> Value {
    json!({"v":2, "type":"hello", "contract":CONTRACT, "session_id":session, "scoped":true})
}

fn authenticate(msg: &Value, session: &str, key: &[u8; 32]) -> io::Result<Value> {
    if !msg.as_object().is_some_and(|m| m.len() == 6)
        || msg["v"] != 2
        || msg["type"] != "welcome"
        || msg["contract"] != CONTRACT
        || msg["session_id"] != session
    {
        return Err(invalid());
    }
    let nonce = msg["nonce"].as_str().ok_or_else(invalid)?;
    let supplied = unhex(msg["proof"].as_str().ok_or_else(invalid)?)?;
    if !lower_hex(nonce, 32) || !proof_equal(&supplied, &proof(key, "bridge", session, nonce)?) {
        return Err(invalid());
    }
    let proof = hex(&proof(key, "game", session, nonce)?);
    Ok(json!({"v":2, "type":"ready", "session_id":session, "proof":proof}))
}

fn lower_hex(text: &str, length: usize) -> bool {
    text.len() == length && text.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn unhex(text: &str) -> io::Result<[u8; 32]> {
    if !lower_hex(text, 64) {
        return Err(invalid());
    }
    let mut bytes = [0; 32];
    for (i, byte) in bytes.iter_mut().enumerate() {
        *byte = u8::from_str_radix(&text[i * 2..i * 2 + 2], 16).map_err(|_| invalid())?;
    }
    Ok(bytes)
}

fn hex(bytes: &[u8]) -> String {
    bytes.iter().map(|b| format!("{b:02x}")).collect()
}

// Windows 10+ CNG, using the SHA-256 HMAC pseudo-handle from bcrypt.h.
#[link(name = "bcrypt")]
extern "system" {
    fn BCryptGenRandom(alg: *mut std::ffi::c_void, buf: *mut u8, len: u32, flags: u32) -> i32;
    fn BCryptHash(
        alg: *mut std::ffi::c_void,
        secret: *const u8,
        secret_len: u32,
        input: *const u8,
        input_len: u32,
        output: *mut u8,
        output_len: u32,
    ) -> i32;
}

fn random_session() -> io::Result<String> {
    const BCRYPT_USE_SYSTEM_PREFERRED_RNG: u32 = 2;
    let mut id = [0; 16];
    // SAFETY: the system RNG accepts a null handle and fills this exact buffer.
    let status = unsafe {
        BCryptGenRandom(
            std::ptr::null_mut(),
            id.as_mut_ptr(),
            id.len() as u32,
            BCRYPT_USE_SYSTEM_PREFERRED_RNG,
        )
    };
    if status < 0 {
        return Err(invalid());
    }
    Ok(hex(&id))
}

fn proof(key: &[u8; 32], side: &str, session: &str, nonce: &str) -> io::Result<[u8; 32]> {
    const BCRYPT_HMAC_SHA256_ALG_HANDLE: usize = 0xb1;
    let input = format!("ER-Echo/{CONTRACT}|{side}|{session}|{nonce}");
    let mut result = [0; 32];
    // SAFETY: all buffers live for the entire synchronous call; output is 32 bytes.
    let status = unsafe {
        BCryptHash(
            BCRYPT_HMAC_SHA256_ALG_HANDLE as *mut _,
            key.as_ptr(),
            key.len() as u32,
            input.as_ptr(),
            input.len() as u32,
            result.as_mut_ptr(),
            result.len() as u32,
        )
    };
    if status < 0 {
        return Err(invalid());
    }
    Ok(result)
}

fn proof_equal(a: &[u8; 32], b: &[u8; 32]) -> bool {
    use std::arch::x86_64::{_mm_and_si128, _mm_cmpeq_epi8, _mm_loadu_si128, _mm_movemask_epi8};
    // SAFETY: x86-64 guarantees SSE2. Compare both complete halves with fixed
    // width operations; there is no early exit at the first mismatching byte.
    unsafe {
        let load = |s: &[u8; 32], offset| _mm_loadu_si128(s.as_ptr().add(offset).cast());
        let lo = _mm_cmpeq_epi8(load(a, 0), load(b, 0));
        let hi = _mm_cmpeq_epi8(load(a, 16), load(b, 16));
        _mm_movemask_epi8(_mm_and_si128(lo, hi)) == 0xffff
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn fixture() -> Value {
        serde_json::from_str(include_str!("../../tests/fixtures/agent/v1.json")).unwrap()
    }

    fn link(id: &str) -> (Link, Receiver<Value>) {
        let (outgoing, rx) = sync_channel(1);
        (
            Link {
                session_id: id.into(),
                slots: 1 << 2,
                open: Arc::new(AtomicBool::new(true)),
                outgoing,
                active: false,
                lease_seq: 0,
                expires: None,
            },
            rx,
        )
    }

    #[test]
    fn handshake_verifies_both_roles_and_order() {
        let handshake: Value =
            serde_json::from_str(include_str!("../../tests/fixtures/agent/handshake12.json"))
                .unwrap();
        let key = unhex(handshake["test_key_hex"].as_str().unwrap()).unwrap();
        let lines = &handshake["lines"];
        let session = lines[0]["session_id"].as_str().unwrap();
        let mut greeting = lines[0].clone();
        greeting["scoped"] = json!(true);
        assert_eq!(hello(session), greeting);
        let mut lease = lines[3].clone();
        lease["slots"] = json!([2, 10]);
        assert_eq!(take_slots(&mut lease).unwrap(), (1 << 2) | (1 << 10));
        assert_eq!(lease, lines[3]);
        for bad in [json!([0]),json!([2,2]),json!([11]),json!([true]),json!(null)] {
            lease["slots"] = bad;
            assert!(take_slots(&mut lease).is_err());
        }
        assert_eq!(authenticate(&lines[1], session, &key).unwrap(), lines[2]);
        assert!(parse_lease(&lines[3], session).unwrap());
        assert!(parse_lease(&lines[3], "other").is_err());
        assert!(dispatch(lines[1].clone(), session).is_err());
        assert!(authenticate(&lines[2], session, &key).is_err());
        assert!(authenticate(&lines[1], "other", &key).is_err());
        for (field, value) in [
            ("v", json!(1)),
            ("contract", json!("1.0")),
            ("contract", json!("1.1")),
            ("contract", json!("2.0")),
            ("proof", lines[2]["proof"].clone()),
            ("proof", json!("0".repeat(64))),
            ("nonce", json!("A".repeat(32))),
            ("extra", json!(true)),
        ] {
            let mut msg = lines[1].clone();
            msg[field] = value;
            assert!(authenticate(&msg, session, &key).is_err());
        }
        let mut lease = lines[3].clone();
        lease["active"] = json!(false);
        assert!(!parse_lease(&lease, session).unwrap());
        lease["controller_id"] = json!("other");
        assert!(parse_lease(&lease, session).is_err());
    }

    #[test]
    fn fresh_sessions_and_loopback_only() {
        let first = random_session().unwrap();
        assert!(lower_hex(&first, 32));
        assert_ne!(first, random_session().unwrap());
        assert!(loopback("127.0.0.1:7811").is_some());
        for addr in [
            "localhost:7811",
            "127.0.0.2:7811",
            "127.0.0.1:0",
            "0.0.0.0:7811",
        ] {
            assert!(loopback(addr).is_none());
        }
        let expected = [0; 32];
        assert!(proof_equal(&expected, &expected));
        for i in 0..32 {
            let mut bad = expected;
            bad[i] = 1;
            assert!(!proof_equal(&expected, &bad));
        }
    }

    #[test]
    fn split_coalesced_and_bounded_frames() {
        let session = "a".repeat(32);
        let query = json!({"v":2, "type":"query", "session_id":session, "request_id":"ask"});
        assert!(dispatch(query.clone(), "other").is_err());
        let mut bytes = Vec::new();
        write_line(&mut bytes, &query).unwrap();
        write_line(&mut bytes, &query).unwrap();
        for capacity in [1, 7, bytes.len()] {
            let mut reader = BufReader::with_capacity(capacity, bytes.as_slice());
            let deadline = Instant::now() + HANDSHAKE;
            for _ in 0..2 {
                let msg = handshake_line(&mut reader, deadline).unwrap();
                assert_eq!(msg, query);
                assert!(matches!(dispatch(msg, &session), Ok(Update::Message(_))));
            }
            assert!(handshake_line(&mut reader, deadline).is_err());
        }
        let full = format!("{{}}{}\n", " ".repeat(MAX_LINE - 2));
        assert_eq!(
            read_line(&mut full.as_bytes(), &mut Vec::new()).unwrap(),
            Some(json!({}))
        );
        let overflow = format!(" {full}{{}}\n");
        assert!(read_line(&mut overflow.as_bytes(), &mut Vec::new()).is_err());
        assert!(handshake_line(&mut bytes.as_slice(), Instant::now()).is_err());
    }

    #[test]
    fn m0_commands_and_queries_reach_the_game_unchanged() {
        let fixture = fixture();
        let mut commands = 0;
        let mut queries = 0;
        for case in fixture["cases"].as_array().unwrap() {
            for step in case["steps"].as_array().unwrap() {
                let sent = &step["send"];
                if sent.is_null() {
                    continue;
                }
                let mut bytes = Vec::new();
                write_line(&mut bytes, sent).unwrap();
                let parsed = read_line(&mut bytes.as_slice(), &mut Vec::new())
                    .unwrap()
                    .unwrap();
                let session = match sent["type"].as_str() {
                    Some("query") => {
                        queries += 1;
                        &sent["session_id"]
                    }
                    Some("command") => {
                        commands += 1;
                        &sent["call"]["arguments"]["context"]["session_id"]
                    }
                    _ => panic!("unexpected M0 input"),
                };
                match dispatch(parsed, session.as_str().unwrap()).unwrap() {
                    Update::Message(msg) => assert_eq!(msg, *sent),
                    _ => panic!("unexpected control message"),
                }
            }
        }
        assert!(commands > 0 && queries > 0);
    }

    #[test]
    fn focus_policy_survives_the_same_strict_transport_as_a_game_command() {
        let frame: Value =
            serde_json::from_str(include_str!("../../tests/fixtures/agent/m2.snapshot.json"))
                .unwrap();
        let f = &frame["frame"];
        let session = f["context"]["session_id"].as_str().unwrap();
        for (mode, enemy) in [
            ("weights", Value::Null),
            ("force", json!("T7")),
            ("prefer", json!("T7")),
        ] {
            let policy = json!({"mode":mode,"enemy_id":enemy,"protect":70,"assist":30,"finish":25,"spread":45,"hold_ms":1200,"chase_m":22});
            let msg = json!({"type":"command","v":2,"call":{"tool":"focus","arguments":{
                "context":f["context"],"request_id":"tactic","targets":f["grants"],"ttl_ms":9000,"policy":policy}}});
            let line = format!("{msg}\n");
            let decoded = read_line(&mut line.as_bytes(), &mut Vec::new())
                .unwrap()
                .unwrap();
            assert_eq!(decoded, msg);
            assert!(matches!(dispatch(decoded, session), Ok(Update::Message(_))));
        }
        for bad in [
            r#"{"enemy_id":null,"enemy_id":"T1"}"#,
            r#"{"targets":[null]}"#,
            r#"{"mode":null}"#,
        ] {
            assert!(serde_json::from_str::<Checked>(bad).is_err());
        }
    }

    #[test]
    fn bad_inputs_cannot_be_reinterpreted_as_commands() {
        for bad in [
            b"{\"v\":1,\"v\":2}\n".as_slice(),
            b"{\"call\":{\"a\":1,\"\\u0061\":2}}\n",
            b"{\"v\":2.0}\n",
            b"{\"v\":1e999}\n",
            b"{\"v\":\"\xFF\"}\n",
            b"{}{}\n",
            b"\n",
        ] {
            assert!(read_line(&mut &*bad, &mut Vec::new()).is_err());
        }
        assert!(dispatch(json!({"v":1, "type":"command", "call":{}}), "s").is_err());
        assert!(dispatch(
            json!({"v":2, "type":"command", "call":{}, "cmd":"ping"}),
            "s"
        )
        .is_err());
        assert!(dispatch(json!({"v":2, "type":"weights"}), "s").is_err());
        assert!(handshake_line(&mut b"{}".as_slice(), Instant::now() + HANDSHAKE).is_err());
    }

    #[test]
    fn lease_edges_survive_between_polls_and_expire_once() {
        let (tx, updates) = sync_channel(CAPACITY);
        let mut mailbox = Mailbox {
            updates,
            current: None,
        };
        let (mut current, _rx) = link("first");
        let now = Instant::now();
        current.renew(true, now);
        tx.send(Update::Connected(current)).unwrap();
        let initial = mailbox.poll().unwrap();
        assert!(initial.active);
        tx.send(Update::Lease(false, now)).unwrap();
        tx.send(Update::Lease(true, now)).unwrap();
        tx.send(Update::Lease(true, now)).unwrap();
        let latest = mailbox.poll().unwrap();
        assert!(latest.active);
        assert_eq!(latest.lease_seq, initial.lease_seq + 2);
        let current = mailbox.current.as_mut().unwrap();
        current.renew(true, now + LEASE);
        assert_eq!(current.lease_seq, latest.lease_seq + 2);
        current.expire(now + 2 * LEASE);
        current.expire(now + 3 * LEASE);
        assert!(!current.active);
        assert_eq!(current.lease_seq, latest.lease_seq + 3);
    }

    #[test]
    fn reconnect_drops_old_traffic_and_overflow_invalidates_the_link() {
        let (tx, updates) = sync_channel(CAPACITY);
        let mut mailbox = Mailbox {
            updates,
            current: None,
        };
        let (old, _old_rx) = link("old");
        let old_open = old.open.clone();
        tx.send(Update::Connected(old)).unwrap();
        tx.send(Update::Message(json!("old command"))).unwrap();
        old_open.store(false, Ordering::Release);
        assert!(mailbox.poll().is_none());
        let (new, rx) = link("new");
        let open = new.open.clone();
        tx.send(Update::Connected(new)).unwrap();
        tx.send(Update::Message(json!("new command"))).unwrap();
        let batch = mailbox.poll().unwrap();
        assert_eq!(batch.session_id, "new");
        assert!(!batch.active);
        assert_eq!(batch.messages, [json!("new command")]);
        mailbox.send("old", json!("old receipt"));
        assert!(rx.try_recv().is_err());
        mailbox.send("new", json!("first"));
        mailbox.send("new", json!("overflow"));
        assert!(!open.load(Ordering::Acquire));
        assert!(mailbox.poll().is_none());
    }
}
