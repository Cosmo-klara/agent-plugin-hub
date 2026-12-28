
"""Private, local, stdio MCP Apps prototype. No model calls; no network listener."""
import base64, json, os, pathlib, queue, re, secrets, subprocess, sys, threading, time, uuid
from contextlib import contextmanager
from codex_location import candidates as registered_codex_candidates
BASE = pathlib.Path(__file__).resolve().parent
URI = 'ui://archive-manager/index.html'
MIME = 'text/html;profile=mcp-app'
class ArchiveError(Exception): pass
def ident(v):
    try:
        if not isinstance(v,str) or len(v)!=36: raise ValueError
        return str(uuid.UUID(v))
    except (TypeError,ValueError): raise ArchiveError('无效的会话 ID')
def text(v, n=1000):
    return str(v or '')[:n]
def executable():
    supplied=os.environ.get('CODEX_ARCHIVE_EXE')
    if supplied:
        p=pathlib.Path(supplied)
        if p.is_absolute() and p.is_file() and p.name.lower()=='codex.exe':return str(p)
        raise ArchiveError('CODEX_ARCHIVE_EXE 不是有效的 Codex 安装程序')
    roots=pathlib.Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'WindowsApps'
    def version(p):
        m=re.search(r'OpenAI\.Codex_([\d.]+)_',str(p),re.I)
        return tuple(map(int,m[1].split('.'))) if m else ()
    choices=registered_codex_candidates()
    if choices:return str(choices[0])
    raise ArchiveError('无法自动识别 Codex，请设置 CODEX_ARCHIVE_EXE 为已安装的 codex.exe 路径')
