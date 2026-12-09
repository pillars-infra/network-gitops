//! Atomic directory exclusion also works where advisory file locking is unreliable.
use anyhow::{Context, Result};
use serde_json::{json, Value};
use std::{fs::{self, OpenOptions}, io::Write, path::{Path, PathBuf}};

pub struct StateLock {
    directory: PathBuf,
    token: String,
}

impl StateLock {
    pub fn acquire(state: &Path) -> Result<Self> {
        anyhow::ensure!(fs::symlink_metadata(state)?.file_type().is_dir(), "state must be an existing directory, not a symlink");
        let directory = state.join(".writer-claim");
        fs::create_dir(&directory).with_context(|| "state directory is already claimed by an installer, or an interrupted process left a claim; verify all writers are stopped before manually recovering .writer-claim (never remove an active claim)")?;
        let token = uuid::Uuid::new_v4().to_string();
        let result = (|| -> Result<()> {
            #[cfg(unix)] {
                use std::os::unix::fs::PermissionsExt;
                fs::set_permissions(&directory, fs::Permissions::from_mode(0o700))?;
            }
            let mut options = OpenOptions::new();
            options.write(true).create_new(true);
            #[cfg(unix)] {
                use std::os::unix::fs::OpenOptionsExt;
                options.mode(0o600);
            }
            let mut f = options.open(directory.join("owner.json"))?;
            let metadata = json!({"version":1,"token":token,"pid":std::process::id(),"purpose":"exclusive installer state ownership; no automatic stale recovery across containers"});
            f.write_all(&serde_json::to_vec(&metadata)?)?;
            f.sync_all()?;
            fs::File::open(&directory)?.sync_all()?;
            fs::File::open(state)?.sync_all()?;
            Ok(())
        })();
        if let Err(e) = result {
            let _ = fs::remove_file(directory.join("owner.json"));
            let _ = fs::remove_dir(&directory);
            return Err(e);
        }
        Ok(Self { directory, token })
    }
}

impl Drop for StateLock {
    fn drop(&mut self) {
        // A replaced or tampered claim belongs to someone else. Never delete it.
        let owner = self.directory.join("owner.json");
        let mine = fs::read(&owner).ok().and_then(|b| serde_json::from_slice::<Value>(&b).ok())
            .is_some_and(|v| v["token"].as_str() == Some(self.token.as_str()));
        if mine {
            if fs::remove_file(&owner).is_ok() {
                let _ = fs::remove_dir(&self.directory);
                if let Some(parent) = self.directory.parent() {
                    if let Ok(dir) = fs::File::open(parent) { let _ = dir.sync_all(); }
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn exclusion_release_and_crash_claim_are_fail_closed() {
        let p = std::env::temp_dir().join(format!("pillars-lock-{}", uuid::Uuid::new_v4()));
        fs::create_dir(&p).unwrap();
        let first = StateLock::acquire(&p).unwrap();
        assert!(StateLock::acquire(&p).is_err());
        drop(first);
        let second = StateLock::acquire(&p).unwrap();
        std::mem::forget(second); // abrupt exit leaves a claim; PID guesses must not unlock it.
        assert!(StateLock::acquire(&p).is_err());
        fs::remove_dir_all(p).unwrap();
    }
    #[test]
    fn replaced_claim_is_not_removed_by_previous_owner() {
        let p = std::env::temp_dir().join(format!("pillars-lock-{}", uuid::Uuid::new_v4()));
        fs::create_dir(&p).unwrap();
        let owner = StateLock::acquire(&p).unwrap();
        fs::write(p.join(".writer-claim/owner.json"), br#"{"token":"replacement"}"#).unwrap();
        drop(owner);
        assert!(p.join(".writer-claim/owner.json").exists());
        fs::remove_dir_all(p).unwrap();
    }
}
