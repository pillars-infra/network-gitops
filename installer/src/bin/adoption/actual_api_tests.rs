
use super::*;
fn pinned(path: &str, v: &Value) -> Pin {
    Pin {
        path: path.into(),
        uid: v["metadata"]["uid"].as_str().unwrap().into(),
        resource_version: v["metadata"]["resourceVersion"].as_str().unwrap().into(),
        content_sha256: hash(&serde_json::to_vec(&content(v).unwrap()).unwrap()),
        previous_installation: None,
        allowed_managers: BTreeSet::from(["legacy-ssa-test".into()]),
        relinquish_managers: BTreeSet::from(["legacy-ssa-test".into()]),
    }
}
#[tokio::test]
#[ignore = "requires exact guarded disposable pillars-infra-acceptance cluster"]
async fn real_ssa_reservation_rollback_and_field_transfer() -> Result<()> {
    let file = std::env::var("PILLARS_ADOPTION_TEST_KUBECONFIG")
        .context("explicit test kubeconfig required")?;
    let expected = std::env::var("PILLARS_ADOPTION_TEST_TARGET_UID")
        .context("explicit test target UID required")?;
    let evidence = std::path::PathBuf::from(
        std::env::var("PILLARS_ADOPTION_TEST_PRIVATE_OUTPUT").context("private output required")?,
    );
    ensure!(
        expected != "2c164",
        "production UID cannot be a test fixture"
    );
    let (client, server) = kube(&std::fs::read_to_string(&file)?)?;
    ensure!(
        get(&client, &server, "/api/v1/namespaces/kube-system").await?["metadata"]["uid"]
            == expected,
        "test target UID mismatch"
    );
    let nodes = get(&client, &server, "/api/v1/nodes").await?;
    let nodes = nodes["items"].as_array().context("node list absent")?;
    ensure!(
        nodes.len() == 1
            && nodes[0]["metadata"]["name"] == "pillars-infra-acceptance-control-plane",
        "test must target exact dedicated kind node"
    );
    let lease_path =
        "/apis/coordination.k8s.io/v1/namespaces/kube-system/leases/pillars-infra-installer";
    let l = client.get(format!("{server}{lease_path}")).send().await?;
    if l.status().is_success() {
        let v: Value = l.json().await?;
        ensure!(
            v["spec"]["holderIdentity"]
                .as_str()
                .unwrap_or("")
                .is_empty(),
            "occupied fixture lease: never steal or delete"
        );
    } else {
        ensure!(
            l.status() == reqwest::StatusCode::NOT_FOUND,
            "test lease unreadable"
        );
    }
    std::fs::create_dir_all(&evidence)?;
    let ns = format!("adoption-api-{}", uuid::Uuid::new_v4().simple());
    let r = client
        .post(format!("{server}/api/v1/namespaces"))
        .json(&json!({"apiVersion":"v1","kind":"Namespace","metadata":{"name":ns}}))
        .send()
        .await?;
    ensure!(r.status().is_success(), "fixture namespace create failed");
    let object_path = format!("/api/v1/namespaces/{ns}/configmaps/business");
    let state_path = format!("/api/v1/namespaces/{ns}/configmaps/synthetic-state");
    let object=ssa(&client,&server,&object_path,&json!({"apiVersion":"v1","kind":"ConfigMap","metadata":{"name":"business","namespace":ns},"data":{"business-key":"preserve-value"}}),"legacy-ssa-test",false).await?;
    let state=ssa(&client,&server,&state_path,&json!({"apiVersion":"v1","kind":"ConfigMap","metadata":{"name":"synthetic-state","namespace":ns,"annotations":{"infra.pillars.io/handoff-protocol":"suspended-state-cas-marker/v1"}},"data":{"accepted-state.json":json!({"releaseId":"synthetic-legacy-test","suspended":true,"acceptedDigest":"sha256:synthetic","appliedDigest":"sha256:synthetic"}).to_string()}}),"legacy-ssa-test",false).await?;
    let make = |obj: &Value, st: &Value| Policy {
        target_uid: expected.clone(),
        objects: vec![pinned(&object_path, obj)],
        handoff: Handoff {
            pin: pinned(&state_path, st),
            release_id: Some("synthetic-legacy-test".into()),
            accepted_digest: Some("sha256:synthetic".into()),
            applied_digest: Some("sha256:synthetic".into()),
        },
    };
    let policy = make(&object, &state);
    let mut wrong_target:Policy=serde_json::from_value(serde_json::to_value(&policy)?)?;
    wrong_target.target_uid="different-explicit-cluster".into();
    ensure!(reserve(&wrong_target,Path::new(&file),&hash(&serde_json::to_vec(&wrong_target)?),&evidence.join("negative-target.json")).await.is_err(),"wrong actual cluster UID must refuse");
    let mut wrong_rv:Policy=serde_json::from_value(serde_json::to_value(&policy)?)?;
    wrong_rv.objects[0].resource_version="0".into();
    ensure!(reserve(&wrong_rv,Path::new(&file),&hash(&serde_json::to_vec(&wrong_rv)?),&evidence.join("negative-resource-version.json")).await.is_err(),"stale resourceVersion must refuse");
    ensure!(get(&client,&server,&object_path).await?["metadata"]["resourceVersion"]==object["metadata"]["resourceVersion"]&&get(&client,&server,&state_path).await?["metadata"]["resourceVersion"]==state["metadata"]["resourceVersion"],"negative preflight changed resource/state");
    let digest = hash(&serde_json::to_vec(&policy)?);
    let receipt = evidence.join("reservation-rollback.json");
    reserve(&policy, Path::new(&file), &digest, &receipt).await?;
    rollback(&policy, Path::new(&file), &digest, &receipt).await?;
    let after = get(&client, &server, &object_path).await?;
    ensure!(
        after["metadata"]["uid"] == object["metadata"]["uid"] && after["data"] == object["data"],
        "metadata rollback changed identity or customer data"
    );
    let state_after = get(&client, &server, &state_path).await?;
    let policy = make(&after, &state_after);
    let digest = hash(&serde_json::to_vec(&policy)?);
    let receipt = evidence.join("field-transfer.json");
    let snapshot = Snapshot {
        target_uid: expected.clone(),
        objects: vec![Observed {
            path: object_path.clone(),
            document: after,
        }],
        handoff: Observed {
            path: state_path.clone(),
            document: state_after,
        },
    };
    reserve(&policy, Path::new(&file), &digest, &receipt).await?;
    let result = reconcile_preserved(
        &policy,
        &snapshot,
        &artifact::Prepared {
            objects: vec![content(&object)?],
            rendered_sha256: "synthetic-not-a-production-artifact".into(),
        },
        Path::new(&file),
        &receipt,
    )
    .await?;
    let final_object = get(&client, &server, &object_path).await?;
    ensure!(
        final_object["metadata"]["uid"] == object["metadata"]["uid"]
            && final_object["data"] == object["data"],
        "field transfer changed customer data/UID"
    );
    ensure!(
        manager_fields(&final_object, "legacy-ssa-test").is_empty()
            && !manager_fields(&final_object, NATIVE_MANAGER).is_empty(),
        "old manager did not relinquish fields"
    );
    rollback_transfer(&policy, &snapshot, Path::new(&file), &receipt).await?;
    let restored = get(&client, &server, &object_path).await?;
    ensure!(
        restored["metadata"]["uid"] == object["metadata"]["uid"]
            && restored["data"] == object["data"]
            && !manager_fields(&restored, "legacy-ssa-test").is_empty()
            && manager_fields(&restored, NATIVE_MANAGER).is_empty(),
        "field handback failed"
    );
    private_json(
        &evidence.join("summary.json"),
        &json!({"scope":"real disposable Kube API synthetic ConfigMap; no production objects/artifacts used","namespace":ns,"targetUID":expected,"metadataRollbackPassed":true,"actualWrongTargetRejected":true,"actualStaleRVRejected":true,"negativeCasesNoResourceWrites":true,"fieldTransferPassed":true,"uidRetained":true,"customerDataUnchanged":true,"legacyWriterRemainsSuspended":true,"oldManagerFieldsEmpty":true,"productionAdoptionVerified":false,"receiptState":result["state"]}),
    )?;
    let cleanup=client.delete(format!("{server}/api/v1/namespaces/{ns}")).json(&json!({"apiVersion":"v1","kind":"DeleteOptions","preconditions":{"uid":get(&client,&server,&format!("/api/v1/namespaces/{ns}")).await?["metadata"]["uid"]}})).send().await?;
    ensure!(
        cleanup.status().is_success(),
        "owned fixture cleanup failed"
    );
    Ok(())
}
#[tokio::test]
#[ignore = "requires exact guarded disposable pillars-infra-acceptance cluster"]
async fn real_deployment_defaults_outside_fields_upgrade_and_rollback() -> Result<()> {
    let file = std::env::var("PILLARS_ADOPTION_TEST_KUBECONFIG")
        .context("explicit test kubeconfig required")?;
    let expected = std::env::var("PILLARS_ADOPTION_TEST_TARGET_UID")
        .context("explicit test target UID required")?;
    let evidence = std::path::PathBuf::from(
        std::env::var("PILLARS_ADOPTION_TEST_PRIVATE_OUTPUT").context("private output required")?,
    );
    ensure!(
        expected != "2c164",
        "production UID cannot be a test fixture"
    );
    let (client, server) = kube(&std::fs::read_to_string(&file)?)?;
    ensure!(
        get(&client, &server, "/api/v1/namespaces/kube-system").await?["metadata"]["uid"]
            == expected,
        "test target UID mismatch"
    );
    let nodes = get(&client, &server, "/api/v1/nodes").await?;
    let nodes = nodes["items"].as_array().context("node list absent")?;
    ensure!(
        nodes.len() == 1
            && nodes[0]["metadata"]["name"] == "pillars-infra-acceptance-control-plane",
        "test must target exact dedicated kind node"
    );
    let lease_path =
        "/apis/coordination.k8s.io/v1/namespaces/kube-system/leases/pillars-infra-installer";
    let l = client.get(format!("{server}{lease_path}")).send().await?;
    if l.status().is_success() {
        let v: Value = l.json().await?;
        ensure!(
            v["spec"]["holderIdentity"]
                .as_str()
                .unwrap_or("")
                .is_empty(),
            "occupied fixture lease: never steal or delete"
        );
    } else {
        ensure!(
            l.status() == reqwest::StatusCode::NOT_FOUND,
            "test lease unreadable"
        );
    }
    std::fs::create_dir_all(&evidence)?;
    let ns = format!("adoption-api-{}", uuid::Uuid::new_v4().simple());
    let r = client
        .post(format!("{server}/api/v1/namespaces"))
        .json(&json!({"apiVersion":"v1","kind":"Namespace","metadata":{"name":ns}}))
        .send()
        .await?;
    ensure!(r.status().is_success(), "fixture namespace create failed");
    let object_path = format!("/apis/apps/v1/namespaces/{ns}/deployments/business");
    let state_path = format!("/api/v1/namespaces/{ns}/configmaps/synthetic-state");
    let desired = json!({"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":"business","namespace":ns},"spec":{"replicas":0,"selector":{"matchLabels":{"app":"adoption-fixture"}},"template":{"metadata":{"labels":{"app":"adoption-fixture"}},"spec":{"containers":[{"name":"fixture","image":"example.invalid/fixture@sha256:1111111111111111111111111111111111111111111111111111111111111111","env":[{"name":"KEEP","value":"business-config"}],"ports":[{"containerPort":8080}]}]}}}});
    let mut outside = desired.clone();
    outside["metadata"]["annotations"] = json!({"legacy.example/outside":"retained"});
    ssa(
        &client,
        &server,
        &object_path,
        &outside,
        "legacy-ssa-test",
        false,
    )
    .await?;
    ssa(&client,&server,&object_path,&json!({"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":"business","namespace":ns,"annotations":{"customer.example/third":"retained"}}}),"third-legacy",false).await?;
    let mut object = get(&client, &server, &object_path).await?;
    for _ in 0..50 {
        if object["status"]["observedGeneration"] == object["metadata"]["generation"]
            && object["metadata"]["annotations"]["deployment.kubernetes.io/revision"] == "1"
        {
            break;
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
        object = get(&client, &server, &object_path).await?;
    }
    ensure!(
        object["status"]["observedGeneration"] == object["metadata"]["generation"],
        "synthetic Deployment controller not settled"
    );
    let state=ssa(&client,&server,&state_path,&json!({"apiVersion":"v1","kind":"ConfigMap","metadata":{"name":"synthetic-state","namespace":ns,"annotations":{"infra.pillars.io/handoff-protocol":"suspended-state-cas-marker/v1"}},"data":{"accepted-state.json":json!({"releaseId":"synthetic-legacy-test","suspended":true,"acceptedDigest":"sha256:synthetic","appliedDigest":"sha256:synthetic"}).to_string()}}),"legacy-ssa-test",false).await?;
    let make = |obj: &Value, st: &Value| Policy {
        target_uid: expected.clone(),
        objects: vec![{
            let mut p = pinned(&object_path, obj);
            p.allowed_managers
                .extend(["third-legacy".into(), "kube-controller-manager".into()]);
            p
        }],
        handoff: Handoff {
            pin: pinned(&state_path, st),
            release_id: Some("synthetic-legacy-test".into()),
            accepted_digest: Some("sha256:synthetic".into()),
            applied_digest: Some("sha256:synthetic".into()),
        },
    };
    let policy = make(&object, &state);
    let digest = hash(&serde_json::to_vec(&policy)?);
    let receipt = evidence.join("reservation-rollback.json");
    reserve(&policy, Path::new(&file), &digest, &receipt).await?;
    rollback(&policy, Path::new(&file), &digest, &receipt).await?;
    let after = get(&client, &server, &object_path).await?;
    ensure!(
        after["metadata"]["uid"] == object["metadata"]["uid"] && after["spec"] == object["spec"],
        "metadata rollback changed identity or customer data"
    );
    let state_after = get(&client, &server, &state_path).await?;
    let policy = make(&after, &state_after);
    let digest = hash(&serde_json::to_vec(&policy)?);
    let receipt = evidence.join("field-transfer.json");
    let snapshot = Snapshot {
        target_uid: expected.clone(),
        objects: vec![Observed {
            path: object_path.clone(),
            document: after,
        }],
        handoff: Observed {
            path: state_path.clone(),
            document: state_after,
        },
    };
    reserve(&policy, Path::new(&file), &digest, &receipt).await?;
    let result = reconcile_preserved(
        &policy,
        &snapshot,
        &artifact::Prepared {
            objects: vec![desired.clone()],
            rendered_sha256: "synthetic-not-a-production-artifact".into(),
        },
        Path::new(&file),
        &receipt,
    )
    .await?;
    let final_object = get(&client, &server, &object_path).await?;
    ensure!(
        final_object["metadata"]["uid"] == object["metadata"]["uid"]
            && final_object["spec"] == object["spec"],
        "field transfer changed customer data/UID"
    );
    ensure!(
        manager_fields(&final_object, "legacy-ssa-test")
            .is_disjoint(&manager_fields(&final_object, NATIVE_MANAGER)),
        "legacy desired fields remain"
    );
    ensure!(
        final_object["metadata"]["annotations"]["legacy.example/outside"] == "retained"
            && final_object["metadata"]["annotations"]["customer.example/third"] == "retained",
        "outside fields changed"
    );
    ensure!(
        manager_fields(&final_object, "third-legacy") == manager_fields(&object, "third-legacy"),
        "third manager ownership changed"
    );
    ensure!(manager_fields(&final_object,"legacy-ssa-test").contains("f:metadata\0f:annotations\0f:legacy.example/outside"),"old manager outside-field ownership not retained");
    let prepared = artifact::Prepared {
        objects: vec![desired.clone()],
        rendered_sha256: "synthetic-no-production-signature-claim".into(),
    };
    let mut upgrade = desired_apply(&prepared, &final_object, &policy.target_uid)?;
    upgrade["spec"]["template"]["spec"]["containers"][0]["image"]=json!("example.invalid/fixture@sha256:2222222222222222222222222222222222222222222222222222222222222222");
    let upgraded = ssa(
        &client,
        &server,
        &object_path,
        &upgrade,
        NATIVE_MANAGER,
        true,
    )
    .await?;
    ensure!(
        upgraded["spec"]["template"]["spec"]["containers"][0]["image"]
            == upgrade["spec"]["template"]["spec"]["containers"][0]["image"],
        "new native image dry-run failed"
    );
    ensure!(
        upgraded["metadata"]["annotations"]["legacy.example/outside"] == "retained",
        "upgrade dry-run lost outside field"
    );
    ensure!(
        get(&client, &server, &object_path).await?["spec"] == object["spec"],
        "upgrade dry-run unexpectedly mutated spec"
    );
    rollback_transfer(&policy, &snapshot, Path::new(&file), &receipt).await?;
    let restored = get(&client, &server, &object_path).await?;
    ensure!(
        restored["metadata"]["uid"] == object["metadata"]["uid"]
            && restored["spec"] == object["spec"]
            && !manager_fields(&restored, "legacy-ssa-test").is_empty()
            && manager_fields(&restored, NATIVE_MANAGER).is_empty(),
        "field handback failed"
    );
    private_json(
        &evidence.join("summary.json"),
        &json!({"scope":"real disposable Kube API replicas-zero synthetic Deployment with defaults/list selectors; no production objects/artifacts used","namespace":ns,"targetUID":expected,"metadataRollbackPassed":true,"fieldTransferPassed":true,"nativeImageUpgradeDryRunNoConflict":true,"thirdManagerOwnershipUnchanged":true,"outsideFieldsPreserved":true,"ownershipRollbackPassed":true,"uidRetained":true,"customerDataUnchanged":true,"legacyWriterRemainsSuspended":true,"legacyDesiredValueFieldsRelinquished":true,"productionAdoptionVerified":false,"receiptState":result["state"]}),
    )?;
    let cleanup=client.delete(format!("{server}/api/v1/namespaces/{ns}")).json(&json!({"apiVersion":"v1","kind":"DeleteOptions","preconditions":{"uid":get(&client,&server,&format!("/api/v1/namespaces/{ns}")).await?["metadata"]["uid"]}})).send().await?;
    ensure!(
        cleanup.status().is_success(),
        "owned fixture cleanup failed"
    );
    Ok(())
}
#[tokio::test]
#[ignore="requires guarded dedicated kind; diagnoses legacy Update manager handoff"]
async fn real_helm_update_manager_boundary()->Result<()>{
 let file=std::path::PathBuf::from(std::env::var("PILLARS_ADOPTION_TEST_KUBECONFIG")?);let target=std::env::var("PILLARS_ADOPTION_TEST_TARGET_UID")?;let output=std::path::PathBuf::from(std::env::var("PILLARS_ADOPTION_TEST_PRIVATE_OUTPUT")?);std::fs::create_dir_all(&output)?;
 let(client,server)=kube(&std::fs::read_to_string(&file)?)?;ensure!(get(&client,&server,"/api/v1/namespaces/kube-system").await?["metadata"]["uid"]==target,"wrong target");let nodes=get(&client,&server,"/api/v1/nodes").await?;ensure!(nodes["items"].as_array().is_some_and(|a|a.len()==1&&a[0]["metadata"]["name"]=="pillars-infra-acceptance-control-plane"),"not dedicated kind");
 let ns=format!("helm-update-{}",uuid::Uuid::new_v4().simple());let response=client.post(format!("{server}/api/v1/namespaces")).json(&json!({"apiVersion":"v1","kind":"Namespace","metadata":{"name":ns}})).send().await?;ensure!(response.status().is_success(),"namespace create failed");
 let path=format!("/apis/apps/v1/namespaces/{ns}/deployments/example");let state_path=format!("/api/v1/namespaces/{ns}/configmaps/synthetic-state");let desired=json!({"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":"example","namespace":ns},"spec":{"replicas":0,"selector":{"matchLabels":{"app":"helm-update"}},"template":{"metadata":{"labels":{"app":"helm-update"}},"spec":{"containers":[{"name":"app","image":"example.invalid/fixture@sha256:1111111111111111111111111111111111111111111111111111111111111111","env":[{"name":"KEEP","value":"preserve"}]}]}}}});
 let response=client.post(format!("{server}/apis/apps/v1/namespaces/{ns}/deployments")).query(&[("fieldManager","helm")]).json(&desired).send().await?;ensure!(response.status().is_success(),"helm Update create failed");
 let outside=json!([{"op":"add","path":"/metadata/annotations","value":{"outside.example/keep":"unchanged"}}]);
 let response=client.patch(format!("{server}{path}")).query(&[("fieldManager","helm")]).header("Content-Type","application/json-patch+json").body(serde_json::to_vec(&outside)?).send().await?;ensure!(response.status().is_success(),"outside fixture patch failed");
 let mut object=get(&client,&server,&path).await?;for _ in 0..40{if object["status"]["observedGeneration"]==object["metadata"]["generation"]{break}tokio::time::sleep(Duration::from_millis(100)).await;object=get(&client,&server,&path).await?;}
 ensure!(object["metadata"]["managedFields"].as_array().unwrap().iter().any(|e|e["manager"]=="helm"&&e["operation"]=="Update"),"fixture did not establish Update owner");
 let state=ssa(&client,&server,&state_path,&json!({"apiVersion":"v1","kind":"ConfigMap","metadata":{"namespace":ns,"name":"synthetic-state","annotations":{"infra.pillars.io/handoff-protocol":"suspended-state-cas-marker/v1"}},"data":{"accepted-state.json":json!({"releaseId":"synthetic-helm-update","suspended":true,"acceptedDigest":"sha256:synthetic","appliedDigest":"sha256:synthetic"}).to_string()}}),"legacy-state",false).await?;
 let pin=|path:&str,v:&Value|Pin{path:path.into(),uid:v["metadata"]["uid"].as_str().unwrap().into(),resource_version:v["metadata"]["resourceVersion"].as_str().unwrap().into(),content_sha256:hash(&serde_json::to_vec(&content(v).unwrap()).unwrap()),previous_installation:None,allowed_managers:BTreeSet::from(["helm".into(),"kube-controller-manager".into(),"legacy-state".into()]),relinquish_managers:BTreeSet::from(["helm".into()])};
 let policy=Policy{target_uid:target.clone(),objects:vec![pin(&path,&object)],handoff:Handoff{pin:pin(&state_path,&state),release_id:Some("synthetic-helm-update".into()),accepted_digest:Some("sha256:synthetic".into()),applied_digest:Some("sha256:synthetic".into())}};let digest=hash(&serde_json::to_vec(&policy)?);let snapshot=Snapshot{target_uid:target.clone(),objects:vec![Observed{path:path.clone(),document:object.clone()}],handoff:Observed{path:state_path,document:state}};let receipt=output.join("receipt.json");reserve(&policy,&file,&digest,&receipt).await?;
 let outcome=reconcile_preserved(&policy,&snapshot,&artifact::Prepared{objects:vec![desired],rendered_sha256:"synthetic-real-api-not-signature".into()},&file,&receipt).await;
 let after=get(&client,&server,&path).await?;ensure!(after["metadata"]["uid"]==object["metadata"]["uid"]&&after["spec"]==object["spec"],"Update test changed spec/UID");ensure!(after["metadata"]["annotations"]["outside.example/keep"]=="unchanged","outside field changed");
 ensure!(manager_fields(&after,"helm").iter().any(|p|p.contains("outside.example/keep")),"outside Update ownership lost");
 ensure!(outcome.is_ok(),"Update handoff failed: {:?}",outcome.as_ref().err());
 let overlap=manager_fields(&after,"helm").intersection(&manager_fields(&after,NATIVE_MANAGER)).count();
 let report=json!({"scope":"real dedicated kind POST fieldManager=helm establishes Update owner","namespace":ns,"success":outcome.is_ok(),"error":outcome.as_ref().err().map(|e|e.to_string()),"legacyDesiredFieldOverlap":overlap,"uidRetained":true,"specUnchanged":true,"outsideFieldAndOwnerRetained":true,"productionMutationPerformed":false});private_json(&output.join("summary.json"),&report)?;println!("{}",report);Ok(())
}

