pub(super) fn kube(s: &str) -> anyhow::Result<(reqwest::Client, String)> {
    let v: Value = serde_yaml::from_str(s)?;
    let ctx = v["current-context"]
        .as_str()
        .ok_or_else(|| anyhow::anyhow!("current-context missing"))?;
    let c = v["contexts"]
        .as_array()
        .and_then(|a| a.iter().find(|x| x["name"] == ctx))
        .ok_or_else(|| anyhow::anyhow!("context missing"))?;
    let cluster = &v["clusters"]
        .as_array()
        .ok_or_else(|| anyhow::anyhow!("clusters missing"))?
        .iter()
        .find(|x| x["name"] == c["context"]["cluster"])
        .ok_or_else(|| anyhow::anyhow!("cluster missing"))?["cluster"];
    anyhow::ensure!(
        cluster["insecure-skip-tls-verify"] != true,
        "insecure TLS prohibited"
    );
    let server = cluster["server"]
        .as_str()
        .ok_or_else(|| anyhow::anyhow!("server missing"))?
        .trim_end_matches('/')
        .to_string();
    anyhow::ensure!(server.starts_with("https://"), "HTTPS required");
    let ca = decode(
        cluster["certificate-authority-data"]
            .as_str()
            .ok_or_else(|| anyhow::anyhow!("embedded CA required"))?,
    )?;
    let endpoint = reqwest::Url::parse(&server)?;
    anyhow::ensure!(
        endpoint.username().is_empty()
            && endpoint.password().is_none()
            && endpoint.query().is_none()
            && endpoint.fragment().is_none(),
        "cluster URL cannot contain credentials/query/fragment"
    );
    let mut b = reqwest::Client::builder()
        .https_only(true)
        .tls_built_in_root_certs(false)
        .redirect(reqwest::redirect::Policy::none())
        .timeout(std::time::Duration::from_secs(60));
    let roots = reqwest::Certificate::from_pem_bundle(&ca)?;
    anyhow::ensure!(!roots.is_empty(), "customer CA bundle empty");
    for root in roots {
        b = b.add_root_certificate(root);
    }
    let users = v["users"]
        .as_array()
        .ok_or_else(|| anyhow::anyhow!("users missing"))?;
    let u = &users
        .iter()
        .find(|x| x["name"] == c["context"]["user"])
        .ok_or_else(|| anyhow::anyhow!("user missing"))?["user"];
    if let Some(t) = u["token"].as_str() {
        let mut h = reqwest::header::HeaderMap::new();
        h.insert("Authorization", format!("Bearer {t}").parse()?);
        b = b.default_headers(h)
    } else {
        let mut pem =
            decode(u["client-certificate-data"].as_str().ok_or_else(|| {
                anyhow::anyhow!("embedded client certificate or token required")
            })?)?;
        pem.extend(decode(
            u["client-key-data"]
                .as_str()
                .ok_or_else(|| anyhow::anyhow!("embedded client key required"))?,
        )?);
        b = b.identity(reqwest::Identity::from_pem(&pem)?)
    }
    Ok((b.build()?, server))
}
