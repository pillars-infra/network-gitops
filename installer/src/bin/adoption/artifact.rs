//! Runtime consumes a trust anchor approved after owner preparation/CI signature verification.
//! A signer string in an untrusted JSON document is never a signature verifier.
use super::*;
use std::{io::Read, path::Path};
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
pub struct Artifact {
    pub directory: String,
    pub reference: String,
    pub oci_manifest_sha256: String,
    pub payload_sha256: String,
    pub layer_sha256: String,
    pub certificate_source_commit: String,
    pub source_revision: String,
    pub preparation_receipt_sha256: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub materialized_objects_sha256: Option<String>,
}
fn digest(bytes: &[u8]) -> String {
    format!("sha256:{}", hash(bytes))
}
fn read(root: &Path, name: &str, max: u64) -> Result<Vec<u8>> {
    let file = root
        .join(name)
        .canonicalize()
        .context("prepared artifact missing or unreadable; no runtime fallback")?;
    ensure!(
        file.starts_with(root) && file.is_file() && std::fs::metadata(&file)?.len() <= max,
        "prepared artifact escaped root or too large"
    );
    Ok(std::fs::read(file)?)
}
fn canonical(v: &Value) -> Result<Vec<u8>> {
    let mut b = serde_json::to_vec(v)?;
    b.push(b'\n');
    Ok(b)
}
pub(super) fn identity(v: &Value) -> Result<String> {
    let api = v["apiVersion"]
        .as_str()
        .context("artifact apiVersion absent")?;
    let group = api.split_once('/').map(|x| x.0).unwrap_or("core");
    Ok(format!(
        "{}/{}/{}/{}",
        group,
        v["kind"].as_str().context("kind absent")?,
        v["metadata"]["namespace"].as_str().unwrap_or("_"),
        v["metadata"]["name"].as_str().context("name absent")?
    ))
}
pub struct Prepared {
    pub objects: Vec<Value>,
    pub rendered_sha256: String,
}
fn validate_materialized(cipher:&[Value],plain:&[Value])->Result<()> {
 ensure!(plain.len()==cipher.len(),"materialized inventory size differs");
 fn pinned(v:&Value)->bool{match v{Value::Object(m)=>m.iter().all(|(k,v)|{if k=="image"{if let Some(s)=v.as_str(){return s.rsplit_once("@sha256:").is_some_and(|(repo,d)|!repo.is_empty()&&d.len()==64&&d.bytes().all(|c|c.is_ascii_digit()||(b'a'..=b'f').contains(&c)))}}pinned(v)}),Value::Array(v)=>v.iter().all(pinned),_=>true}}
 for(c,p)in cipher.iter().zip(plain){ensure!(identity(c)?==identity(p)?&&c["apiVersion"]==p["apiVersion"]&&p.get("_re8chRestrictedPayload").is_none()&&p.get("sops").is_none()&&pinned(p),"materialized identity, pinning or plaintext shape differs from signed envelope");}Ok(())
}
pub(super) fn validate_reference(reference:&str)->Result<()> {
 ensure!(reference.starts_with("oci://")&&reference.is_ascii()&&!reference.chars().any(char::is_control)&&!reference.chars().any(char::is_whitespace)&&!reference.contains(['%', '?', '#', '\\']),"strict immutable OCI reference required");
 let url=reqwest::Url::parse(reference)?;
 ensure!(url.scheme()=="oci"&&url.host_str().is_some_and(|h|!h.is_empty())&&url.username().is_empty()&&url.password().is_none()&&url.query().is_none()&&url.fragment().is_none()&&url.port()!=Some(0),"OCI authority cannot contain credentials/query/fragment or invalid port");
 let host=url.host_str().context("OCI hostname absent")?;
 let host_ok=if host.contains(':'){host.trim_matches(['[',']']).parse::<std::net::Ipv6Addr>().is_ok()}else{host.len()<=253&&host.split('.').all(|s|!s.is_empty()&&s.len()<=63&&s.as_bytes()[0].is_ascii_alphanumeric()&&s.as_bytes()[s.len()-1].is_ascii_alphanumeric()&&s.bytes().all(|c|c.is_ascii_alphanumeric()||c==b'-'))};
 ensure!(host_ok,"invalid OCI registry hostname");
 let raw=reference.strip_prefix("oci://").and_then(|s|s.split_once('/')).map(|(_,p)|p).context("OCI repository absent")?;
 let(repo,digest)=raw.rsplit_once('@').context("OCI digest absent")?;
 ensure!(repo.split('/').all(|s|!s.is_empty()&&s!="."&&s!=".."&&s.as_bytes()[0].is_ascii_alphanumeric()&&s.as_bytes()[s.len()-1].is_ascii_alphanumeric()&&s.bytes().all(|c|c.is_ascii_lowercase()||c.is_ascii_digit()||b"._-".contains(&c))),"OCI repository path unsafe");
 let hex=digest.strip_prefix("sha256:").context("OCI SHA256 pin required")?;
 ensure!(hex.len()==64&&hex.bytes().all(|c|c.is_ascii_digit()||(b'a'..=b'f').contains(&c)),"OCI digest invalid");
 Ok(())
}
pub fn load(a: &Artifact, policy: &Policy) -> Result<Prepared> {
    let accepted = policy
        .handoff
        .accepted_digest
        .as_deref()
        .context("legacy accepted artifact digest absent")?;
    ensure!(
        policy.handoff.applied_digest.as_deref() == Some(accepted),
        "legacy applied/accepted artifacts differ"
    );
    validate_reference(&a.reference)?;
    ensure!(
        a.reference
                .ends_with(&format!("@{}", a.oci_manifest_sha256))
            && a.oci_manifest_sha256 == accepted,
        "artifact reference differs from trusted legacy accepted digest"
    );
    let root = Path::new(&a.directory)
        .canonicalize()
        .context("prepared artifact directory absent; no fallback")?;
    let manifest_bytes = read(&root, "oci-manifest.json", 1024 * 1024)?;
    ensure!(
        digest(&manifest_bytes) == a.oci_manifest_sha256,
        "raw OCI manifest digest mismatch"
    );
    let receipt = read(&root, "preparation-receipt.json", 2 * 1024 * 1024)?;
    ensure!(
        digest(&receipt) == a.preparation_receipt_sha256,
        "approved owner preparation evidence changed"
    );
    let r: Value = serde_json::from_slice(&receipt)?;
    // These fields describe reviewed preparation evidence, not self-authenticating
    // claims. Its exact SHA is part of explicit approval of the full Config digest.
    ensure!(
        r["reference"] == a.reference
            && r["payloadSha256"] == a.payload_sha256
            && r["sourceRevision"] == a.source_revision
            && r["certificateSourceCommit"] == a.certificate_source_commit
            && r["signatureVerified"] == true
            && r["verifier"] == "official-cosign-pinned",
        "prepared artifact is not bound to reviewed signature/provenance evidence"
    );
    let evidence = read(&root, "signature-verification.json", 2 * 1024 * 1024)?;
    ensure!(
        r["verificationEvidenceSHA256"] == digest(&evidence),
        "approved signature preparation evidence bytes changed"
    );
    let proof: Value = serde_json::from_slice(&evidence)?;
    let proof = proof
        .as_array()
        .context("prepared signature proof absent")?;
    ensure!(
        !proof.is_empty()
            && proof
                .iter()
                .all(|p| p["critical"]["image"]["docker-manifest-digest"] == a.oci_manifest_sha256)
            && proof.iter().any(|p| p["optional"]["githubWorkflowSha"]
                == a.certificate_source_commit
                && p["optional"]["Subject"] == r["certificateIdentity"]
                && p["optional"]["Issuer"] == "https://token.actions.githubusercontent.com"),
        "prepared signature/source proof differs from approved evidence"
    );
    let m: Value = serde_json::from_slice(&manifest_bytes)?;
    let layers = m["layers"].as_array().context("OCI layers absent")?;
    let descriptors: Vec<_> = layers
        .iter()
        .filter(|l| l["digest"] == a.layer_sha256)
        .collect();
    ensure!(
        descriptors.len() == 1,
        "accepted payload descriptor absent or ambiguous"
    );
    let layer = read(&root, "layer.tar.gz", 14 * 1024 * 1024)?;
    ensure!(
        digest(&layer) == a.layer_sha256
            && descriptors[0]["size"].as_u64() == Some(layer.len() as u64),
        "signed layer digest or size mismatch"
    );
    let mut expanded = vec![];
    flate2::read::GzDecoder::new(layer.as_slice())
        .take(24 * 1024 * 1024 + 1)
        .read_to_end(&mut expanded)?;
    ensure!(
        expanded.len() <= 24 * 1024 * 1024,
        "expanded OCI layer too large"
    );
    let mut outer = tar::Archive::new(expanded.as_slice());
    let mut extracted = None;
    for entry in outer.entries()? {
        let mut entry = entry?;
        let name = entry
            .path()?
            .to_str()
            .context("non-UTF8 layer path")?
            .to_owned();
        if name == "." && entry.header().entry_type().is_dir() {
            continue;
        }
        ensure!(
            entry.header().entry_type().is_file()
                && ["release.bundle", "bundle-metadata.json"].contains(&name.as_str())
                && entry.size() <= 12 * 1024 * 1024,
            "unexpected OCI layer member"
        );
        if name == "release.bundle" {
            ensure!(extracted.is_none(), "duplicate release payload");
            let mut b = vec![];
            entry.read_to_end(&mut b)?;
            extracted = Some(b);
        }
    }
    let payload = read(&root, "release.bundle", 12 * 1024 * 1024)?;
    ensure!(
        extracted.as_ref() == Some(&payload) && digest(&payload) == a.payload_sha256,
        "original signed layer payload mismatch"
    );
    let mut decompressed = vec![];
    flate2::read::GzDecoder::new(payload.as_slice())
        .take(24 * 1024 * 1024 + 1)
        .read_to_end(&mut decompressed)?;
    ensure!(
        decompressed.len() <= 24 * 1024 * 1024,
        "expanded legacy bundle too large"
    );
    let mut archive = tar::Archive::new(decompressed.as_slice());
    let mut members = std::collections::BTreeMap::new();
    for entry in archive.entries()? {
        let mut entry = entry?;
        ensure!(
            entry.header().entry_type().is_file() && entry.size() <= 12 * 1024 * 1024,
            "unsafe bundle member"
        );
        let name = entry
            .path()?
            .to_str()
            .context("non-UTF8 archive path")?
            .to_owned();
        ensure!(
            ["manifest.json", "objects.json"].contains(&name.as_str())
                && !members.contains_key(&name),
            "unexpected/duplicate archive member"
        );
        let mut b = vec![];
        entry.read_to_end(&mut b)?;
        members.insert(name, b);
    }
    ensure!(members.len() == 2, "incomplete legacy bundle");
    let manifest: Value = serde_json::from_slice(&members["manifest.json"])?;
    let objects: Value = serde_json::from_slice(&members["objects.json"])?;
    ensure!(
        canonical(&manifest)? == members["manifest.json"]
            && canonical(&objects)? == members["objects.json"],
        "legacy bundle JSON not canonical"
    );
    ensure!(
        manifest["schemaVersion"] == "delivery.re8ch.com/release-bundle/v1alpha1"
            && manifest["releaseId"].as_str() == policy.handoff.release_id.as_deref()
            && manifest["revision"] == a.source_revision
            && manifest["objectsFile"] == "objects.json",
        "legacy release/source identity mismatch"
    );
    let rendered = digest(&members["objects.json"]);
    ensure!(
        manifest["renderedDigest"] == rendered,
        "rendered payload digest mismatch"
    );
    let mut objects = objects
        .as_array()
        .context("legacy objects must be an array")?
        .clone();
    ensure!(
        !objects.is_empty() && objects.len() <= 500,
        "legacy inventory size invalid"
    );
    let mut inventory = objects.iter().map(identity).collect::<Result<Vec<_>>>()?;
    inventory.sort();
    ensure!(
        inventory.windows(2).all(|w| w[0] != w[1]),
        "duplicate legacy object identity"
    );
    ensure!(
        manifest["inventory"] == json!(inventory)
            && manifest["inventoryDigest"] == digest(&canonical(&json!(inventory))?),
        "signed legacy inventory mismatch"
    );
    let restricted = objects
        .iter()
        .any(|v| v.get("_re8chRestrictedPayload").is_some());
    if restricted {
        let plain_pin=a.materialized_objects_sha256.as_deref().context("opaque signed artifact requires reviewed cipher/plain preparation; no live-state fallback")?;
        ensure!(
            r["rawCipherObjectsSha256"] == rendered
                && r["materializedPlainObjectsSha256"] == plain_pin
                && r["materializer"] == "official-sops-pinned"
                && r["privateKeyPersisted"] == false,
            "controlled decryption receipt not bound to cipher/plain pins"
        );
        let plain_bytes = read(&root, "materialized-objects.json", 10 * 1024 * 1024)?;
        ensure!(
            digest(&plain_bytes) == plain_pin,
            "materialized plaintext bytes changed"
        );
        let plain: Value = serde_json::from_slice(&plain_bytes)?;
        ensure!(
            canonical(&plain)? == plain_bytes,
            "materialized JSON not canonical"
        );
        let plain = plain
            .as_array()
            .context("materialized objects must be an array")?;
        validate_materialized(&objects,plain)?;
        objects = plain.clone();
    } else {
        ensure!(
            a.materialized_objects_sha256.is_none(),
            "unnecessary plaintext override of clear signed artifact refused"
        );
    }
    Ok(Prepared {
        objects,
        rendered_sha256: rendered,
    })
}
// Existing API defaults and unrelated labels may be present, but every signed
// declarative value must match. Arrays remain exact: never silently drop peers,
// routes, container args, rules or endpoint ordering.
pub(super) fn subset(expected: &Value, actual: &Value) -> bool {
    match expected {
        Value::Object(m) => m
            .iter()
            .all(|(k, v)| actual.get(k).is_some_and(|a| subset(v, a))),
        _ => expected == actual,
    }
}
/// Explicit one-shot snapshot baseline. The signed bytes remain unchanged and
/// authorize inventory/provenance, not a claim that current values were signed.
pub fn effective_baseline(prepared: &Prepared, snapshot: &Snapshot, mode: Option<&str>) -> Result<Prepared> {
    if mode.is_none() {
        preserves(prepared, snapshot)?;
        return Ok(Prepared { objects: prepared.objects.clone(), rendered_sha256: prepared.rendered_sha256.clone() });
    }
    ensure!(mode == Some("approved-live-snapshot"), "unsupported explicit baselineMode");
    ensure!(prepared.objects.len() == snapshot.objects.len(), "approved snapshot inventory differs from signed inventory");
    let mut seen = BTreeSet::new();
    let mut objects = vec![];
    for original in &prepared.objects {
        let id = identity(original)?;
        ensure!(seen.insert(id.clone()), "duplicate signed identity");
        let found: Vec<_> = snapshot.objects.iter().filter(|o| identity(&o.document).ok().as_deref() == Some(&id)).collect();
        ensure!(found.len() == 1 && original["apiVersion"] == found[0].document["apiVersion"], "approved snapshot exact identity/version differs from original signed inventory");
        objects.push(content(&found[0].document)?);
    }
    Ok(Prepared { objects, rendered_sha256: prepared.rendered_sha256.clone() })
}
pub fn preserves(prepared: &Prepared, snapshot: &Snapshot) -> Result<()> {
    ensure!(
        prepared.objects.len() == snapshot.objects.len(),
        "adoption inventory differs from accepted signed artifact"
    );
    for desired in &prepared.objects {
        let id = identity(desired)?;
        let matches: Vec<_> = snapshot
            .objects
            .iter()
            .filter(|o| identity(&o.document).ok().as_deref() == Some(&id))
            .collect();
        ensure!(
            matches.len() == 1,
            "signed resource missing or ambiguous in target snapshot"
        );
        ensure!(subset(&content(desired)?,&content(&matches[0].document)?),"signed desired values differ from live declarative configuration; explicit owner review/republication required");
    }
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn source_subset_preserves_defaults_but_rejects_config_arrays_and_rbac_changes() {
        let live = json!({"spec":{"a":1,"serverDefault":true,"routes":["a","b"]},"rules":[{"verbs":["get","patch"]}]});
        assert!(subset(&json!({"spec":{"a":1}}), &live));
        assert!(!subset(&json!({"spec":{"a":2}}), &live));
        assert!(!subset(&json!({"spec":{"routes":["a"]}}), &live));
        assert!(!subset(&json!({"rules":[{"verbs":["*"]}]}), &live));
    }
}

