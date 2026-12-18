use super::*;
use std::collections::HashSet;

pub(super) fn ids<'de, D: serde::Deserializer<'de>>(d: D) -> Result<Option<Vec<String>>, D::Error> {
    Vec::<String>::deserialize(d).map(Some)
}

pub(super) fn validate(ids: &[String], desired: &Value, baseline: &Value) -> Result<()> {
    let selected: HashSet<_> = ids.iter().map(String::as_str).collect();
    ensure!(
        !ids.is_empty() && ids.len() == selected.len(),
        "empty or duplicate write scope"
    );
    let mut previous = baseline.clone();
    let mut found = 0;
    for (i, r) in desired["resources"]
        .as_array()
        .context("missing resources")?
        .iter()
        .enumerate()
    {
        if selected.contains(r["id"].as_str().context("missing ID")?) {
            ensure!(
                r["ownership"] == "infra-managed" && r["retain"] == false,
                "scope requires managed resources"
            );
            ensure!(
                previous["resources"].get(i).is_some(),
                "scope cannot create resources"
            );
            previous["resources"][i]["document"] = r["document"].clone();
            found += 1;
        }
    }
    ensure!(
        found == ids.len() && previous == *desired,
        "unknown ID or change outside write scope"
    );
    Ok(())
}

pub(super) fn route_defaults(doc: &mut Value) {
    if doc["apiVersion"] != "gateway.networking.k8s.io/v1" || doc["kind"] != "HTTPRoute" {
        return;
    }
    if let Some(parents) = doc
        .pointer_mut("/spec/parentRefs")
        .and_then(Value::as_array_mut)
    {
        for p in parents.iter_mut().filter_map(Value::as_object_mut) {
            p.entry("group")
                .or_insert(json!("gateway.networking.k8s.io"));
            p.entry("kind").or_insert(json!("Gateway"));
        }
    }
    if let Some(rules) = doc.pointer_mut("/spec/rules").and_then(Value::as_array_mut) {
        for rule in rules {
            if let Some(refs) = rule.get_mut("backendRefs").and_then(Value::as_array_mut) {
                for b in refs.iter_mut().filter_map(Value::as_object_mut) {
                    b.entry("group").or_insert(json!(""));
                    b.entry("kind").or_insert(json!("Service"));
                    b.entry("weight").or_insert(json!(1));
                }
            }
        }
    }
}

#[test]
fn scope_requires_complete_delta() {
    let old = json!({"resources":[{"id":"api","document":{},"ownership":"infra-managed","retain":false},{"id":"gateway","document":{}}]});
    let mut new = old.clone();
    new["resources"][0]["document"]["image"] = json!("new");
    let ids = vec![String::from("api")];
    assert!(validate(&ids, &new, &old).is_ok());
    for bad in [
        vec![],
        vec!["missing".into()],
        vec!["api".into(), "api".into()],
    ] {
        assert!(validate(&bad, &new, &old).is_err());
    }
    new["resources"][1]["document"]["port"] = json!(1);
    assert!(validate(&ids, &new, &old).is_err());
}
#[test]
fn preserve_explicit_references() {
    let mut d = json!({"apiVersion":"gateway.networking.k8s.io/v1","kind":"HTTPRoute","spec":{"parentRefs":[{"name":"p"}],"rules":[{"backendRefs":[{"name":"s"},{"kind":"Custom","group":"example.org","weight":0}]}]}});
    let custom = d["spec"]["rules"][0]["backendRefs"][1].clone();
    route_defaults(&mut d);
    assert_eq!(d["spec"]["parentRefs"][0]["kind"], "Gateway");
    assert_eq!(
        d["spec"]["rules"][0]["backendRefs"],
        json!([{"name":"s","group":"","kind":"Service","weight":1},custom])
    );
}
