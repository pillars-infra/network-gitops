use super::*;

pub(super) const BACKEND: &str = "flannel.alpha.coreos.com/backend-type";

pub(super) struct Evidence {
    config: Value,
    nodes: Value,
    agents: Value,
}

impl Evidence {
    pub(super) async fn read(p: &crate::Plan) -> Result<Self> {
        use reqwest::Method;
        Ok(Self {
            config: crate::request(
                p,
                Method::GET,
                "/api/v1/namespaces/kube-system/configmaps/cilium-config",
                None,
            )
            .await?,
            nodes: crate::request(p, Method::GET, "/apis/cilium.io/v2/ciliumnodes", None).await?,
            agents: crate::request(
                p,
                Method::GET,
                "/api/v1/namespaces/kube-system/pods?labelSelector=k8s-app%3Dcilium",
                None,
            )
            .await?,
        })
    }

    pub(super) fn corroborates(&self, node: &Value, sets: &Value, target: &str) -> bool {
        let meta = &node["metadata"];
        let name = &meta["name"];
        let uid = &meta["uid"];
        let cidrs = &node["spec"]["podCIDRs"];
        if meta["annotations"][BACKEND] != "vxlan"
            || !name.as_str().is_some_and(|s| !s.is_empty())
            || !uid.as_str().is_some_and(|s| !s.is_empty())
            || !cidrs.as_array().is_some_and(|v| !v.is_empty())
            || self.config["metadata"]["annotations"]["infra.pillars.io/installation"] != target
            || self.config["data"]["cni-exclusive"] != "true"
            || self.config["data"]["custom-cni-conf"] != "false"
        {
            return false;
        }
        let Some(conditions) = node["status"]["conditions"].as_array() else {
            return false;
        };
        if !conditions.iter().any(|c| {
            c["type"] == "NetworkUnavailable"
                && c["status"] == "False"
                && c["reason"] == "CiliumIsUp"
        }) {
            return false;
        }
        if !self.nodes["items"].as_array().is_some_and(|list| {
            list.iter().any(|n| {
                n["metadata"]["name"] == *name
                    && n["metadata"]["deletionTimestamp"].is_null()
                    && n["spec"]["ipam"]["podCIDRs"] == *cidrs
                    && n["metadata"]["ownerReferences"]
                        .as_array()
                        .is_some_and(|refs| {
                            refs.iter().any(|r| {
                                r["kind"] == "Node" && r["name"] == *name && r["uid"] == *uid
                            })
                        })
            })
        }) {
            return false;
        }
        // Offline inventory preserves the last binding. It is not a live health claim.
        match conditions.iter().find(|c| c["type"] == "Ready") {
            Some(c) if c["status"] == "Unknown" && c["reason"] == "NodeStatusUnknown" => {
                return true
            }
            Some(c) if c["status"] == "True" => (),
            _ => return false,
        }
        let Some(ds) = sets["items"].as_array().and_then(|items| {
            items.iter().find(|s| {
                s["metadata"]["namespace"] == "kube-system"
                    && s["metadata"]["name"] == "cilium"
                    && s["metadata"]["annotations"]["infra.pillars.io/installation"] == target
            })
        }) else {
            return false;
        };
        let Some(owner) = ds["metadata"]["uid"].as_str() else {
            return false;
        };
        self.agents["items"].as_array().is_some_and(|pods| {
            pods.iter().any(|p| {
                p["spec"]["nodeName"] == *name
                    && p["metadata"]["deletionTimestamp"].is_null()
                    && p["metadata"]["ownerReferences"]
                        .as_array()
                        .is_some_and(|refs| {
                            refs.iter().any(|r| {
                                r["kind"] == "DaemonSet"
                                    && r["uid"] == owner
                                    && r["controller"] == true
                            })
                        })
                    && p["status"]["conditions"].as_array().is_some_and(|cs| {
                        cs.iter()
                            .any(|c| c["type"] == "Ready" && c["status"] == "True")
                    })
            })
        })
    }
}

#[test]
fn historical_vxlan_requires_bound_cilium() {
    use serde_json::json;
    let mut n = json!({"metadata":{"name":"n","uid":"u","annotations":{(BACKEND):"vxlan"}},"spec":{"podCIDRs":["10.1.0.0/24"]},"status":{"conditions":[{"type":"NetworkUnavailable","status":"False","reason":"CiliumIsUp"},{"type":"Ready","status":"True"}]}});
    let ds = json!({"items":[{"metadata":{"namespace":"kube-system","name":"cilium","uid":"ds","annotations":{"infra.pillars.io/installation":"a"}}}]});
    let mut e = Evidence {
        config: json!({"metadata":{"annotations":{"infra.pillars.io/installation":"a"}},"data":{"cni-exclusive":"true","custom-cni-conf":"false"}}),
        nodes: json!({"items":[{"metadata":{"name":"n","ownerReferences":[{"kind":"Node","name":"n","uid":"u"}]},"spec":{"ipam":{"podCIDRs":["10.1.0.0/24"]}}}]}),
        agents: json!({"items":[{"metadata":{"ownerReferences":[{"kind":"DaemonSet","controller":true,"uid":"ds"}]},"spec":{"nodeName":"n"},"status":{"conditions":[{"type":"Ready","status":"True"}]}}]}),
    };
    assert!(e.corroborates(&n, &ds, "a"));
    assert!(!e.corroborates(&n, &ds, "b"));
    e.agents = json!({"items":[]});
    assert!(!e.corroborates(&n, &ds, "a"));
    n["status"]["conditions"][1] =
        json!({"type":"Ready","status":"Unknown","reason":"NodeStatusUnknown"});
    assert!(e.corroborates(&n, &ds, "a"));
    n["metadata"]["uid"] = json!("replaced");
    assert!(!e.corroborates(&n, &ds, "a"));
}
