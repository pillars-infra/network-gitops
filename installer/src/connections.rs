//! Explicit customer endpoints and least-material private CLI connection export.
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::{collections::HashMap, fs::{self, OpenOptions}, io::Write, os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt}, path::Path};

fn endpoint(raw: &str) -> Result<String> {
    let u = reqwest::Url::parse(raw).context("invalid API endpoint")?;
    ensure!(u.scheme() == "https" && u.host().is_some() && u.username().is_empty() && u.password().is_none() && u.query().is_none() && u.fragment().is_none() && u.path() == "/", "endpoint must be an explicit HTTPS origin without credentials, query, fragment or path");
    Ok(u.as_str().trim_end_matches('/').into())
}
fn public_ca(ca: &str) -> Result<()> {
    ensure!(!ca.contains("PRIVATE KEY") && !reqwest::Certificate::from_pem_bundle(ca.as_bytes())?.is_empty(), "invalid public API CA");
    Ok(())
}
fn private_file(dir: &Path, name: &str, bytes: &[u8]) -> Result<()> {
    let temp = dir.join(format!(".{}-{}.tmp", name, uuid::Uuid::new_v4()));
    let mut f = OpenOptions::new().write(true).create_new(true).mode(0o600).open(&temp)?;
    f.write_all(bytes)?; f.sync_all()?;
    // link is atomic and refuses replacement, unlike rename on Unix.
    fs::hard_link(&temp, dir.join(name))?; fs::remove_file(temp)?;
    fs::File::open(dir)?.sync_all()?;
    Ok(())
}
async fn owned_secret(p: &crate::Plan, ns: &str, name: &str) -> Result<Value> {
    let v = crate::execution::existing(p, &format!("/api/v1/namespaces/{ns}/secrets/{name}")).await?.context("required customer connection Secret absent")?;
    ensure!(v["metadata"]["annotations"]["infra.pillars.io/installation"] == p.target && v["metadata"]["name"] == name && v["metadata"]["namespace"] == ns && v["metadata"]["deletionTimestamp"].is_null(), "connection Secret owner/identity mismatch or terminating");
    Ok(v)
}
/// No stdout writes. Return only private paths, public fingerprints and command arguments.
pub async fn export(p: &crate::Plan, out: &Path, endpoints: &HashMap<String, String>) -> Result<Value> {
    let full = p.full.as_ref().context("connection export requires an installed full profile")?;
    ensure!(crate::profiles::namespace_ok(&full.namespace), "invalid installation namespace");
    ensure!(!endpoints.is_empty(), "provide customer-reachable API HTTPS endpoints explicitly");
    let allowed: &[(&str, &str)] = match full.profile.as_str() {
        "management" => &[("edgectl", "publicedge-client-token"), ("fabricctl", "fabric-api-auth"), ("among", "among-api-auth")],
        "edge" => &[("among", "among-api-auth")],
        _ => anyhow::bail!("profile has no supported API connections"),
    };
    let target = crate::execution::existing(p, "/api/v1/namespaces/kube-system").await?.context("target identity absent")?;
    ensure!(target["metadata"]["uid"] == p.target, "target cluster UID changed");
    let ns = crate::execution::existing(p, &format!("/api/v1/namespaces/{}", full.namespace)).await?.context("installed namespace absent")?;
    ensure!(ns["metadata"]["deletionTimestamp"].is_null(), "installed namespace terminating");
    let ca_secret = owned_secret(p, &full.namespace, "pillars-infra-public-ca").await?;
    // Only public CA is decoded. No private key, Hub admin, kubeconfig or SA token.
    let ca = crate::identity::value(&ca_secret, "ca.crt")?;
    public_ca(&ca)?;
    let mut prepared = Vec::new();
    for (name, raw) in endpoints {
        let (_, secret) = allowed.iter().find(|(n, _)| *n == name.as_str()).context("unknown or unavailable product endpoint")?;
        let url = endpoint(raw)?;
        let s = owned_secret(p, &full.namespace, secret).await?;
        let token = crate::identity::value(&s, "token")?;
        ensure!(token.len() >= 32 && token.len() <= 4096 && !token.chars().any(char::is_control), "invalid product token");
        prepared.push((name.clone(), url, token, s["metadata"]["uid"].clone()));
    }
    // Validate/read first; no partial credentials are written on an API failure.
    let parent = out.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or(Path::new(".")).canonicalize()?;
    let name = out.file_name().context("output must name a new directory")?;
    ensure!(name != "." && name != "..", "output must name a new directory");
    let dest = parent.join(name);
    fs::DirBuilder::new().mode(0o700).create(&dest).context("output directory must be new; refusing overwrite")?;
    let result = (|| -> Result<Value> {
        private_file(&dest, "ca.pem", ca.as_bytes())?;
        let mut connections = Vec::new();
        prepared.sort_by(|a,b|a.0.cmp(&b.0));
        for (name, url, token, uid) in prepared {
            let token_path = dest.join(format!("{name}.token"));
            private_file(&dest, &format!("{name}.token"), token.as_bytes())?;
            let ca_path = dest.join("ca.pem");
            let config = json!({"endpoint":url,"tokenFile":token_path,"caFile":ca_path});
            private_file(&dest, &format!("{name}.json"), &serde_json::to_vec_pretty(&config)?)?;
            let argv = if name == "edgectl" {json!([name,"--profile",dest.join("edgectl.json"),"status"])} else {json!([name,"--endpoint",url,"--token-file",token_path,"--ca-file",ca_path,"status"])};
            connections.push(json!({"product":name,"config":dest.join(format!("{name}.json")),"argv":argv,"tokenSecretUID":uid}));
        }
        let receipt = json!({"schemaVersion":1,"targetUID":p.target,"namespace":full.namespace,"namespaceUID":ns["metadata"]["uid"],"profile":full.profile,"caSHA256":crate::hash(ca.as_bytes()),"directory":dest,"connections":connections,"endpointReachabilityVerified":false});
        private_file(&dest,"connections.json",&serde_json::to_vec_pretty(&receipt)?)?;
        fs::File::open(&parent)?.sync_all()?;
        ensure!(fs::metadata(&dest)?.permissions().mode() & 0o777 == 0o700,"private directory permission mismatch");
        Ok(receipt)
    })();
    if result.is_err() { let _ = fs::remove_dir_all(&dest); }
    result
}

