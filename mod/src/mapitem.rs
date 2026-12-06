//! 地面可拾取道具（`MapItemMan`）布局探针 —— 只读，不写游戏内存。
//!
//! 背景：crate 里的 `MapItemMan` 是空壳（`cs/item.rs` 只有 RTTI 单例地址，没有字段），
//! 「扫地面上的可拾取道具」需要先把列表布局探出来。这个模块就是干这个的：
//!
//! ```text
//! 1) python tools/ipc_send.py mapitem_probe                  # 拍基线快照
//! 2) 游戏里置物包「放置」一件武器（记下它的 param id）
//! 3) python tools/ipc_send.py mapitem_probe --arg item_id=N  # diff + 锚点扫描
//! ```
//!
//! 输出（`er_echo.log`）：
//! * `changed`：两次快照之间哪些 4 字节变了（旧值 → 新值），新增的地面实体就在这里；
//! * `anchor`：item id（含三种 category 高位写法）出现在哪些偏移；
//! * 同时把原始快照写到 `er_echo_mapitem.bin`，方便离线对照。
//!
//! 安全：逐页 `VirtualQuery`，只拷「已提交且可读」的页；不调用任何游戏函数、不写内存。

use std::sync::{Mutex, OnceLock};

use eldenring::cs::MapItemMan;
use fromsoftware_shared::FromStatic;

static LAST: Mutex<Option<Vec<u8>>> = Mutex::new(None);

#[link(name = "kernel32")]
extern "system" {
    fn GetModuleHandleA(name: *const u8) -> *mut std::ffi::c_void;
}

pub(crate) const PLAYER_DROPS: usize = 0x20;
pub(crate) const PICKUP_LISTS: [usize; 3] = [0x30, 0x40, 0x50];

pub(crate) fn lists_supported() -> bool {
    static SUPPORTED: OnceLock<bool> = OnceLock::new();
    *SUPPORTED.get_or_init(|| unsafe {
        let base = GetModuleHandleA(b"eldenring.exe\0".as_ptr()) as usize;
        // 1.17.2 native handle lookup: verify the list head and next-pointer loads.
        base != 0
            && crate::ezstate::memory_readable(base + 0x564624, 0x117)
            && [
                (0x564624, b"\x48\x8b\x5e\x20"),
                (0x564657, b"\x48\x8b\x5e\x30"),
                (0x564697, b"\x48\x8b\x5e\x40"),
                (0x5646d7, b"\x48\x8b\x5e\x50"),
                (0x564641, b"\x48\x8b\x1b\x48"),
            ]
            .into_iter()
            .all(|(rva, bytes)| {
                std::slice::from_raw_parts((base + rva) as *const u8, bytes.len()) == bytes
            })
    })
}

#[repr(C)]
pub(crate) struct MapItemNode {
    next: *const MapItemNode,
    _unk08: [std::mem::MaybeUninit<u8>; 0x18],
    pub handle: u32,
    _unk24: [std::mem::MaybeUninit<u8>; 0x14],
    pub block: u32,
    pub local_pos: [f32; 3],
    _unk48: [std::mem::MaybeUninit<u8>; 0x18],
    item_count: u32,
    first_item_id: std::mem::MaybeUninit<u32>,
}

const _: () = {
    assert!(std::mem::offset_of!(MapItemNode, handle) == 0x20);
    assert!(std::mem::offset_of!(MapItemNode, block) == 0x38);
    assert!(std::mem::offset_of!(MapItemNode, local_pos) == 0x3c);
    assert!(std::mem::offset_of!(MapItemNode, item_count) == 0x60);
    assert!(std::mem::offset_of!(MapItemNode, first_item_id) == 0x64);
};

/// Walk a game-owned list during FrameBegin, without probing every node with VirtualQuery.
///
/// SAFETY: The game layout must pass `lists_supported`. The manager and list
/// must be live and unmodified while nodes are borrowed on the game thread.
pub(crate) unsafe fn nodes(
    manager: &MapItemMan,
    head: usize,
) -> impl Iterator<Item = &MapItemNode> {
    let base = (manager as *const MapItemMan).cast::<u8>();
    let mut next = base.add(head).cast::<*const MapItemNode>().read();
    std::iter::from_fn(move || {
        let node = next.as_ref()?;
        next = node.next;
        Some(node)
    })
    .take(512)
}

