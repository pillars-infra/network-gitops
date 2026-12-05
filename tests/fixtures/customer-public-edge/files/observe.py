"""Test adapter for customer-managed ingress: publish only measured transport facts."""
import json,os,socket,ssl,time,urllib.request
root='/var/run/secrets/kubernetes.io/serviceaccount/'
ctx=ssl.create_default_context(cafile=root+'ca.crt')
ctx.minimum_version=ssl.TLSVersion.TLSv1_2
transport_ctx=ssl.create_default_context()
transport_ctx.minimum_version=ssl.TLSVersion.TLSv1_2
api='https://'+os.environ['KUBERNETES_SERVICE_HOST']+':'+os.environ['KUBERNETES_SERVICE_PORT']
name=os.environ['EDGE_NAME'];address=os.environ['EDGE_ADDRESS'];hostname=os.environ['EDGE_HOSTNAME']
while True:
    measured={}
    for proto,port in [('http',80),('https',443)]:
        try:
            s=socket.create_connection((address,port),timeout=3)
            if proto=='https':s=transport_ctx.wrap_socket(s,server_hostname=hostname)
            with s:
                s.sendall(('GET /ready HTTP/1.1\r\nHost: '+hostname+'\r\nConnection: close\r\n\r\n').encode())
                measured[proto]=s.recv(256).split(b' ')[1]==b'200'
        except Exception:measured[proto]=False
    body={'status':{'gatewayPath':{'address':address,'reachable':measured['https']},'protocolProbes':measured}}
    req=urllib.request.Request(api+'/apis/networking.re8ch.com/v1alpha1/publicedges/'+name+'/status',
        data=json.dumps(body).encode(),method='PATCH',headers={'Authorization':'Bearer '+open(root+'token').read().strip(),'Content-Type':'application/merge-patch+json'})
    try:
        with urllib.request.urlopen(req,context=ctx,timeout=10) as r:r.read()
        print(json.dumps({'observedTransport':measured}),flush=True)
    except Exception as e:print(type(e).__name__,flush=True)
    time.sleep(10)