#[cfg(test)] mod tests {
    use super::*;
    #[test] fn public_ca_rejects_mixed_private_pem() {
        let key = rcgen::KeyPair::generate().unwrap();
        let cert = rcgen::CertificateParams::new(vec!["localhost".into()]).unwrap().self_signed(&key).unwrap().pem();
        assert!(public_ca(&cert).is_ok());
        assert!(public_ca(&format!("{}{}",cert,key.serialize_pem())).is_err());
    }
    #[test] fn endpoint_boundary() {
        for s in ["http://localhost", "https://user:pass@host", "https://host/a", "https://host?q=x", "https://host/#x"] { assert!(endpoint(s).is_err(), "{s}"); }
        assert_eq!(endpoint("https://example.com:8443/").unwrap(), "https://example.com:8443");
    }
    #[test] fn private_files_refuse_overwrite() {
        let d=std::env::temp_dir().join(format!("pillars-export-{}",uuid::Uuid::new_v4())); fs::DirBuilder::new().mode(0o700).create(&d).unwrap();
        private_file(&d,"token",b"first").unwrap(); assert!(private_file(&d,"token",b"replacement").is_err());
        assert_eq!(fs::read(d.join("token")).unwrap(),b"first");assert_eq!(fs::metadata(d.join("token")).unwrap().permissions().mode()&0o777,0o600);
        fs::remove_dir_all(d).unwrap();
    }
}
