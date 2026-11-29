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

use std::sync::Mutex;

use eldenring::cs::MapItemMan;
use fromsoftware_shared::FromStatic;

static LAST: Mutex<Option<Vec<u8>>> = Mutex::new(None);

// 实测布局（2026-11-29，见 docs/implementation-log.md §36.3 / §37）：
//   MapItemMan +0xa0 = **上一件**放置物品的 ItemId（滞后一件，不能当「最新放置」用）
//   管理器里的指针字段指向地面实体，实体有两种同构布局：
//     A: +0x44 = item param id，+0x20/+0x24/+0x28 = 坐标
//     B: +0x64 = item param id，+0x40/+0x44/+0x48 = 坐标
const OBJ_POS_OFF: usize = 0x40;
const OBJ_ITEM_ID_OFF: usize = 0x64;

/// 一个地面实体（玩家放置的 / 地图上原有的都在里面）。
pub(crate) struct GroundEntity {
    pub ptr: usize,
    pub item_id: u32,
    pub pos: Option<(f32, f32, f32)>,
}

fn read_pos(buf: &[u8], off: usize) -> Option<(f32, f32, f32)> {
    if buf.len() < off + 12 {
        return None;
    }
    let p = unsafe { (buf.as_ptr().add(off) as *const (f32, f32, f32)).read() };
    if !p.0.is_finite() || !p.1.is_finite() || !p.2.is_finite() {
        return None;
    }
    if (p.0 == 0.0 && p.1 == 0.0 && p.2 == 0.0) || p.0.abs() > 1e6 || p.1.abs() > 1e6 || p.2.abs() > 1e6 {
        return None;
    }
    Some(p)
}

/// 扫描管理器里的候选实体：所有「像堆指针」的字段都跟进去看 item id。
///
/// 不依赖某个固定偏移的语义（`+0xa0` 实测滞后一件、`+0x20` 在有的存档恒为 0），
/// 而是把管理器当指针表扫：对象 `+0x44`（坐标 `+0x20`）或 `+0x64`（坐标 `+0x40`）
/// 里是**带 category 高位的 ItemId**，只接受武器/防具/护符三类（`raw >> 28` 为 0/1/2），
/// 坐标 float 的高位是 Goods 或更大，天然被挡掉。
pub(crate) fn scan_ground() -> Vec<GroundEntity> {
    let mut out = Vec::new();
    let Ok(man) = (unsafe { MapItemMan::instance() }) else {
        return out;
    };
    let base = man as *const MapItemMan as usize;
    let buf = read_committed(base, 0x400);
    for off in (0..buf.len().saturating_sub(8)).step_by(8) {
        let ptr = u64_at(&buf, off) as usize;
        if !looks_like_heap_ptr(ptr as u64) {
            continue;
        }
        if out.len() >= 32 {
            break;
        }
        let obj = read_committed(ptr, OBJ_ITEM_ID_OFF + 4);
        if obj.len() < OBJ_ITEM_ID_OFF + 4 {
            continue;
        }
        for (id_off, pos_off) in [(0x44usize, 0x20usize), (OBJ_ITEM_ID_OFF, OBJ_POS_OFF)] {
            let raw = u32_at(&obj, id_off);
            // 实体里存的是**带 category 高位的 ItemId**：武器=0、防具=1、护符=2。
            // 只接受这三类：坐标 float 的高 4 位通常是 4（Goods）或更大，会被挡掉。
            // （之前用 `id > 0x0FFFFFFF` 过滤，把防具/护符全误杀了。）
            if !matches!(raw >> 28, 0 | 1 | 2) {
                continue;
            }
            let item_id = raw & 0x0FFF_FFFF;
            if item_id == 0 {
                continue;
            }
            if out.iter().any(|e: &GroundEntity| e.ptr == ptr && e.item_id == item_id) {
                continue;
            }
            out.push(GroundEntity {
                ptr,
                item_id,
                pos: read_pos(&obj, pos_off),
            });
        }
    }
    out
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