#[cfg(test)]mod materialization_tests{use super::*;#[test]fn rejects_cipher_plain_identity_version_and_unpinned_image_changes_without_claiming_crypto_verification(){
 let cipher=json!({"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":"test","namespace":"fixture"},"_re8chRestrictedPayload":"synthetic cipher: integrity unit only, not real MAC evidence"});
 let mut plain=json!({"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":"test","namespace":"fixture"},"spec":{"template":{"spec":{"containers":[{"name":"test","image":"example.invalid/test@sha256:1111111111111111111111111111111111111111111111111111111111111111"}]}}}});
 assert!(validate_materialized(&[cipher.clone()],&[plain.clone()]).is_ok());plain["metadata"]["name"]=json!("different");assert!(validate_materialized(&[cipher.clone()],&[plain.clone()]).is_err());plain["metadata"]["name"]=json!("test");plain["spec"]["template"]["spec"]["containers"][0]["image"]=json!("repo:latest");assert!(validate_materialized(&[cipher.clone()],&[plain]).is_err());assert!(validate_materialized(&[cipher.clone()],&[cipher]).is_err());
}}

#[cfg(test)]mod reference_tests{use super::*;#[test]fn customer_harbor_references_are_valid_without_runtime_fetch_and_unsafe_refs_fail(){let d="a".repeat(64);assert!(validate_reference(&format!("oci://harbor.customer.example:5443/customer/network@sha256:{d}")).is_ok());assert!(validate_reference(&format!("oci://ghcr.io/team/network@sha256:{d}")).is_ok());for bad in [format!("oci://user:password@harbor.example/customer/network@sha256:{d}"),format!("oci://harbor.example/a/../network@sha256:{d}"),format!("oci://harbor.example/a/%2e%2e/network@sha256:{d}"),format!("oci://harbor.example/network@sha256:{d}?token=x"),format!("oci://harbor.example/network@sha256:{d}#fragment"),format!("oci://harbor.example/network@sha256:{d}\n"),"oci://harbor.example/network:latest".into()]{assert!(validate_reference(&bad).is_err());}}}

