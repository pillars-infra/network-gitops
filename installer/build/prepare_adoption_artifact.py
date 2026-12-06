"""Owner/CI preparation only. Runtime needs neither Python nor cosign/account login."""
import argparse, hashlib, json, pathlib, subprocess, tarfile, io, os

def sha(b):
    return 'sha256:' + hashlib.sha256(b).hexdigest()

def canonical(v):
    return (json.dumps(v, sort_keys=True, separators=(',', ':'), ensure_ascii=False) + '\n').encode()

def require(condition, message):
    if not condition:
        raise ValueError(message)

def validate_reference(reference):
    import re
    from urllib.parse import urlsplit
    require(isinstance(reference,str) and reference.startswith('oci://') and reference.isascii() and not any(c.isspace() or ord(c)<32 or ord(c)==127 for c in reference) and not any(c in reference for c in ['%', '?', '#', '\\']), 'strict immutable OCI reference required')
    u=urlsplit(reference)
    require(u.scheme=='oci' and u.hostname and not u.username and u.password is None and not u.query and not u.fragment and u.port!=0,'OCI authority cannot contain credentials/query/fragment or invalid port')
    if ':' in u.hostname:
        import ipaddress
        ipaddress.IPv6Address(u.hostname)
    else:
        require(len(u.hostname)<=253 and all(0<len(p)<=63 and re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?',p) for p in u.hostname.split('.')),'invalid OCI registry hostname')
    raw=reference.removeprefix('oci://').partition('/')[2]
    repo,sep,digest=raw.rpartition('@')
    require(sep and re.fullmatch(r'sha256:[0-9a-f]{64}',digest) is not None,'OCI SHA256 pin required')
    require(all(re.fullmatch(r'[a-z0-9](?:[a-z0-9._-]*[a-z0-9])?',p) is not None and p not in ['.','..'] for p in repo.split('/')),'OCI repository path unsafe')
    return reference

def main():
    p = argparse.ArgumentParser()
    p.add_argument('--cosign', required=True)
    p.add_argument('--cosign-sha256', required=True)
    p.add_argument('--reference', required=True)
    p.add_argument('--identity', required=True)
    p.add_argument('--source-revision', required=True)
    p.add_argument('--certificate-source-commit', required=True)
    p.add_argument('--layer', required=True)
    p.add_argument('--oci-manifest', required=True)
    p.add_argument('--payload', required=True)
    p.add_argument('--output', required=True)
    p.add_argument('--sops')
    p.add_argument('--sops-sha256')
    p.add_argument('--local-image', help='Official cosign save layout; verify locally without registry account')
    a = p.parse_args()
    binary = pathlib.Path(a.cosign).resolve(strict=True)
    require(sha(binary.read_bytes()) == a.cosign_sha256, 'official pinned verifier SHA mismatch')
    reference = a.reference
    validate_reference(reference)
    manifest_bytes = pathlib.Path(a.oci_manifest).read_bytes()
    require(sha(manifest_bytes) == reference.rsplit('@', 1)[1], 'raw OCI manifest mismatch')
    manifest = json.loads(manifest_bytes)
    payload = pathlib.Path(a.payload).read_bytes()
    require(len(payload) <= 12 * 1024 * 1024, 'payload too large')
    payload_sha = sha(payload)
    layer = pathlib.Path(a.layer).read_bytes()
    layer_sha = sha(layer)
    matching = [x for x in manifest['layers'] if x['digest'] == layer_sha and x['size'] == len(layer)]
    require(len(matching) == 1, 'signed layer descriptor absent or ambiguous')
    with tarfile.open(fileobj=io.BytesIO(layer), mode='r:gz') as outer:
        require(all(x.name in ['.', 'release.bundle', 'bundle-metadata.json'] and ((x.name=='.' and x.isdir()) or (x.isfile() and x.size<=12*1024*1024)) for x in outer), 'unsafe original OCI layer')
        require(outer.extractfile('release.bundle').read()==payload, 'original signed layer payload mismatch')
    with tarfile.open(fileobj=io.BytesIO(payload), mode='r:gz') as t:
        require(t.getnames() == ['manifest.json', 'objects.json'], 'unexpected archive members')
        for x in t:
            require(x.isfile() and x.size <= 12 * 1024 * 1024, 'unsafe archive member')
        bundle_raw = t.extractfile('manifest.json').read()
        objects_raw = t.extractfile('objects.json').read()
    bundle = json.loads(bundle_raw)
    objects = json.loads(objects_raw)
    require(canonical(bundle) == bundle_raw and canonical(objects) == objects_raw, 'noncanonical signed payload')
    require(bundle['revision'] == a.source_revision and bundle['renderedDigest'] == sha(objects_raw), 'source/rendered mismatch')
    verify_command=[str(binary), 'verify', '--certificate-identity', a.identity, '--certificate-oidc-issuer', 'https://token.actions.githubusercontent.com', '--output', 'json']
    if a.local_image:
        verify_command.extend(['--local-image', str(pathlib.Path(a.local_image).resolve(strict=True))])
    else:
        verify_command.append(reference.removeprefix('oci://'))
    verified = subprocess.run(verify_command, capture_output=True, check=False, timeout=180)
    if verified.returncode:
        raise SystemExit('Original immutable artifact signature verification failed or unreadable; no prepared output created')
    signature = json.loads(verified.stdout)
    require(isinstance(signature, list) and signature, 'no verified signature evidence')
    for entry in signature:
        require(entry['critical']['image']['docker-manifest-digest'] == reference.rsplit('@', 1)[1], 'signature digest differs')
    require(any(x.get('optional',{}).get('githubWorkflowSha')==a.certificate_source_commit for x in signature), 'verified certificate source commit mismatch')
    # Optional controlled materialization happens only AFTER original signature
    # admission. The owner node supplies its existing custody key in the child
    # environment; this helper never serializes or returns that environment.
    materialized = None
    materializer_sha = None
    if any('_re8chRestrictedPayload' in item for item in objects):
        require(a.sops and a.sops_sha256, 'restricted payload requires explicit pinned official SOPS preparation; no live fallback')
        sops_binary = pathlib.Path(a.sops).resolve(strict=True)
        materializer_sha = sha(sops_binary.read_bytes())
        require(materializer_sha==a.sops_sha256, 'SOPS binary SHA mismatch')
        materialized_objects=[]
        def identity(item):
            return {'apiVersion':item['apiVersion'],'kind':item['kind'],'metadata':{k:item['metadata'][k] for k in ['name','namespace'] if k in item['metadata']}}
        def pinned_images(value):
            if isinstance(value,dict):
                for k,v in value.items():
                    if k=='image' and isinstance(v,str):
                        import re
                        require(re.fullmatch(r'[^@]+@sha256:[0-9a-f]{64}',v) is not None, 'materialized runtime image is not pinned')
                    pinned_images(v)
            elif isinstance(value,list):
                for v in value:pinned_images(v)
        for item in objects:
            if '_re8chRestrictedPayload' not in item:
                materialized_objects.append(item)
                continue
            require(set(item)=={'apiVersion','kind','metadata','_re8chRestrictedPayload'} and item['metadata']==identity(item)['metadata'], 'invalid opaque restricted identity envelope')
            wrapper=json.loads(item['_re8chRestrictedPayload'])
            require(wrapper.get('sops',{}).get('age') and wrapper.get('sops',{}).get('mac','').startswith('ENC[AES256_GCM,') and wrapper.get('payload','').startswith('ENC[AES256_GCM,'), 'restricted authenticated SOPS envelope absent')
            decrypted=subprocess.run([str(sops_binary),'--decrypt','--input-type','json','--output-type','json','/dev/stdin'],input=item['_re8chRestrictedPayload'].encode(),capture_output=True,check=False,timeout=60)
            require(decrypted.returncode==0 and len(decrypted.stdout)<=10*1024*1024, 'controlled SOPS materialization failed; private body suppressed')
            plain=json.loads(json.loads(decrypted.stdout)['payload'])
            require(identity(plain)==identity(item) and 'sops' not in plain and '_re8chRestrictedPayload' not in plain, 'restricted plaintext identity mismatch')
            pinned_images(plain)
            materialized_objects.append(plain)
        materialized=canonical(materialized_objects)
        require(len(materialized)<=10*1024*1024,'materialized artifact too large')
    receipt = {'certificateSourceCommit':a.certificate_source_commit,'schemaVersion': 1, 'reference': reference, 'payloadSha256': payload_sha, 'sourceRevision': a.source_revision, 'signatureVerified': True, 'verifier': 'official-cosign-pinned', 'verifierSHA256': a.cosign_sha256, 'certificateIdentity': a.identity, 'certificateIssuer': 'https://token.actions.githubusercontent.com', 'verificationEvidenceSHA256': sha(verified.stdout), 'runtimeCryptographicVerification': False, 'trustModel': 'Owner approves exact preparation receipt and artifact pins in reviewed config; signer JSON is not self-authenticating'}
    if materialized is not None:
        receipt.update({'rawCipherObjectsSha256':sha(objects_raw),'materializedPlainObjectsSha256':sha(materialized),'materializer':'official-sops-pinned','materializerSHA256':materializer_sha,'privateKeyPersisted':False,'keyCustody':'owner-provided child process environment; not exported or returned'})
    root = pathlib.Path(a.output)
    root.mkdir(mode=448, parents=True, exist_ok=False)

    def write(name, b):
        fd = os.open(root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 384)
        with os.fdopen(fd, 'wb') as f:
            f.write(b)
            f.flush()
            os.fsync(f.fileno())
    write('oci-manifest.json', manifest_bytes)
    write('release.bundle', payload)
    write('layer.tar.gz', layer)
    if materialized is not None:
        write('materialized-objects.json',materialized)
    write('signature-verification.json', verified.stdout)
    receipt_bytes = canonical(receipt)
    write('preparation-receipt.json', receipt_bytes)
    anchor = {'layerSha256':layer_sha,'certificateSourceCommit':a.certificate_source_commit,'directory': str(root.resolve()), 'reference': reference, 'ociManifestSha256': sha(manifest_bytes), 'payloadSha256': payload_sha, 'sourceRevision': a.source_revision, 'preparationReceiptSha256': sha(receipt_bytes)}
    if materialized is not None:
        anchor['materializedObjectsSha256']=sha(materialized)
    write('prepared-anchor.json', canonical(anchor))
    print(json.dumps(anchor, indent=2))
if __name__ == '__main__':
    main()