/// Ground equipment placed by the player.
pub(crate) struct GroundEntity {
    pub ptr: usize,
    pub item_id: u32,
    pub pos: Option<(f32, f32, f32)>,
}

pub(crate) fn scan_ground() -> Vec<GroundEntity> {
    if !lists_supported() {
        return Vec::new();
    }
    let Ok(manager) = (unsafe { MapItemMan::instance() }) else {
        return Vec::new();
    };
    unsafe { nodes(manager, PLAYER_DROPS) }
        .filter_map(|node| {
            if node.item_count == 0 {
                return None;
            }
            // Leave creates one item entry, immediately after the node header.
            let ptr = node as *const MapItemNode;
            let raw = unsafe { node.first_item_id.assume_init() };
            let item_id = raw & 0x0FFF_FFFF;
            if !matches!(raw >> 28, 0..=2) || item_id == 0 {
                return None;
            }
            let [x, y, z] = node.local_pos;
            Some(GroundEntity {
                ptr: ptr as usize,
                item_id,
                pos: (x.is_finite() && y.is_finite() && z.is_finite()).then_some((x, y, z)),
            })
        })
        .collect()
}

/// 把 `base` 起 `len` 字节里「可读」的部分拷出来；不可读的页跳过（日志里报）。
///
/// 可读性检查复用 `ezstate::memory_readable`（逐 region VirtualQuery），不盲读坏指针。
fn read_committed(base: usize, len: usize) -> Vec<u8> {
    const PAGE: usize = 0x1000;
    let mut out = Vec::with_capacity(len);
    let mut cursor = base;
    let end = base + len;
    while cursor < end {
        let take = (end - cursor).min(PAGE);
        if crate::ezstate::memory_readable(cursor, take) {
            let slice = unsafe { std::slice::from_raw_parts(cursor as *const u8, take) };
            out.extend_from_slice(slice);
        } else {
            log::warn!("mapitem: skip unreadable page {cursor:#x}");
            out.resize(out.len() + take, 0);
        }
        cursor += take;
    }
    out
}

fn u32_at(buf: &[u8], offset: usize) -> u32 {
    u32::from_le_bytes(buf[offset..offset + 4].try_into().unwrap())
}

fn u64_at(buf: &[u8], offset: usize) -> u64 {
    u64::from_le_bytes(buf[offset..offset + 8].try_into().unwrap())
}

fn parse_addr(value: &serde_json::Value) -> Option<usize> {
    match value {
        serde_json::Value::Number(n) => n.as_u64().map(|v| v as usize),
        serde_json::Value::String(s) => usize::from_str_radix(s.trim_start_matches("0x"), 16).ok(),
        _ => None,
    }
}

/// 地面实体的候选指针：64 位堆地址（0x0000_7xxx_xxxx_xxxx）且 16 字节对齐。
fn looks_like_heap_ptr(value: u64) -> bool {
    (value >> 44) == 0x7 && value % 16 == 0
}

