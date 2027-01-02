//! Local evidence for carrying a conversation across a new summon. This
//! never grants control or changes how a command is validated.
use super::*;

#[derive(Clone, Copy, PartialEq, Eq)]
struct Binding {
    world: u64,
    lease: u64,
    // Process-local equality only. No addresses, paths or profile IDs on the wire.
    player_data: usize,
    installation: u64,
    slot: usize,
    profile: usize,
}

#[derive(Default)]
pub(super) struct Continuity {
    binding: Option<Binding>,
    serial: u64,
}

impl Continuity {
    fn observe(&mut self, binding: Option<Binding>) -> bool {
        if self.binding == binding {
            return false;
        }
        self.binding = binding;
        if binding.is_some() {
            self.serial += 1;
        }
        true
    }

    pub(super) fn generation(&self) -> Option<u64> {
        self.binding.map(|_| self.serial)
    }
}

fn single_slot(mask: u16, configured: &[usize]) -> Option<usize> {
    let slot = mask.trailing_zeros() as usize;
    (mask.count_ones() == 1 && configured.contains(&slot)).then_some(slot)
}

impl Session {
    pub(super) fn observe_dialogue(
        &mut self,
        cfg: &Settings,
        world: Option<&WorldChrMan>,
        lease: u64,
        eligible: bool,
    ) -> bool {
        let binding = world
            .filter(|_| eligible && !crate::MANUAL_DISMISS.load(Ordering::Acquire))
            .and_then(|w| {
                let player = w.main_player.as_ref()?;
                let slot = single_slot(self.slot_mask?, &cfg.slots)?;
                let count = crate::CLONE_PROFILES.lock().ok()?.len();
                let profile = usize::try_from(roster::slot_for_clone(slot - 1, count)).ok()?;
                Some(Binding {
                    world: self.world,
                    lease,
                    player_data: player.player_game_data.as_ptr() as usize,
                    installation: crate::PROFILE_INSTALLATION.load(Ordering::Acquire),
                    slot,
                    profile,
                })
            });
        self.dialogue.observe(binding)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use eldenring::cs::{BlockId, FieldInsSelector};

    const BASE: Binding = Binding {
        world: 1,
        lease: 5,
        player_data: 42,
        installation: 2,
        slot: 1,
        profile: 0,
    };

    #[test]
    fn only_a_single_configured_slot_can_have_continuity() {
        assert_eq!(single_slot(1 << 1, &[1, 2]), Some(1));
        assert_eq!(single_slot(1 << 10, &[10]), Some(10));
        assert_eq!(single_slot(0, &[1]), None);
        assert_eq!(single_slot(1 << 2, &[1]), None);
        assert_eq!(single_slot((1 << 1) | (1 << 2), &[1, 2]), None);
    }

    #[test]
    fn actor_loss_and_rest_do_not_carry_control() {
        let cfg = Settings {
            port: 1,
            directory: PathBuf::new(),
            slots: vec![1],
            perception: "open".into(),
        };
        let mut s = Session {
            control: "ready",
            slot_mask: Some(1 << 1),
            ..Default::default()
        };
        assert!(s.dialogue.observe(Some(BASE)));
        let generation = s.dialogue.generation().unwrap();
        for (actor_id, hp, control) in [
            ("A1", 100, "ready"),
            ("A1", 0, "ready"),
            ("A2", 100, "player"),
            ("A2", 100, "ready"),
        ] {
            s.control = control;
            s.actors = vec![Actor {
                handle: Spawn(
                    Handle {
                        selector: FieldInsSelector(1),
                        block_id: BlockId(1),
                    },
                    1,
                ),
                target: Target {
                    slot: 1,
                    actor_id: actor_id.into(),
                },
                hp,
                pos: None,
            }];
            assert!(!s.dialogue.observe(Some(BASE)));
            assert_eq!(s.dialogue.generation(), Some(generation));
            if hp == 0 || control == "player" {
                assert!(s.grants(&cfg).is_empty());
            } else {
                assert_eq!(s.grants(&cfg)[0].actor_id, actor_id);
            }
        }
    }

    #[test]
    fn a_missed_intermediate_frame_cannot_resurrect_a_previous_binding() {
        for different in [
            None, // takeover, loading, inactive or unknown
            Some(Binding { world: 2, ..BASE }),
            Some(Binding { lease: 7, ..BASE }),
            Some(Binding {
                player_data: 43,
                ..BASE
            }),
            Some(Binding {
                installation: 3,
                ..BASE
            }),
            Some(Binding { slot: 2, ..BASE }),
            Some(Binding { profile: 1, ..BASE }),
        ] {
            let mut d = Continuity::default();
            assert!(d.generation().is_none());
            assert!(d.observe(Some(BASE)));
            let old = d.generation().unwrap();
            assert!(d.observe(different));
            assert_ne!(d.generation(), Some(old));
            assert!(d.observe(Some(BASE)));
            assert!(d.generation().unwrap() > old);
        }
    }
}
