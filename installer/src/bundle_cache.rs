//! Explicit read-only artifact cache. A configured cache is authoritative: never fall back online.
use anyhow::{ensure,Context,Result};
use std::path::Path;
use serde_json::Value;
pub fn read(root:&Path,component:&str,sha:&str)->Result<Vec<u8>> {
 let hex=sha.strip_prefix("sha256:").context("cache bundle requires SHA256 pin")?;
 ensure!(hex.len()==64&&hex.bytes().all(|b|b.is_ascii_digit()||(b'a'..=b'f').contains(&b)),"invalid cache SHA256 pin");
 let root=root.canonicalize().context("configured bundle cache absent")?;
 let file=root.join(format!("{hex}.bundle.json")).canonicalize().context("pinned bundle absent from configured cache; online fallback disabled")?;
 ensure!(file.starts_with(&root)&&file.is_file(),"cache bundle escaped root or is not a file");
 ensure!(std::fs::metadata(&file)?.len()<=8*1024*1024,"cached component bundle too large");
 let bytes=std::fs::read(file)?;
 ensure!(crate::hash(&bytes)==hex,"cached component bundle SHA mismatch");
 let v:Value=serde_json::from_slice(&bytes)?;
 ensure!(v["schemaVersion"]==1&&v["componentId"]==component,"cached component bundle identity/schema mismatch");
 Ok(bytes)
}
#[cfg(test)]mod tests{
 use super::*;
 #[test]fn pinned_bytes_only_missing_corrupt_wrong_identity_and_escape_fail_closed(){
  let root=std::env::temp_dir().join(format!("pillars-cache-{}",uuid::Uuid::new_v4()));std::fs::create_dir(&root).unwrap();
  let bytes=br#"{"schemaVersion":1,"componentId":"cilium","resources":[]}"#;let hex=crate::hash(bytes);let sha=format!("sha256:{hex}");let file=root.join(format!("{hex}.bundle.json"));
  assert!(read(&root,"cilium",&sha).is_err());std::fs::write(&file,bytes).unwrap();assert_eq!(read(&root,"cilium",&sha).unwrap(),bytes);
  assert!(read(&root,"publicedge",&sha).is_err());std::fs::write(&file,b"corrupt").unwrap();assert!(read(&root,"cilium",&sha).is_err());
  assert!(read(&root,"cilium","sha256:../escape").is_err());
  #[cfg(unix)]{std::fs::remove_file(&file).unwrap();std::os::unix::fs::symlink("/etc/hosts",&file).unwrap();assert!(read(&root,"cilium",&sha).is_err());}
  std::fs::remove_dir_all(root).unwrap();
 }
}
