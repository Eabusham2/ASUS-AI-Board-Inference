#!/usr/bin/env python3
"""Bonsai v5 web gateway: PIN session, persistent chats, existing guarded model/NPU.

No legacy bearer key is sent to browsers. The legacy supervisor's private key
remains available exclusively to the local llama-server and NPU worker.
"""
from __future__ import annotations
import http.cookies, ipaddress, json, os, re, ssl, subprocess, threading, time
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
import supervisor as core
from pin_store import Store

APP = Path('/app/static')
STATE_PATH = os.environ.get('BONSAI_STATE_DIR','/state')
STORE = None
COOKIE = 'bonsai_session'
APP_VERSION = '7.1.0-pin4'
COOKIE_SECURE = os.environ.get('BONSAI_COOKIE_SECURE','false').lower() == 'true'
REMOTE_PROXY_IP = os.environ.get('BONSAI_REMOTE_PROXY_IP','').strip()
PUBLIC_MODE = os.environ.get('BONSAI_PUBLIC_MODE','false').lower() == 'true'
MAX_BODY = 240_000
HTTPS_ENABLED = os.environ.get('BONSAI_HTTPS_ENABLE','true').lower() == 'true'
HTTPS_PORT = int(os.environ.get('BONSAI_HTTPS_INTERNAL_PORT','8443'))
REMOTE_PORT = int(os.environ.get('BONSAI_REMOTE_PORT','58437'))
TLS_HOST = os.environ.get('BONSAI_TLS_HOST','bonsai.local')

