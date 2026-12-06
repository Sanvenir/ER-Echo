//! Serialize profile and roster saves off the game thread.

use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::fs::{File, OpenOptions};
use std::os::windows::fs::OpenOptionsExt;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Condvar, Mutex, OnceLock};
use std::time::Duration;

use crate::{profile::Profile, roster::Roster};

pub(crate) enum Save {
    Profile(Box<Profile>),
    ProfileAi(Option<crate::ai::AiProfile>),
    Roster(Box<Roster>, Option<String>),
}

#[derive(Default)]
pub(crate) struct Reward {
    pub runes: u64,
    pub items: BTreeMap<String, BTreeSet<i32>>,
}

impl Reward {
    fn add(&mut self, other: Self) {
        self.runes = self.runes.saturating_add(other.runes);
        for (kind, ids) in other.items {
            self.items.entry(kind).or_default().extend(ids);
        }
    }

    fn write(&self, path: &Path) -> Result<(), String> {
        let _lock = archive_lock(path.parent().ok_or("missing profile directory")?)
            .map_err(|err| format!("lock {}: {err}", path.display()))?;
        let mut profile = profile_fields(path)?;
        let runes = profile.get("runes").and_then(|value| value.as_u64()).unwrap_or(0);
        let mut collection: BTreeMap<String, BTreeSet<i32>> = match profile.get("owned") {
            Some(value) => serde_json::from_value(value.clone()).map_err(|err| err.to_string())?,
            None => BTreeMap::new(),
        };
        let mut items_added = 0;
        for (kind, ids) in &self.items {
            let owned = collection.entry(kind.clone()).or_default();
            let count = owned.len();
            owned.extend(ids);
            items_added += owned.len() - count;
        }
        if self.runes != 0 || items_added != 0 {
            profile.insert("runes".into(), runes.saturating_add(self.runes).into());
            profile.insert("owned".into(), serde_json::to_value(collection).map_err(|err| err.to_string())?);
            write_json(path, &profile)?;
            log::info!("progression: '{}' +{} runes, +{items_added} equipment/spell entries",
                       profile.get("name").and_then(|value| value.as_str()).unwrap_or("?"), self.runes);
        }
        Ok(())
    }
}

fn profile_fields(path: &Path) -> Result<serde_json::Map<String, serde_json::Value>, String> {
    let text = std::fs::read_to_string(path).map_err(|err| format!("read {}: {err}", path.display()))?;
    serde_json::from_str(text.trim_start_matches('\u{feff}')).map_err(|err| err.to_string())
}

pub(crate) fn archive_lock(directory: &Path) -> std::io::Result<File> {
    OpenOptions::new().read(true).write(true).create(true).truncate(false)
        .share_mode(0).open(directory.join(".archive.lock"))
}

fn write_json(path: &Path, value: &impl serde::Serialize) -> Result<(), String> {
    let json = serde_json::to_string_pretty(value).map_err(|err| err.to_string())?;
    crate::replace_json(path, &json)
}

impl Save {
    fn write(&self, path: &Path) -> Result<(), String> {
        let directory = path.parent().ok_or("missing save directory")?;
        match self {
            Self::Profile(value) => write_json(path, value),
            Self::ProfileAi(ai) => {
                let _lock = archive_lock(directory).map_err(|err| format!("lock {}: {err}", directory.display()))?;
                let mut profile = profile_fields(path)?;
                if let Some(ai) = ai {
                    profile.insert("ai".into(), serde_json::to_value(ai).map_err(|err| err.to_string())?);
                } else {
                    profile.remove("ai");
                }
                write_json(path, &profile)
            }
            Self::Roster(value, revision) => {
                let manifest = directory.join("archive.json");
                let _lock = if manifest.is_file() {
                    Some(archive_lock(directory).map_err(|err| format!("lock {}: {err}", directory.display()))?)
                } else { None };
                if _lock.is_some() && crate::archive_live::read_revision(path)?.roster_revision != *revision {
                    // Setup already updated the candidate indices or cleared edited overrides.
                    return Ok(());
                }
                write_json(path, value)
            }
        }
    }
}

#[derive(Default)]
struct Pending {
    snapshots: HashMap<PathBuf, Arc<Save>>,
    rewards: HashMap<PathBuf, Reward>,
}

#[derive(Default)]
struct Writer {
    pending: Mutex<Pending>,
    ready: Condvar,
}

static WRITER: OnceLock<Writer> = OnceLock::new();

pub(crate) fn start() {
    let writer = WRITER.get_or_init(Writer::default);
    std::thread::spawn(move || loop {
        let (batch, rewards) = {
            let pending = writer.pending.lock().unwrap();
            let mut pending = writer.ready.wait_while(pending, |p| {
                p.snapshots.is_empty() && p.rewards.is_empty()
            }).unwrap();
            (pending.snapshots.clone(), std::mem::take(&mut pending.rewards))
        };
        let mut retry = false;
        for (path, snapshot) in batch {
            match snapshot.write(&path) {
                Ok(()) => {
                    let mut pending = writer.pending.lock().unwrap();
                    // The game may have queued a newer snapshot during this write.
                    if pending.snapshots.get(&path).is_some_and(|new| Arc::ptr_eq(new, &snapshot)) {
                        pending.snapshots.remove(&path);
                    }
                }
                Err(err) => {
                    log::warn!("save {}: {err}; retrying", path.display());
                    retry = true;
                }
            }
        }
        for (path, reward) in rewards {
            if let Err(err) = reward.write(&path) {
                writer.pending.lock().unwrap().rewards.entry(path).or_default().add(reward);
                log::warn!("progression: {err}; retrying");
                retry = true;
            }
        }
        if retry {
            std::thread::sleep(Duration::from_secs(1));
        }
    });
}

pub(crate) fn save(path: &Path, snapshot: Save) -> Result<(), String> {
    let writer = WRITER.get().ok_or("save worker unavailable")?;
    writer.pending.lock().unwrap().snapshots.insert(path.to_owned(), Arc::new(snapshot));
    writer.ready.notify_one();
    Ok(())
}

/// A reload during a queued or in-flight write should see the latest profile.
pub(crate) fn pending_profile(path: &Path) -> Option<Profile> {
    let snapshot = WRITER.get()?.pending.lock().unwrap().snapshots.get(path)?.clone();
    match snapshot.as_ref() {
        Save::Profile(value) => Some(value.as_ref().clone()),
        Save::ProfileAi(ai) => {
            let mut profile = Profile::load_disk(path.to_str()?).ok()?;
            profile.ai = *ai;
            Some(profile)
        }
        Save::Roster(..) => None,
    }
}

pub(crate) fn add_reward(path: &Path, reward: Reward) {
    let writer = WRITER.get().expect("storage initialized");
    writer.pending.lock().unwrap().rewards.entry(path.to_owned()).or_default().add(reward);
    writer.ready.notify_one();
}

pub(crate) fn pending_roster(path: &Path, revision: &Option<String>) -> Option<Roster> {
    let pending = WRITER.get()?.pending.lock().unwrap();
    match pending.snapshots.get(path)?.as_ref() {
        Save::Roster(roster, version) if version == revision => Some(roster.as_ref().clone()),
        _ => None,
    }
}