#[tokio::test]
#[ignore="requires exact guarded dedicated kind for approved-live snapshot migration"]
async fn real_approved_live_env_and_route_array_baseline() -> Result<()> {
    let file=std::path::PathBuf::from(std::env::var("PILLARS_ADOPTION_TEST_KUBECONFIG")?);
    let target=std::env::var("PILLARS_ADOPTION_TEST_TARGET_UID")?;
    let out=std::path::PathBuf::from(std::env::var("PILLARS_ADOPTION_TEST_PRIVATE_OUTPUT")?);
    std::fs::create_dir_all(&out)?;
    let(client,server)=kube(&std::fs::read_to_string(&file)?)?;
    ensure!(get(&client,&server,"/api/v1/namespaces/kube-system").await?["metadata"]["uid"]==target,"wrong target");
    let nodes=get(&client,&server,"/api/v1/nodes").await?;
    ensure!(nodes["items"].as_array().is_some_and(|a|a.len()==1&&a[0]["metadata"]["name"]=="pillars-infra-acceptance-control-plane"),"not dedicated kind");
    let ns=format!("approved-live-{}",uuid::Uuid::new_v4().simple());
    let response=client.post(format!("{server}/api/v1/namespaces")).json(&json!({"apiVersion":"v1","kind":"Namespace","metadata":{"name":ns}})).send().await?;
    ensure!(response.status().is_success(),"create namespace rejected");
    let deployment=json!({"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":"example","namespace":ns},"spec":{"replicas":0,"selector":{"matchLabels":{"app":"approved-live"}},"template":{"metadata":{"labels":{"app":"approved-live"}},"spec":{"containers":[{"name":"app","image":"example.invalid/fixture@sha256:1111111111111111111111111111111111111111111111111111111111111111","env":[{"name":"LOCAL_CLUSTER_REF","value":"old-source"}]}]}}}});
    let ingress=json!({"apiVersion":"networking.k8s.io/v1","kind":"Ingress","metadata":{"name":"routes","namespace":ns},"spec":{"rules":[{"host":"old.fixture.invalid","http":{"paths":[{"path":"/old","pathType":"Prefix","backend":{"service":{"name":"unrouted-fixture","port":{"number":80}}}}]}}]}});
    let originals=vec![deployment,ingress];
    let mut live=originals.clone();
    live[0]["spec"]["template"]["spec"]["containers"][0]["env"][0]["value"]=json!("approved-live");
    live[1]["spec"]["rules"][0]["host"]=json!("new.fixture.invalid");
    live[1]["spec"]["rules"][0]["http"]["paths"][0]["path"]=json!("/current");
    let mut extra=live[1]["spec"]["rules"][0].clone();extra["host"]=json!("second.fixture.invalid");live[1]["spec"]["rules"].as_array_mut().unwrap().push(extra);
    let paths=vec![format!("/apis/apps/v1/namespaces/{ns}/deployments/example"),format!("/apis/networking.k8s.io/v1/namespaces/{ns}/ingresses/routes")];
    for(path,doc)in paths.iter().zip(&live){
        let collection=path.rsplit_once('/').unwrap().0;
        let r=client.post(format!("{server}{collection}")).query(&[("fieldManager","helm")]).json(doc).send().await?;
        ensure!(r.status().is_success(),"create live fixture rejected: {}",r.status());
    }
    tokio::time::sleep(Duration::from_secs(1)).await;
    let mut observed=vec![];
    for path in &paths {observed.push(Observed{path:path.clone(),document:get(&client,&server,path).await?});}
    let state_path=format!("/api/v1/namespaces/{ns}/configmaps/synthetic-state");
    let state=ssa(&client,&server,&state_path,&json!({"apiVersion":"v1","kind":"ConfigMap","metadata":{"namespace":ns,"name":"synthetic-state","annotations":{"infra.pillars.io/handoff-protocol":"suspended-state-cas-marker/v1"}},"data":{"accepted-state.json":json!({"releaseId":"synthetic-approved-live","suspended":true,"acceptedDigest":"sha256:synthetic","appliedDigest":"sha256:synthetic"}).to_string()}}),"legacy-state",false).await?;
    let pin=|path:&str,v:&Value|Pin{path:path.into(),uid:v["metadata"]["uid"].as_str().unwrap().into(),resource_version:v["metadata"]["resourceVersion"].as_str().unwrap().into(),content_sha256:hash(&serde_json::to_vec(&content(v).unwrap()).unwrap()),previous_installation:None,allowed_managers:BTreeSet::from(["helm".into(),"kube-controller-manager".into(),"legacy-state".into()]),relinquish_managers:BTreeSet::from(["helm".into()])};
    let policy=Policy{target_uid:target.clone(),objects:observed.iter().map(|o|pin(&o.path,&o.document)).collect(),handoff:Handoff{pin:pin(&state_path,&state),release_id:Some("synthetic-approved-live".into()),accepted_digest:Some("sha256:synthetic".into()),applied_digest:Some("sha256:synthetic".into())}};
    let snapshot=Snapshot{target_uid:target.clone(),objects:observed,handoff:Observed{path:state_path,document:state}};
    review(&policy,&snapshot)?;
    let original_bytes=serde_json::to_vec(&originals)?;
    let prepared=artifact::Prepared{objects:originals,rendered_sha256:"synthetic-provenance-not-a-signature".into()};
    ensure!(artifact::effective_baseline(&prepared,&snapshot,None).is_err(),"strict path unexpectedly accepted drift");
    let effective=artifact::effective_baseline(&prepared,&snapshot,Some("approved-live-snapshot"))?;
    ensure!(serde_json::to_vec(&prepared.objects)?==original_bytes,"original prepared source mutated");
    let receipt=out.join("receipt.json");let digest=hash(&serde_json::to_vec(&policy)?);
    reserve(&policy,&file,&digest,&receipt).await?;
    let result=reconcile_preserved(&policy,&snapshot,&effective,&file,&receipt).await?;
    for o in &snapshot.objects {
        let v=get(&client,&server,&o.path).await?;
        ensure!(v["metadata"]["uid"]==o.document["metadata"]["uid"]&&v["spec"]==o.document["spec"],"approved live value or UID changed");
        ensure!(manager_fields(&v,"helm").is_disjoint(&manager_fields(&v,NATIVE_MANAGER)),"old manager still owns transferred fields");
    }
    private_json(&out.join("summary.json"),&json!({"scope":"real dedicated kind synthetic original source differs from explicitly approved live Deployment env and Ingress route array; no production signature acceptance claimed","namespace":ns,"state":result["state"],"strictModeRejectedDrift":true,"approvedLiveModePassed":true,"uidRetained":true,"allLiveSpecsUnchanged":true,"envPreserved":true,"routeArrayPreserved":true,"rawOriginalSourceUnchanged":true,"signedSourceProvenanceOnly":true,"versionUpgraded":false,"productionMutationPerformed":false}))?;
    Ok(())
}

