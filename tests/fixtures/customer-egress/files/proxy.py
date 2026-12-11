import http.server,os,select,socket,socketserver,urllib.parse
allowed=set(os.environ['ALLOWED_HOSTS'].split(','))
class Proxy(http.server.BaseHTTPRequestHandler):
 def do_GET(self):
  if self.path=='/ready':self.send_response(200);self.end_headers();return
  self.send_error(405)
 def do_CONNECT(self):
  host,port=self.path.rsplit(':',1)
  if host not in allowed or int(port)!=443:self.send_error(403);return
  try:up=socket.create_connection((host,int(port)),timeout=5)
  except OSError:self.send_error(502);return
  print('CONNECT '+host,flush=True)
  self.send_response(200);self.end_headers()
  with up:
   pair=[self.connection,up]
   while True:
    ready,_,_=select.select(pair,[],[],15)
    if not ready:return
    for source in ready:
     data=source.recv(65536)
     if not data:return
     (up if source is self.connection else self.connection).sendall(data)
class Server(socketserver.ThreadingMixIn,http.server.HTTPServer):daemon_threads=True
Server(('0.0.0.0',3128),Proxy).serve_forever()