class Reader:
    READ={'initialize','thread/list','thread/read','thread/items/list'}
    def __init__(self, write=False):
        self.allow=self.READ|({'thread/unarchive'} if write else set())
        self.proc=subprocess.Popen([executable(),'app-server','--stdio'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding='utf-8',bufsize=1,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.q=queue.Queue();self.num=0
        def collect():
            try:
                for line in self.proc.stdout:
                    msg=json.loads(line)
                    if 'id' in msg:self.q.put(msg)
            except (OSError,ValueError):pass
            finally:self.q.put(None)
        threading.Thread(target=collect,daemon=True).start()
        try:
            self.call('initialize',{'clientInfo':{'name':'codex-archive-manager','version':'0.1.2'},'capabilities':{'experimentalApi':True}})
            self.emit({'method':'initialized','params':{}})
        except BaseException:self.close();raise
    def emit(self,obj):
        self.proc.stdin.write(json.dumps(obj,ensure_ascii=False)+'\n');self.proc.stdin.flush()
    def call(self,method,params):
        if method not in self.allow:raise ArchiveError('禁止调用此方法')
        self.num+=1; seq=self.num;self.emit({'id':seq,'method':method,'params':params})
        end=time.monotonic()+25
        while time.monotonic()<end:
            try:msg=self.q.get(timeout=max(.1,end-time.monotonic()))
            except queue.Empty:break
            if msg is None:raise ArchiveError('本机 Codex 连接已断开')
            if 'method' in msg and 'id' in msg:raise ArchiveError('本机 Codex 需要额外交互，已停止')
            if msg.get('id')==seq:
                if 'error' in msg:raise ArchiveError('本机 Codex 拒绝 '+method)
                return msg.get('result',{})
        raise ArchiveError('本机 Codex 响应超时')
    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:self.proc.kill();self.proc.wait()
    def __enter__(self):return self
    def __exit__(self,*_):self.close()
def archived_params(**kw):
    return {'archived':True,'currentAccountOnly':True,'useStateDbOnly':True,'sortKey':'updated_at','sortDirection':'desc',**kw}
def require_archived(reader,tid):
    rows=reader.call('thread/list',archived_params(includedThreadIds=[tid],limit=1)).get('data',[])
    if len(rows)!=1 or rows[0].get('id')!=tid:raise ArchiveError('此会话不再属于当前账户的本机归档')
    return rows[0]
def clean_row(t,label=''):
    tid=ident(t.get('id'))
    return {'id':tid,'title':text(t.get('name') or t.get('title') or '未命名会话',350),'cwd':text(t.get('cwd'),512),'projectId':text(t.get('projectId'),100),'createdAt':t.get('createdAt'),'updatedAt':t.get('updatedAt'),'model':text(t.get('model'),100),'label':text(label,40),'uri':'codex://threads/'+tid}
def safe_messages(page):
    rows=[]
    for e in page.get('data',[]):
        t=e.get('item',e)
        if t.get('type')=='agentMessage':
            txt=text(t.get('text'),4000); role='Codex'
        elif t.get('type')=='userMessage':
            txt='\n'.join(text(i.get('text'),4000) for i in t.get('content',[]) if isinstance(i,dict) and i.get('type')=='text')[:4000];role='你'
        else:continue
        if txt.strip():rows.append({'role':role,'text':txt})
    return rows[:12]
class Service:
    def __init__(self, reader=Reader, tags_path=None):
        self.reader=reader
        self.tags=tags_path or pathlib.Path(os.environ.get('LOCALAPPDATA',str(pathlib.Path.home())))/'CodexArchiveManager'/'labels.json'
        self.confirm={}
        self._read_context=None
        self._read_reader=None
    def close(self):
        ctx=self._read_context
        self._read_context=None;self._read_reader=None
        if ctx is not None:ctx.__exit__(None,None,None)
    @contextmanager
    def read_session(self):
        # One lazy, read-only child per MCP stdio session. No cache of account data.
        if self._read_reader is None:
            ctx=self.reader()
            self._read_reader=ctx.__enter__()
            self._read_context=ctx
        try:
            yield self._read_reader
        except BaseException:
            self.close()
            raise
    def labels(self):
        if not self.tags.exists():return {}
        try:v=json.loads(self.tags.read_text(encoding='utf8'));return v if isinstance(v,dict) else {}
        except (ValueError,OSError):raise ArchiveError('无法读取本地标签文件，未覆盖它')
    def save_label(self,tid,label):
        if not isinstance(label,str) or len(label)>40:raise ArchiveError('标签不得超过 40 个字')
        label=label.strip()
        with self.reader() as r:require_archived(r,tid)
        old=self.labels()
        if label: old[tid]=label
        else:old.pop(tid,None)
        self.tags.parent.mkdir(parents=True,exist_ok=True)
        tmp=self.tags.with_name('.'+self.tags.name+'.'+uuid.uuid4().hex+'.tmp')
        tmp.write_text(json.dumps(old,ensure_ascii=False),encoding='utf8');os.replace(tmp,self.tags)
        return {'label':label,'id':tid}
    def call(self,name,a):
        if not isinstance(a,dict):raise ArchiveError('无效参数')
        if name=='open_archive_manager':return {'ready':True}
        if name=='list_archived':
            if a.get('fresh') is True:self.close()
            title=text(a.get('query'),120);cwd=text(a.get('cwd'),512);sort=a.get('sort','desc')
            if sort not in ('asc','desc'):raise ArchiveError('无效排序')
            args={'limit':100,'sortDirection':sort}
            if title:args['searchTerm']=title
            if cwd:args['cwd']=cwd
            if a.get('cursor'):args['cursor']=text(a['cursor'],2000)
            with self.read_session() as r:page=r.call('thread/list',archived_params(**args))
            labels=self.labels()
            return {'rows':[clean_row(t,labels.get(t.get('id'),'')) for t in page.get('data',[])],'nextCursor':page.get('nextCursor')}
        if name=='preview_archived':
            tid=ident(a.get('id')); cursor=a.get('cursor')
            with self.read_session() as r:
                t=require_archived(r,tid);q={'threadId':tid,'limit':12,'sortDirection':'desc','deferOutput':{}}
                if cursor:q['cursor']=text(cursor,2000)
                page=r.call('thread/items/list',q)
            return {'row':clean_row(t,self.labels().get(tid,'')),'messages':safe_messages(page),'nextCursor':page.get('nextCursor')}
        if name=='set_archive_label':return self.save_label(ident(a.get('id')),a.get('label',''))
        if name=='prepare_restore':
            tid=ident(a.get('id'))
            with self.reader() as r:t=require_archived(r,tid)
            now=time.monotonic();self.confirm={k:v for k,v in self.confirm.items() if v[1]>now}
            token=secrets.token_urlsafe(24);self.confirm[token]=(tid,now+90)
            return {'id':tid,'title':clean_row(t)['title'],'token':token}
        if name=='restore_archive':
            if a.get('confirmed') is not True:raise ArchiveError('必须由用户明确确认恢复')
            tok=a.get('token')
            info=self.confirm.pop(tok,None) if isinstance(tok,str) else None
            if not info or info[1]<time.monotonic():raise ArchiveError('确认已过期或已使用，请重新确认')
            tid=ident(a.get('id'))
            if info[0]!=tid:raise ArchiveError('会话与确认信息不符')
            with self.reader(write=True) as r:
                require_archived(r,tid)
                r.call('thread/unarchive',{'threadId':tid})
                live=r.call('thread/list',archived_params(archived=False,includedThreadIds=[tid],limit=1)).get('data',[])
            self.close()
            if not any(t.get('id')==tid for t in live):raise ArchiveError('已提交恢复请求，尚未验证结果；请在 Codex 查看，不要重复提交')
            return {'restored':True,'id':tid}
        raise ArchiveError('未知工具')
def props(**kwargs):
    return {'type':'object','properties':kwargs,'additionalProperties':False}
S={'type':'string'}
def tool(name,title,desc,params,required=(),write=False,entry=False):
    schema=props(**params);schema['required']=list(required)
    meta={'ui':{'resourceUri':URI,'visibility':['model','app']} if entry else {'visibility':['app']}}
    result={'name':name,'title':title,'description':desc,'inputSchema':schema,'annotations':{'readOnlyHint':not write,'destructiveHint':False,'idempotentHint':not write,'openWorldHint':False},'_meta':meta}
    if entry:
        # Official global navigation entrypoint: opened directly by the host with {}.
        meta['openai/ui']={'entrypoints':[{'type':'global'}]}
        icon=base64.b64encode((BASE/'assets'/'archive-icon.png').read_bytes()).decode('ascii')
        result['icons']=[{'src':'data:image/png;base64,'+icon,'mimeType':'image/png','sizes':['64x64']}]
    return result
TOOLS=[
 tool('open_archive_manager','归档会话管理','打开私密本机归档面板；不会读取对话内容或修改会话。',{},entry=True),
 tool('list_archived','查询归档会话','读取当前账户本机归档的标题和元数据，不读取正文。',{'query':S,'cwd':S,'sort':{'type':'string','enum':['asc','desc']},'cursor':S,'fresh':{'type':'boolean'}}),
 tool('preview_archived','预览所选归档会话','读取已选归档会话的用户与助手消息，忽略推理和工具项。',{'id':S,'cursor':S},['id']),
 tool('set_archive_label','设置本机标签','仅写独立的本机标签文件，不改变 Codex 会话。',{'id':S,'label':S},['id','label'],write=True),
 tool('prepare_restore','准备恢复','为这一条归档会话生成短时确认票据。',{'id':S},['id']),
 tool('restore_archive','恢复所选归档','只有明确确认才恢复同一条会话；不发消息或运行模型。',{'id':S,'token':S,'confirmed':{'type':'boolean'}},['id','token','confirmed'],write=True),
]
SUPPORTED=['2025-03-26','2025-06-18','2025-11-25']
def dispatch(method,params,service):
    if method=='initialize':
        pv=params.get('protocolVersion');return {'protocolVersion':pv if pv in SUPPORTED else SUPPORTED[-1],'capabilities':{'tools':{},'resources':{}},'serverInfo':{'name':'codex-archive-manager','version':'0.1.2'}}
    if method=='ping':return {}
    if method=='tools/list':return {'tools':TOOLS}
    if method=='resources/list':return {'resources':[{'uri':URI,'name':'归档会话管理','mimeType':MIME}]}
    if method=='resources/templates/list':return {'resourceTemplates':[]}
    if method=='resources/read':
        if params.get('uri')!=URI:raise ArchiveError('未知资源')
        return {'contents':[{'uri':URI,'mimeType':MIME,'text':(BASE/'assets'/'index.html').read_text(encoding='utf8'),'_meta':{'openai/ui':{'availableDisplayModes':['inline','fullscreen'],'preferredDisplayMode':'fullscreen'}}}]}
    if method=='tools/call':
        try:
            v=service.call(params.get('name'),params.get('arguments',{}))
            # Private detail goes only to the app; model-visible output never carries archive content.
            return {'content':[{'type':'text','text':'操作完成；归档内容仅显示在本机交互界面。'}],'structuredContent':{'ok':True},'_meta':{'archive':v}}
        except (ArchiveError,OSError,ValueError,TypeError) as e:
            message=text(e,220) if isinstance(e,ArchiveError) else '本机读取或写入失败，请检查权限和 Codex 登录'
            return {'content':[{'type':'text','text':message}],'isError':True}
    raise ArchiveError('未知 RPC 方法')
def main():
    if hasattr(sys.stdout,'reconfigure'):sys.stdout.reconfigure(encoding='utf-8')
    if hasattr(sys.stdin,'reconfigure'):sys.stdin.reconfigure(encoding='utf-8')
    svc=Service()
    try:
        for raw in sys.stdin:
            try:
                obj=json.loads(raw)
                if 'id' not in obj:continue
                try:res={'result':dispatch(obj.get('method'),obj.get('params') or {},svc)}
                except ArchiveError:res={'error':{'code':-32601,'message':'请求不受支持'}}
                print(json.dumps({'jsonrpc':'2.0','id':obj['id'],**res},ensure_ascii=False),flush=True)
            except (ValueError,TypeError,KeyError):continue
    finally:svc.close()
if __name__=='__main__':main()
