"""Single-user PIN authentication and persistent chat state. Standard library only."""
from __future__ import annotations
import hashlib, hmac, json, os, secrets, threading, time, uuid
from pathlib import Path

ITERATIONS = 260_000
SESSION_LIFE = 12 * 3600
MAX_REMOTE_FAILURE_IPS = 4096

class Store:
    def __init__(self, folder):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.chatdir = self.folder / 'chats'
        self.chatdir.mkdir(exist_ok=True, mode=0o700)
        self.config = self.folder / 'auth.json'
        self.lock = threading.RLock()
        self.sessions = {}
        self.failures = {}  # LAN IPs and a LAN-only global bucket
        self.remote_failures = {}  # public IPs, never shared with LAN
        if not self.config.exists():
            salt = secrets.token_bytes(24)
            self._atomic(self.config, {'salt':salt.hex(), 'digest':self._derive('1140', salt),
                                       'revision':1,'must_change':True,'pin_length':4})
        self.record = json.loads(self.config.read_text())

    def _atomic(self, path, obj):
        tmp = path.with_suffix('.tmp.'+secrets.token_hex(4))
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd,'w',encoding='utf-8') as f:
                json.dump(obj, f, ensure_ascii=False, separators=(',',':'))
                f.flush(); os.fsync(f.fileno())
            os.replace(tmp,path)
            os.chmod(path,0o600)
        finally:
            try: tmp.unlink(missing_ok=True)
            except OSError:pass

    @staticmethod
    def _derive(pin,salt):
        return hashlib.pbkdf2_hmac('sha256',pin.encode(),salt,ITERATIONS).hex()

    def _check(self,pin):
        return hmac.compare_digest(self._derive(pin,bytes.fromhex(self.record['salt'])),self.record['digest'])

    def _trim(self,now):
        self.sessions = {k:v for k,v in self.sessions.items() if v[0] > now}
        for bucket in (self.failures, self.remote_failures):
            for key, attempts in list(bucket.items()):
                kept = [x for x in attempts if x >= now-900]
                if kept: bucket[key] = kept
                else: del bucket[key]

    def authenticate(self,pin,ip,*,remote=False):
        with self.lock:
            now=time.time(); self._trim(now)
            key = 'ip:'+ip
            bucket = self.remote_failures if remote else self.failures
            if (len(bucket.get(key,[])) >= 5 or
                    (not remote and len(bucket.get('global',[])) >= 30) or
                    (remote and key not in bucket and len(bucket) >= MAX_REMOTE_FAILURE_IPS)):
                return None,'Too many attempts. Try again in 15 minutes.',429
            if not isinstance(pin,str) or not (4 <= len(pin) <= 32) or not self._check(pin):
                bucket.setdefault(key,[]).append(now)
                if not remote: bucket.setdefault('global',[]).append(now)
                return None,'Incorrect PIN',401
            bucket.pop(key,None)
            # session IDs are random opaque tokens, never stored on disk.
            token=secrets.token_urlsafe(32)
            self.sessions[token]=(now+SESSION_LIFE,self.record['revision'])
            return token,None,200

    def session(self,token):
        if not token:return False
        with self.lock:
            entry=self.sessions.get(token)
            if not entry or entry[0]<time.time() or entry[1]!=self.record['revision']:
                self.sessions.pop(token,None)
                return False
            return True

    def logout(self,token):
        with self.lock:self.sessions.pop(token,None)

    def change_pin(self,old,new):
        with self.lock:
            if not isinstance(old,str) or not self._check(old):
                raise ValueError('Current PIN is incorrect')
            if not isinstance(new,str) or not new.isascii() or not new.isdecimal() or not (4<=len(new)<=20):
                raise ValueError('New PIN must contain 4–20 digits')
            if hmac.compare_digest(old,new):
                raise ValueError('Choose a different PIN')
            salt=secrets.token_bytes(24)
            rec={'salt':salt.hex(),'digest':self._derive(new,salt),
                 'revision':int(self.record['revision'])+1,'must_change':False,'pin_length':len(new)}
            self._atomic(self.config,rec)
            self.record=rec
            self.sessions.clear();self.failures.clear();self.remote_failures.clear()

    def _filename(self,chatid):
        try: return self.chatdir / (str(uuid.UUID(chatid))+'.json')
        except (ValueError,AttributeError,TypeError):raise ValueError('Invalid chat ID')

    def list_chats(self):
        items=[]
        with self.lock:
            for path in self.chatdir.glob('*.json'):
                try:
                    obj=json.loads(path.read_text(encoding='utf-8'))
                    items.append({k:obj[k] for k in ('id','title','created','updated')})
                except (OSError,ValueError,KeyError,TypeError):continue
        return sorted(items,key=lambda r:r['updated'],reverse=True)[:250]

    def create(self):
        now=time.time();chatid=str(uuid.uuid4())
        obj={'id':chatid,'title':'New chat','created':now,'updated':now,'messages':[]}
        with self.lock:self._atomic(self._filename(chatid),obj)
        return obj

    def get(self,chatid):
        path=self._filename(chatid)
        with self.lock:
            if not path.is_file():raise FileNotFoundError('Chat not found')
            return json.loads(path.read_text(encoding='utf-8'))

    def append(self,chatid,role,content,reasoning='',meta=None):
        if role not in ('user','assistant') or not isinstance(content,str) or len(content)>100000 or not isinstance(reasoning,str) or len(reasoning)>100000:
            raise ValueError('Invalid message')
        if not content.strip() and not reasoning.strip():raise ValueError('Empty message')
        metadata=self._sanitize_meta(meta)
        with self.lock:
            obj=self.get(chatid)
            obj['messages'].append({'id':str(uuid.uuid4()),'role':role,
                                    'content':content,'reasoning':reasoning,'at':time.time(),'meta':metadata})
            obj['messages']=obj['messages'][-150:]
            if obj['title']=='New chat' and role=='user':
                obj['title']=content.strip()[:65] or 'Chat'
            obj['updated']=time.time()
            self._atomic(self._filename(chatid),obj)
            return obj

    def delete(self,chatid):
        with self.lock:self._filename(chatid).unlink(missing_ok=True)

    @staticmethod
    def _sanitize_meta(meta):
        if meta is None:return {}
        if not isinstance(meta,dict):raise ValueError('Invalid message metrics')
        cleaned={}
        for key in ('prompt_tokens','completion_tokens','total_tokens','duration_s','tps','time_to_first_s'):
            val=meta.get(key)
            if val is not None:
                if isinstance(val,bool) or not isinstance(val,(int,float)) or not 0<=val<=1e9:
                    raise ValueError('Invalid metric: '+key)
                cleaned[key]=round(float(val),2) if key in ('tps','duration_s','time_to_first_s') else int(val)
        for key in ('estimated','tokens_estimated','tps_estimated','stopped','thinking_enabled'):
            if key in meta:cleaned[key]=bool(meta[key])
        return cleaned

    def rename(self,chatid,title):
        if not isinstance(title,str) or not 1<=len(title.strip())<=100:raise ValueError('Chat title must be 1–100 characters')
        with self.lock:
            obj=self.get(chatid);obj['title']=title.strip();obj['updated']=time.time()
            self._atomic(self._filename(chatid),obj)
            return {'id':obj['id'],'title':obj['title']}

    def edit(self,chatid,messageid,content):
        if not isinstance(content,str) or not content.strip() or len(content)>100000:
            raise ValueError('Message must contain 1–100000 characters')
        with self.lock:
            obj=self.get(chatid)
            ix=next((i for i,m in enumerate(obj['messages']) if m['id']==messageid),None)
            if ix is None:raise ValueError('Message not found')
            if obj['messages'][ix]['role']!='user':raise ValueError('Only user messages can be edited')
            obj['messages'][ix]['content']=content.strip()
            # Editing changes history: remove all later replies/turns, then regenerate.
            obj['messages']=obj['messages'][:ix+1]
            obj['updated']=time.time();self._atomic(self._filename(chatid),obj)
            return obj

    def regenerate(self,chatid):
        with self.lock:
            obj=self.get(chatid)
            if not obj['messages']:raise ValueError('No messages to regenerate')
            if obj['messages'][-1]['role']=='assistant':obj['messages'].pop()
            if not obj['messages'] or obj['messages'][-1]['role']!='user':
                raise ValueError('The last turn must be a user message')
            obj['updated']=time.time();self._atomic(self._filename(chatid),obj)
            return obj

    def import_chat(self,source):
        if not isinstance(source,dict):raise ValueError('Invalid chat import')
        raw=source.get('messages',[])
        if not isinstance(raw,list) or len(raw)>150:raise ValueError('Too many imported messages')
        validated=[]
        for m in raw:
            if not isinstance(m,dict) or m.get('role') not in ('user','assistant'):
                raise ValueError('Unsupported imported message role')
            content=m.get('content','');reasoning=m.get('reasoning','')
            if not isinstance(content,str) or not isinstance(reasoning,str) or len(content)>100000 or len(reasoning)>100000:
                raise ValueError('Invalid imported content')
            validated.append({'id':str(uuid.uuid4()),'role':m['role'],'content':content,'reasoning':reasoning,
                              'at':time.time(),'meta':self._sanitize_meta(m.get('meta'))})
        now=time.time(); chatid=str(uuid.uuid4())
        title=source.get('title','Imported chat')
        if not isinstance(title,str):title='Imported chat'
        title=title.strip()[:100] or 'Imported chat'
        obj={'id':chatid,'title':title,'created':now,'updated':now,'messages':validated}
        with self.lock:self._atomic(self._filename(chatid),obj)
        return obj