class Gateway(core.Handler):
    def log_request(self,code='-',size='-'):
        if self.command == 'POST' and urlsplit(self.path).path == '/auth/login' and isinstance(code,int) and code >= 400:
            return
        super().log_request(code,size)

    def _pin_client(self):
        peer = self.client_address[0]
        if REMOTE_PROXY_IP and peer == REMOTE_PROXY_IP:
            try:
                address = ipaddress.IPv4Address(self.headers.get('X-Bonsai-Remote-Client',''))
                if not (address.is_unspecified or address.is_loopback or address.is_multicast):
                    return str(address), True
            except ValueError:
                pass
        return peer, False

    def end_headers(self):
        self.send_header('X-Bonsai-App-Version',APP_VERSION)
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Permissions-Policy','camera=(), microphone=(), geolocation=()')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        super().end_headers()

    def _session_token(self):
        try:
            jar=http.cookies.SimpleCookie()
            jar.load(self.headers.get('Cookie',''))
            return jar[COOKIE].value if COOKIE in jar else ''
        except (http.cookies.CookieError,ValueError,KeyError):return ''

    def authorized(self):
        if STORE.session(self._session_token()):return True
        self.json_out(401,{'error':'PIN login required'})
        return False

    def _cookie(self,value,maxage=43200):
        parts=[f'{COOKIE}={value}','Path=/','HttpOnly','SameSite=Strict',f'Max-Age={maxage}']
        if COOKIE_SECURE or isinstance(self.connection,ssl.SSLSocket):parts.append('Secure')
        self.send_header('Set-Cookie','; '.join(parts))

    def _reply(self,status,obj,cookie=None):
        b=json.dumps(obj).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Cache-Control','no-store')
        self.send_header('Content-Length',str(len(b)))
        self.send_header('Connection','close')
        self.close_connection=True
        if cookie is not None:self._cookie(*cookie)
        self.end_headers()
        self.wfile.write(b)

    def _read(self):
        if self.headers.get('Content-Type','').split(';')[0].lower()!='application/json':
            raise ValueError('JSON content type required')
        try:n=int(self.headers.get('Content-Length','0'))
        except ValueError: raise ValueError('Invalid request length')
        if not 2 <= n <= MAX_BODY:raise ValueError('Invalid body size')
        data=json.loads(self.rfile.read(n))
        if not isinstance(data,dict):raise ValueError('Expected JSON object')
        return data

    def _allow_action(self):
        if self.headers.get('X-Bonsai-Action')!='1':
            self._reply(403,{'error':'Missing CSRF action header'});return False
        origin=self.headers.get('Origin','')
        if origin and urlsplit(origin).netloc.lower()!=self.headers.get('Host','').lower():
            self._reply(403,{'error':'Cross-origin action blocked'});return False
        return True

    def _asset(self,path):
        files={'/':'index.html','/chat':'index.html','/dashboard':'index.html','/settings':'index.html', '/app.js':'app.js','/style.css':'style.css','/favicon.svg':'favicon.svg'}
        if path not in files:return False
        source=APP/files[path]
        mime={'index.html':'text/html','app.js':'application/javascript','style.css':'text/css','favicon.svg':'image/svg+xml'}[files[path]]
        data=source.read_bytes()
        self.send_response(200)
        self.send_header('Content-Type',mime+'; charset=utf-8')
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.end_headers();self.wfile.write(data)
        return True

    def do_GET(self):
        path=urlsplit(self.path).path
        if self._asset(path):return
        if path=='/api/version':
            self._reply(200,{'version':APP_VERSION,'screens':['chat','dashboard','settings'], 'pin_auth':True,'features':['streaming','persistent_chat','thinking','token_metrics','stop','regenerate','edit','rename','export','import','sampling','system_prompt','https_high_port']});return
        if path=='/auth/status':
            logged=STORE.session(self._session_token())
            self._reply(200,{'authenticated':logged,
                'must_change':bool(STORE.record['must_change']) if logged else False,
                'secure_cookie':COOKIE_SECURE})
            return
        if not self.authorized():return
        if path=='/api/chats':
            self._reply(200,{'chats':STORE.list_chats()});return
        if path=='/api/model':
            self._reply(200,{'id':'bonsai2-4b','name':'PrismML Ternary Bonsai 2 4B','file':core.MODEL.name,
               'context_target':core.CONTEXT,'kv_type':'Q4_0','speculation':'MTP draft 2',
               'generation_backend':'ARM CPU','npu_backend':'SyNAP MiniLM retrieval (hardware not yet verified)',
               'supports':['text','streaming','reasoning_if_model_emits','sampling','system_prompt'],
               'unsupported':['model_pull','arbitrary_model_switch','image_attachments','audio','tool_execution'],
               'model_loaded':core.snapshot()['running']});return
        if path=='/api/tls':
            self._reply(200,{'enabled':HTTPS_ENABLED,'port_inside':HTTPS_PORT,'remote_port':REMOTE_PORT,
                'certificate':'user-supplied or self-signed; browser trust is not automatic',
                'remote_pin_ready':not STORE.record.get('must_change',True) and STORE.record.get('pin_length',0)>=4});return
        if path=='/api/export':
            self._reply(200,{'format':'bonsai-chat-v1','chats':[STORE.get(c['id']) for c in STORE.list_chats()]});return
        m=re.fullmatch(r'/api/chats/([0-9a-f-]{36})',path)
        if m:
            try:self._reply(200,STORE.get(m.group(1)))
            except (FileNotFoundError,ValueError):self._reply(404,{'error':'Chat not found'})
            return
        return super().do_GET()

    def do_POST(self):
        path=urlsplit(self.path).path
        if not self._allow_action():return
        if path=='/auth/login':
            try:
                data=self._read()
                if (PUBLIC_MODE or isinstance(self.connection,ssl.SSLSocket)) and (
                        STORE.record['must_change'] or STORE.record.get('pin_length',0)<4):
                    self._reply(403,{'error':'Change the initial PIN on your local LAN to a different 4–20 digit PIN before remote login'});return
                ip,remote=self._pin_client()
                token,err,code=STORE.authenticate(data.get('pin',''),ip,remote=remote)
                if err:self._reply(code,{'error':err});return
                self._reply(200,{'ok':True,'must_change':STORE.record['must_change']},(token,43200))
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            return
        if not self.authorized():return
        if path=='/auth/logout':
            STORE.logout(self._session_token())
            self._reply(200,{'ok':True},('',0));return
        if path=='/auth/pin':
            try:
                d=self._read();STORE.change_pin(d.get('current',''),d.get('new',''))
                self._reply(200,{'ok':True,'message':'PIN changed. Sign in again.'},('',0))
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            return
        if STORE.record['must_change'] and path not in ('/npu/test',):
            # Default 1140 grants local access for setup, but a real remote
            # deployment must change it before inference or chat storage.
            self._reply(403,{'error':'Change default PIN first'});return
        if path=='/api/chats/new':
            self._reply(201,STORE.create());return
        if path=='/api/chats/import':
            try:
                d=self._read();obj=STORE.import_chat(d)
                self._reply(201,obj)
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            return
        m=re.fullmatch(r'/api/chats/([0-9a-f-]{36})/(rename|regenerate)',path)
        if m:
            try:
                if m.group(2)=='rename': result=STORE.rename(m.group(1),self._read().get('title',''))
                else: result=STORE.regenerate(m.group(1))
                self._reply(200,result)
            except FileNotFoundError:self._reply(404,{'error':'Chat not found'})
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            return
        m=re.fullmatch(r'/api/chats/([0-9a-f-]{36})/messages/([0-9a-f-]{36})/edit',path)
        if m:
            try:self._reply(200,STORE.edit(m.group(1),m.group(2),self._read().get('content','')))
            except FileNotFoundError:self._reply(404,{'error':'Chat not found'})
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            return
        m=re.fullmatch(r'/api/chats/([0-9a-f-]{36})/messages',path)
        if m:
            try:
                d=self._read()
                obj=STORE.append(m.group(1),d.get('role'),d.get('content'),d.get('reasoning',''),d.get('meta'))
                self._reply(200,{'id':obj['id'],'message_id':obj['messages'][-1]['id'],'count':len(obj['messages']),'title':obj['title']})
            except FileNotFoundError:self._reply(404,{'error':'Chat not found'})
            except (ValueError,TypeError) as e:self._reply(400,{'error':str(e)})
            return
        return super().do_POST()

    def do_DELETE(self):
        if not self._allow_action() or not self.authorized():return
        m=re.fullmatch(r'/api/chats/([0-9a-f-]{36})',urlsplit(self.path).path)
        if not m:self._reply(404,{'error':'Unknown endpoint'});return
        try:STORE.delete(m.group(1));self._reply(200,{'ok':True})
        except ValueError:self._reply(400,{'error':'Invalid chat ID'})

    def do_OPTIONS(self):
        self._reply(405,{'error':'Cross-origin requests not allowed'})