#[cfg(test)]
mod approved_snapshot_tests {
    use super::*;
    #[test]
    fn explicit_live_mode_retains_values_but_never_changes_inventory_or_original_bytes() {
        let (policy, mut snapshot)=super::super::tests::fixture();
        let mut source=snapshot.objects[0].document.clone();
        source["spec"]["business-config"]=json!("old");
        snapshot.objects[0].document["spec"]["business-config"]=json!("approved-current");
        let prepared=Prepared{objects:vec![source],rendered_sha256:"unchanged-origin".into()};
        let raw=serde_json::to_vec(&prepared.objects).unwrap();
        assert!(effective_baseline(&prepared,&snapshot,None).is_err());
        let effective=effective_baseline(&prepared,&snapshot,Some("approved-live-snapshot")).unwrap();
        assert_eq!(effective.objects[0]["spec"]["business-config"],"approved-current");
        assert_eq!(serde_json::to_vec(&prepared.objects).unwrap(),raw);
        assert!(effective_baseline(&prepared,&snapshot,Some("anything-else")).is_err());
        snapshot.objects[0].document["metadata"]["name"]=json!("different-inventory");
        assert!(effective_baseline(&prepared,&snapshot,Some("approved-live-snapshot")).is_err());
        let _=policy;
    }
}
