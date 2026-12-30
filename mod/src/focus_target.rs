use std::collections::HashSet;
use std::sync::OnceLock;

use eldenring::cs::{ChrIns, ChrLoadStatus, FieldInsHandle, FieldInsType, WorldChrMan};

use super::living;

type ForceEnemy = unsafe extern "system" fn(&mut ChrIns, *const ChrIns) -> bool;
type GetAi = unsafe extern "system" fn(&ChrIns) -> *mut u8;
type ResolveTarget = unsafe extern "system" fn(*mut u8, i32) -> *mut u8;

struct Native {
    force_enemy: ForceEnemy,
    get_ai: GetAi,
    resolve_target: ResolveTarget,
}

#[link(name = "kernel32")]
extern "system" {
    fn GetModuleHandleA(name: *const u8) -> *mut std::ffi::c_void;
}

fn native() -> Option<&'static Native> {
    static API: OnceLock<Option<Native>> = OnceLock::new();
    API.get_or_init(|| unsafe {
        let base = GetModuleHandleA(std::ptr::null()) as usize;
        // 1.17.2 native force/clear calls and the resolver used by Lua GetHp(TARGET_ENE_0).
        let signatures: &[(usize, &[u8])] = &[
            (
                0x2ca540,
                b"\x48\x89\x5c\x24\x08\x48\x89\x6c\x24\x10\x48\x89\x74\x24\x18",
            ),
            (0x2ca5a0, b"\x48\x8b\xd3\xe8\xc8\x04\x07\x00"),
            (0x2ca5b6, b"\xc6\x80\xb9\x00\x00\x00\x01"),
            (0x2ca715, b"\x74\x0c\x48\x8b\x80\xc0\x00\x00\x00"),
            (0x2fea54, b"\x48\x8b\x49\x08\xe8\xf3\x3b\xfc\xff"),
            (0x33f505, b"\xff\x90\xd8\x00\x00\x00"),
        ];
        if base == 0
            || !signatures.iter().all(|(rva, sig)| {
                let addr = base + rva;
                crate::ezstate::memory_readable(addr, sig.len())
                    && std::slice::from_raw_parts(addr as *const u8, sig.len()) == *sig
            })
        {
            log::warn!("gesture: native focus targeting unavailable on this executable");
            return None;
        }
        Some(Native {
            force_enemy: std::mem::transmute::<usize, ForceEnemy>(base + 0x2ca540),
            get_ai: std::mem::transmute::<usize, GetAi>(base + 0x2ca700),
            resolve_target: std::mem::transmute::<usize, ResolveTarget>(base + 0x2c2650),
        })
    })
    .as_ref()
}

impl Native {
    fn current_enemy(&self, chr: &ChrIns) -> Option<FieldInsHandle> {
        unsafe {
            let ai = (self.get_ai)(chr);
            if ai.is_null() {
                return None;
            }
            let target = (self.resolve_target)(ai, 0); // TARGET_ENE_0
            if target.is_null() {
                return None;
            }
            let table = target.cast::<*const usize>().read();
            type GetHandle =
                unsafe extern "system" fn(*mut u8, *mut FieldInsHandle) -> *const FieldInsHandle;
            let get = std::mem::transmute::<usize, GetHandle>(
                table.add(0xd8 / size_of::<usize>()).read(),
            );
            let mut result = std::mem::MaybeUninit::uninit();
            get(target, result.as_mut_ptr()).as_ref().copied()
        }
    }
}

pub(crate) fn available() -> bool {
    native().is_some()
}

pub(crate) fn current_enemy(chr: &ChrIns) -> Option<FieldInsHandle> {
    let id = native()?.current_enemy(chr)?;
    (id.selector.field_ins_type() == Some(FieldInsType::Chr)).then_some(id)
}

/// One recipient only. The caller retains the spawn identity, never the pointers.
pub(crate) fn assign(chr: &mut ChrIns, enemy: Option<&ChrIns>) -> bool {
    native().is_some_and(|api| unsafe {
        (api.force_enemy)(chr, enemy.map_or(std::ptr::null(), std::ptr::from_ref))
    })
}

pub(crate) fn valid(world: &WorldChrMan, handle: FieldInsHandle) -> bool {
    let Some(player) = world.main_player.as_ref() else {
        return false;
    };
    if handle.selector.field_ins_type() != Some(FieldInsType::Chr) {
        return false;
    }
    world.chr_ins_by_handle(&handle).is_some_and(|chr| {
        chr.field_ins_handle == handle
            && chr.team_type != player.chr_ins.team_type
            && chr.team_type != 47
            && chr.field_ins_handle != player.chr_ins.field_ins_handle
            && unsafe {
                matches!(
                    chr.chr_set_entry.as_ref().chr_load_status,
                    ChrLoadStatus::Active | ChrLoadStatus::ReadyForActivation
                ) && chr
                    .modules
                    .as_ref()
                    .data
                    .as_ptr()
                    .as_ref()
                    .is_some_and(|d| d.hp > 0)
            }
    })
}

pub(super) struct Focus {
    pub target: FieldInsHandle,
    recipients: HashSet<FieldInsHandle>,
    pub confirmed: usize,
}

impl Focus {
    pub fn new(target: FieldInsHandle) -> Self {
        Self {
            target,
            recipients: HashSet::new(),
            confirmed: 0,
        }
    }

    pub fn bind(&mut self, world: &WorldChrMan) -> bool {
        let Some(api) = native() else { return false };
        let Some(enemy) = world.chr_ins_by_handle(&self.target) else {
            return false;
        };
        let mut confirmed = 0;
        for chr in world
            .summon_buddy_chr_set
            .characters()
            .filter(|c| living(c))
        {
            let id = chr.field_ins_handle;
            if !self.recipients.contains(&id) || api.current_enemy(chr) != Some(self.target) {
                if !unsafe { (api.force_enemy)(chr, enemy) } {
                    return false;
                }
                self.recipients.insert(id);
            }
            if api.current_enemy(chr) == Some(self.target) {
                confirmed += 1;
            }
        }
        if self.confirmed != confirmed {
            log::info!(
                "gesture: focus target={} native_enemy_matches={confirmed}",
                self.target
            );
        }
        self.confirmed = confirmed;
        true
    }

    pub fn release(self, world: &WorldChrMan) {
        if let Some(api) = native() {
            for chr in world.summon_buddy_chr_set.characters() {
                if self.recipients.contains(&chr.field_ins_handle) {
                    unsafe { (api.force_enemy)(chr, std::ptr::null()) };
                }
            }
        }
    }
}