def cert_paths():
    directory=Path(STATE_PATH)/'https'
    directory.mkdir(parents=True,exist_ok=True,mode=0o700)
    cert,key=directory/'cert.pem',directory/'key.pem'
    if cert.is_file() and key.is_file():return cert,key
    # Optional externally trusted certificate may be mounted to these two paths.
    # If absent, generate a unique local self-signed cert ON THIS DEVICE, not in image.
    if not re.fullmatch(r'[a-zA-Z0-9_.:-]{1,120}',TLS_HOST):
        raise ValueError('Invalid BONSAI_TLS_HOST')
    try:
        ipaddress.ip_address(TLS_HOST)
        alt='IP:'+TLS_HOST
    except ValueError:
        alt='DNS:'+TLS_HOST
    cmd=['openssl','req','-x509','-newkey','ec','-pkeyopt','ec_paramgen_curve:P-256',
         '-nodes','-keyout',str(key),'-out',str(cert),'-days','365',
         '-subj','/CN='+TLS_HOST,'-addext','subjectAltName='+alt]
    try:
        subprocess.run(cmd,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,timeout=35)
        os.chmod(key,0o600);os.chmod(cert,0o644)
    except Exception:
        try:key.unlink(missing_ok=True);cert.unlink(missing_ok=True)
        except OSError:pass
        raise
    core.log('Generated unique self-signed HTTPS certificate; browsers will warn unless trusted')
    return cert,key


def main():
    global STORE
    if len(core.API_KEY)<24:
        raise SystemExit('Internal BONSAI_API_KEY must have 24+ characters; browsers use PIN only')
    if core.CONTEXT!=65536:
        raise SystemExit('The preserved Bonsai context target must remain 65536')
    if core.START_MIN<1700 or core.CRITICAL_AVAIL<250 or not 90<=core.CRITICAL_PCT<=99:
        raise SystemExit('Unsafe model memory thresholds')
    if not core.MODEL.is_file() or core.MODEL.stat().st_size!=core.EXPECTED_BYTES:
        raise SystemExit('Verified imported GGUF not found')
    STORE=Store(STATE_PATH)
    core.log('BONSAI V7.1 PIN4 FULL CHAT HTTPS STARTED: '+APP_VERSION+'; browser uses PIN')
    threading.Thread(target=core.watchdog,daemon=True).start()
    servers=[]
    http_server=ThreadingHTTPServer(('0.0.0.0',core.PORT),Gateway)
    http_server.daemon_threads=True
    servers.append(http_server)
    if HTTPS_ENABLED:
        try:
            cert,key=cert_paths()
            tls_server=ThreadingHTTPServer(('0.0.0.0',HTTPS_PORT),Gateway)
            tls_server.daemon_threads=True
            ctx=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version=ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(str(cert),str(key))
            tls_server.socket=ctx.wrap_socket(tls_server.socket,server_side=True)
            servers.append(tls_server)
            threading.Thread(target=tls_server.serve_forever,daemon=True).start()
            core.log('HTTPS listener on internal port '+str(HTTPS_PORT)+'; change default PIN locally before forwarding a high port')
        except Exception as e:
            http_server.server_close()
            raise SystemExit('Could not start secure HTTPS listener: '+str(e))
    try:http_server.serve_forever()
    finally:
        for server in servers:server.shutdown();server.server_close()
        core.stop_model('Supervisor exit')

if __name__=='__main__':main()