#[tokio::test]
#[ignore="requires guarded dedicated kind; tests exact Apply ownership CAS without list reordering"]
async fn real_apply_handoff_preserves_associative_list_order()->Result<()>{
 let file=std::path::PathBuf::from(std::env::var("PILLARS_ADOPTION_TEST_KUBECONFIG")?);let target=std::env::var("PILLARS_ADOPTION_TEST_TARGET_UID")?;let output=std::path::PathBuf::from(std::env::var("PILLARS_ADOPTION_TEST_PRIVATE_OUTPUT")?);std::fs::create_dir_all(&output)?;
 let(client,server)=kube(&std::fs::read_to_string(&file)?)?;ensure!(get(&client,&server,"/api/v1/namespaces/kube-system").await?["metadata"]["uid"]==target,"wrong target");let nodes=get(&client,&server,"/api/v1/nodes").await?;ensure!(nodes["items"].as_array().is_some_and(|a|a.len()==1&&a[0]["metadata"]["name"]=="pillars-infra-acceptance-control-plane"),"not dedicated kind");
 let ns=format!("apply-cas-{}",uuid::Uuid::new_v4().simple());let response=client.post(format!("{server}/api/v1/namespaces")).json(&json!({"apiVersion":"v1","kind":"Namespace","metadata":{"name":ns}})).send().await?;ensure!(response.status().is_success(),"namespace create failed");
 let path=format!("/apis/apps/v1/namespaces/{ns}/deployments/example");let state_path=format!("/api/v1/namespaces/{ns}/configmaps/synthetic-state");let desired=json!({"apiVersion":"apps/v1","kind":"Deployment","metadata":{"name":"example","namespace":ns},"spec":{"replicas":0,"selector":{"matchLabels":{"app":"apply-cas"}},"template":{"metadata":{"labels":{"app":"apply-cas"}},"spec":{"containers":[{"name":"app","image":"example.invalid/fixture@sha256:1111111111111111111111111111111111111111111111111111111111111111","env":[{"name":"Z_LAST","value":"z"},{"name":"A_FIRST","value":"a"}]}]}}}});
 let _created=ssa(&client,&server,&path,&desired,"helm",false).await?;
 let outside=json!([{"op":"add","path":"/metadata/annotations","value":{"outside.example/keep":"unchanged"}}]);
 let response=client.patch(format!("{server}{path}")).query(&[("fieldManager","helm")]).header("Content-Type","application/json-patch+json").body(serde_json::to_vec(&outside)?).send().await?;ensure!(response.status().is_success(),"outside fixture patch failed");
 let mut object=get(&client,&server,&path).await?;for _ in 0..40{if object["status"]["observedGeneration"]==object["metadata"]["generation"]{break}tokio::time::sleep(Duration::from_millis(100)).await;object=get(&client,&server,&path).await?;}
 ensure!(object["metadata"]["managedFields"].as_array().unwrap().iter().any(|e|e["manager"]=="helm"&&e["operation"]=="Apply"),"fixture did not establish Apply owner");
 let state=ssa(&client,&server,&state_path,&json!({"apiVersion":"v1","kind":"ConfigMap","metadata":{"namespace":ns,"name":"synthetic-state","annotations":{"infra.pillars.io/handoff-protocol":"suspended-state-cas-marker/v1"}},"data":{"accepted-state.json":json!({"releaseId":"synthetic-apply-cas","suspended":true,"acceptedDigest":"sha256:synthetic","appliedDigest":"sha256:synthetic"}).to_string()}}),"legacy-state",false).await?;
 let pin=|path:&str,v:&Value|Pin{path:path.into(),uid:v["metadata"]["uid"].as_str().unwrap().into(),resource_version:v["metadata"]["resourceVersion"].as_str().unwrap().into(),content_sha256:hash(&serde_json::to_vec(&content(v).unwrap()).unwrap()),previous_installation:None,allowed_managers:BTreeSet::from(["helm".into(),"kube-controller-manager".into(),"legacy-state".into()]),relinquish_managers:BTreeSet::from(["helm".into()])};
 let policy=Policy{target_uid:target.clone(),objects:vec![pin(&path,&object)],handoff:Handoff{pin:pin(&state_path,&state),release_id:Some("synthetic-apply-cas".into()),accepted_digest:Some("sha256:synthetic".into()),applied_digest:Some("sha256:synthetic".into())}};let digest=hash(&serde_json::to_vec(&policy)?);let snapshot=Snapshot{target_uid:target.clone(),objects:vec![Observed{path:path.clone(),document:object.clone()}],handoff:Observed{path:state_path,document:state}};let receipt=output.join("receipt.json");reserve(&policy,&file,&digest,&receipt).await?;
 let outcome=reconcile_preserved(&policy,&snapshot,&artifact::Prepared{objects:vec![desired],rendered_sha256:"synthetic-real-api-not-signature".into()},&file,&receipt).await;
 let after=get(&client,&server,&path).await?;ensure!(after["metadata"]["uid"]==object["metadata"]["uid"]&&after["spec"]==object["spec"],"Apply test changed spec/UID");ensure!(after["metadata"]["annotations"]["outside.example/keep"]=="unchanged","outside field changed");
 ensure!(manager_fields(&after,"helm").iter().any(|p|p.contains("outside.example/keep")),"outside Apply ownership lost");
 ensure!(outcome.is_ok(),"Apply handoff failed: {:?}",outcome.as_ref().err());
 let overlap=manager_fields(&after,"helm").intersection(&manager_fields(&after,NATIVE_MANAGER)).count();
 // Exercise the same exact CAS at the subsequent standard customer-owner handoff.
 let mut standard=content(&after)?;standard["metadata"]["uid"]=after["metadata"]["uid"].clone();standard["metadata"]["resourceVersion"]=after["metadata"]["resourceVersion"].clone();
 let coowned=ssa(&client,&server,&path,&standard,"pillars-installer",false).await?;
 ensure!(coowned["spec"]==after["spec"],"standard coownership reordered approved lists");
 let transferred=manager_fields(&coowned,NATIVE_MANAGER);
 let body=ownership_relinquish_patch(&coowned,NATIVE_MANAGER,"pillars-installer",&transferred)?;
 let preview=patch(&client,&server,&path,&body,true).await?;
 ensure!(content(&preview)?==content(&coowned)?,"finalizer CAS preview changed approved values");
 let final_owned=patch(&client,&server,&path,&body,false).await?;
 ensure!(content(&final_owned)?==content(&coowned)?&&manager_fields(&final_owned,NATIVE_MANAGER).is_empty(),"final customer-owner CAS failed");
 let report=json!({"scope":"real dedicated kind Apply owner with deliberately nonlexical env list","namespace":ns,"success":outcome.is_ok(),"error":outcome.as_ref().err().map(|e|e.to_string()),"legacyDesiredFieldOverlap":overlap,"uidRetained":true,"specUnchanged":true,"outsideFieldAndOwnerRetained":true,"standardCustomerOwnerCASPassed":true,"productionMutationPerformed":false});private_json(&output.join("summary.json"),&report)?;println!("{}",report);Ok(())
}