/// diff 里「从 0 变成指针」的字段大多就是新创建的地面实体，跟进去 dump 一份。
fn follow_new_pointers(prev: &[u8], cur: &[u8], item_id: Option<u32>) {
    let mut followed = 0usize;
    for off in (0..cur.len().min(prev.len()).saturating_sub(8)).step_by(8) {
        let old = u64_at(prev, off);
        let new = u64_at(cur, off);
        if old != 0 || !looks_like_heap_ptr(new) {
            continue;
        }
        if followed >= 6 {
            log::info!("mapitem: pointer follow truncated at 6");
            return;
        }
        followed += 1;
        let buf = read_committed(new as usize, 0x120);
        log::info!(
            "mapitem: new ptr at base+{off:#06x} -> {new:#x}; dumping {} bytes to er_echo_mapitem_obj_{followed}.bin",
            buf.len()
        );
        let _ = std::fs::write(format!("er_echo_mapitem_obj_{followed}.bin"), &buf);
        for chunk in (0..buf.len().min(0x60)).step_by(16) {
            let hex: Vec<String> = buf[chunk..chunk + 16]
                .iter()
                .map(|b| format!("{b:02X}"))
                .collect();
            log::info!("mapitem:   obj+{chunk:#04x}: {}", hex.join(" "));
        }
        if let Some(id) = item_id {
            for o in (0..buf.len().saturating_sub(4)).step_by(4) {
                let value = u32_at(&buf, o);
                if value == id || value == (id | (1 << 28)) || value == (id | (2 << 28)) {
                    log::info!("mapitem:   anchor item {id} at obj+{o:#06x} (raw={value:#010x})");
                }
            }
        }
    }
}

pub(crate) fn probe(args: &serde_json::Value) -> Result<(), String> {
    let len = args
        .get("bytes")
        .and_then(|v| v.as_u64())
        .unwrap_or(4096)
        .clamp(256, 0x10000) as usize;
    let item_id = args.get("item_id").and_then(|v| v.as_u64()).map(|v| v as u32);

    let custom = args.get("addr").and_then(parse_addr);
    let base = match custom {
        Some(addr) => addr,
        None => {
            let man = unsafe { MapItemMan::instance() }.map_err(|_| "no MapItemMan singleton")?;
            man as *const MapItemMan as usize
        }
    };
    let buf = read_committed(base, len);
    log::info!("mapitem: base={base:#x} read={} bytes (requested {len})", buf.len());
    let _ = std::fs::write("er_echo_mapitem.bin", &buf);

    // 锚点：param id 本体 + 三种 category 高位（Weapon=0 / Protector=1 / Accessory=2）。
    if let Some(id) = item_id {
        let needles: Vec<u32> = vec![id, id | (1 << 28), id | (2 << 28)];
        let mut hits = 0usize;
        for off in (0..buf.len().saturating_sub(4)).step_by(4) {
            let value = u32_at(&buf, off);
            if needles.contains(&value) {
                let lo = off.saturating_sub(16);
                let hi = (off + 20).min(buf.len());
                let hex: Vec<String> = buf[lo..hi].iter().map(|b| format!("{b:02X}")).collect();
                log::info!(
                    "mapitem: anchor item {id} at base+{off:#06x} (raw={value:#010x}) ctx[{lo:#x}..{hi:#x}]={}",
                    hex.join(" ")
                );
                hits += 1;
                if hits >= 24 {
                    log::info!("mapitem: anchor output truncated at 24 hits");
                    break;
                }
            }
        }
        if hits == 0 {
            log::info!(
                "mapitem: item {id} not found in the first {} bytes — 实体里可能只存 item lot / gaitem handle，\
                 或者列表不在这个对象内（用 diff 的新增指针继续追）",
                buf.len()
            );
        }
    }

    // diff：与上一张快照逐 4 字节比，只打前 80 处；自定义地址时不做基线。
    let mut last = LAST.lock().map_err(|_| "probe lock")?;
    if custom.is_some() {
        return Ok(());
    }
    if let Some(prev) = last.as_ref() {
        let mut changes = 0usize;
        let mut shown = 0usize;
        for off in (0..buf.len().min(prev.len()).saturating_sub(4)).step_by(4) {
            let (old, new) = (u32_at(prev, off), u32_at(&buf, off));
            if old == new {
                continue;
            }
            changes += 1;
            if shown < 80 {
                log::info!("mapitem: changed base+{off:#06x}: {old:#010x} -> {new:#010x}");
                shown += 1;
            }
        }
        log::info!("mapitem: {changes} dword(s) changed since last snapshot ({shown} shown)");
        follow_new_pointers(prev, &buf, item_id);
    } else {
        log::info!("mapitem: baseline saved; 放置一件装备后再跑一次（带 item_id）做 diff");
    }
    *last = Some(buf);
    Ok(())
}
