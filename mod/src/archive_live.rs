//! Read a committed Setup archive before a new squad spawns.

use serde::Deserialize;
use std::path::{Path, PathBuf};

#[derive(Deserialize)]
struct Manifest {
    v: u32,
    #[serde(default)]
    setup_revision: Option<String>,
    #[serde(default)]
    roster_revision: Option<String>,
    profiles: Vec<Entry>,
}

#[derive(Deserialize)]
struct Entry {
    file: String,
    #[serde(default = "available")]
    candidate: bool,
    #[serde(default)]
    deleted: bool,
}

fn available() -> bool {
    true
}

fn read(path: &Path) -> Result<Manifest, String> {
    let text = std::fs::read_to_string(path).map_err(|err| format!("read {}: {err}", path.display()))?;
    let manifest: Manifest = serde_json::from_str(text.trim_start_matches('\u{feff}'))
        .map_err(|err| format!("parse {}: {err}", path.display()))?;
    if manifest.v != 1 {
        return Err(format!("unsupported archive version {}", manifest.v));
    }
    Ok(manifest)
}

pub(crate) fn read_revision(roster: &Path) -> Result<Revision, String> {
    let manifest = read(&roster.with_file_name("archive.json"))?;
    Ok(Revision { roster: roster.to_owned(), setup_revision: manifest.setup_revision,
                  roster_revision: manifest.roster_revision })
}

#[derive(Clone, PartialEq, Eq)]
pub(crate) struct Revision {
    pub roster: PathBuf,
    pub setup_revision: Option<String>,
    pub roster_revision: Option<String>,
}

pub(crate) type LoadedProfiles = (Vec<crate::profile::Profile>, Vec<Option<String>>);

pub(crate) fn configured_roster(ini: &Path) -> Option<PathBuf> {
    std::fs::read_to_string(ini).ok()?.lines().find_map(|line| {
        let (key, value) = line.trim().split_once('=')?;
        let value = value.trim();
        (key.trim() == "archive_roster" && !value.is_empty()).then(|| value.into())
    })
}

pub(crate) fn profiles(archive: &Revision) -> Result<LoadedProfiles, String> {
    let directory = archive.roster.parent().ok_or("missing archive directory")?;
    let manifest = read(&directory.join("archive.json"))?;
    let mut profiles = Vec::new();
    let mut paths = Vec::new();
    for entry in manifest.profiles.into_iter().filter(|entry| entry.candidate && !entry.deleted) {
        let file = Path::new(&entry.file);
        if file.file_name() != Some(file.as_os_str()) || !entry.file.ends_with(".json") {
            return Err(format!("invalid profile filename {}", entry.file));
        }
        let path = directory.join(file).into_os_string().into_string().map_err(|_| "invalid profile path")?;
        profiles.push(crate::profile::Profile::load(&path)?);
        paths.push(Some(path));
    }
    Ok((profiles, paths))
}
