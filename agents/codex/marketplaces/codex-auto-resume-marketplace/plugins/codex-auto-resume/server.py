"""Local MCP App adapter. Uses the existing Auto Resume worker unchanged."""
import base64, contextlib, datetime as dt, json, os, pathlib, re, secrets, sys, time, uuid
from codex_location import candidates as registered_codex_candidates
BASE=pathlib.Path(__file__).resolve().parent
sys.path.insert(0,str(BASE/'scripts'))
import desktop_resume as d
URI='ui://auto-resume/v053/index.html'
TUNING_URI='ui://auto-resume/v052/index.html'
LEGACY_URI='ui://auto-resume/index.html'
PREVIOUS_URI='ui://auto-resume/v051/index.html'
MIME='text/html;profile=mcp-app'
VERSION='0.5.4'
class Error(Exception):pass
def exe():
    roots=pathlib.Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'WindowsApps'
    def version(p):
        m=re.search(r'OpenAI\.Codex_([\d.]+)_',str(p),re.I)
        return tuple(map(int,m[1].split('.'))) if m else ()
    paths=registered_codex_candidates()
    if not paths:raise Error('找不到本机 Codex 安装，请先确认桌面版已安装。')
    return d.validate_exe(str(paths[0]))
def tid(value):
    if not isinstance(value,str) or len(value)>500:raise Error('请输入本机 Codex 会话链接或 UUID。')
    try:return d.parse_id(value.strip())
    except (d.Stop,ValueError):
        hits=re.findall(r'codex://threads/[^\s\)\]\>]+',value)
        if len(hits)==1:
            try:return d.parse_id(hits[0])
            except (d.Stop,ValueError):pass
        raise Error('请输入有效的本机 Codex 会话链接或 UUID。')
def project(cwd):return str(cwd or '').replace('\\','/').rstrip('/').split('/')[-1] or '未关联项目'
def label(x,n=250):return str(x or '')[:n]
def quota(base):
    u=base['accountUsage']
    return {'short':{'used':u['short']['usedPercent'],'reset':u['short'].get('resetsAt')},'week':{'used':u['week']['usedPercent'],'reset':u['week'].get('resetsAt')},'ordinary':u['ordinary']}
def summary(b):
    return {'id':b['threadId'],'title':label(b.get('title')),'model':label(b.get('model'),100),'effort':label(b.get('effort'),60),'project':project(b.get('cwd')),'quotaFailure':b['quotaFailure'],'turnStatus':b['turnStatus'],'quota':quota(b)}
def safe_job(path,j):
    b=j.get('baseline',{});state=j.get('state','unknown')
    return {'id':str(uuid.UUID(j['jobId'])),'threadId':tid(b['threadId']),'title':label(b.get('title')),'project':project(b.get('cwd')),'model':label(b.get('model'),100),'effort':label(b.get('effort'),60),'state':label(state,60),'notBefore':j.get('notBefore'),'deadline':j.get('deadline'),'cancelRequested':d.cancel_path(path).exists(),'turnStatus':label(j.get('turnStatus'),40)}
class PickerObserver(d.Observer):
    ALLOWED=d.Observer.ALLOWED|{'thread/list'}
def local_observation(executable,target):
    with PickerObserver(executable) as r:
        rows=r.call('thread/list',{'archived':False,'currentAccountOnly':True,'useStateDbOnly':True,'includedThreadIds':[target],'limit':1}).get('data',[])
        if len(rows)!=1 or rows[0].get('id')!=target:raise Error('该会话不在当前账户的本机未归档列表中。')
        return d.observe(r,target)
def recent():
    with PickerObserver(exe()) as r:
        data=r.call('thread/list',{'archived':False,'currentAccountOnly':True,'useStateDbOnly':True,'sortKey':'updated_at','sortDirection':'desc','limit':40}).get('data',[])
    return [{'id':tid(x['id']),'title':label(x.get('name') or x.get('title') or '未命名会话'),'project':project(x.get('cwd')),'updatedAt':x.get('updatedAt')} for x in data if x.get('id')]
class Service:
    def __init__(self,root=d.ROOT,observe=local_observation,arm=d.arm,find_exe=exe,pick=recent,clock=time.time):
        self.root=pathlib.Path(root);self.observe=observe;self.arm=arm;self.find_exe=find_exe;self.pick=pick;self.clock=clock;self.checked={};self.plans={};self.cancels={};self._job_cache={}
    def prune(self):
        now=self.clock()
        for table in (self.checked,self.plans,self.cancels):
            for k in list(table):
                if table[k][0]<=now:del table[k]
            while len(table)>=20:table.pop(next(iter(table)))
    def token(self,table,value,ttl):
        self.prune();t=secrets.token_urlsafe(24);table[t]=(self.clock()+ttl,value);return t
    def get(self,table,token,pop=False):
        if not isinstance(token,str):raise Error('确认信息无效，请重新检查。')
        x=table.pop(token,None) if pop else table.get(token)
        if not x or self.clock()>=x[0]:raise Error('确认信息已过期，请重新检查。')
        return x[1]
    def jobs(self,fresh=False):
        rows=[];seen=set()
        if not self.root.exists():self._job_cache.clear();return rows
        for p in self.root.glob('*.json'):
            try:
                st=p.stat();key=str(p);sig=(st.st_mtime_ns,st.st_size,st.st_ctime_ns,st.st_ino)
                seen.add(key);cached=self._job_cache.get(key)
                if fresh or cached is None or cached[0]!=sig:
                    job=safe_job(p,d.read(p));self._job_cache[key]=(sig,job)
                else:job=dict(cached[1])
                job['cancelRequested']=d.cancel_path(p).exists()
                rows.append((st.st_mtime,p,job))
            except (OSError,ValueError,TypeError,KeyError,d.Stop):
                self._job_cache.pop(str(p),None)
        for key in list(self._job_cache):
            if key not in seen:self._job_cache.pop(key,None)
        return sorted(rows,key=lambda x:x[0],reverse=True)
    def find_job(self,job_id):
        # Mutation paths always read current receipt, never a cached phase.
        matches=[(p,j) for _,p,j in self.jobs(fresh=True) if j['id']==job_id]
        if len(matches)!=1:raise Error('任务不存在或无法唯一确认。')
        return matches[0]
    def call(self,name,a):
        if not isinstance(a,dict):raise Error('无效参数。')
        if name=='open_auto_resume':return {'ready':True}
        if name=='recent_sessions':return {'rows':self.pick()}
        if name=='probe_session':
            target=tid(a.get('thread')); executable=self.find_exe();b=self.observe(executable,target)
            if b['threadId']!=target:raise Error('返回会话不匹配。')
            token=self.token(self.checked,(executable,b),300)
            return {'check':token,'session':summary(b)}
        if name=='prepare_schedule':
            executable,b=self.get(self.checked,a.get('check'))
            if not b['quotaFailure']:raise Error('只有最新一轮因额度中断的会话才能安排续跑。')
            hours=a.get('hours',12)
            if type(hours) is not int or hours not in (6,12,24):raise Error('最长等待请选择 6、12 或 24 小时。')
            now=self.clock();end=now+hours*3600-2
            earliest=a.get('earliest')
            if earliest is not None:
                if not isinstance(earliest,str):raise Error('最早时间无效。')
                try:earliest=d.timestamp(earliest)
                except (ValueError,d.Stop):raise Error('最早时间无效，请选择本地时间。')
                if not now-60<=earliest<=end:raise Error('最早时间必须在等待期限内。')
            prompt=a.get('prompt',d.DEFAULT_PROMPT)
            if not isinstance(prompt,str) or not prompt.strip() or len(prompt)>4000:raise Error('续跑指令须为 1 至 4000 个字符。')
            start=d.initial_delay(b,now,earliest)
            if start>end:raise Error('预计额度恢复晚于截止时间，请延长等待。')
            plan={'exe':executable,'b':b,'end':end,'earliest':earliest,'prompt':prompt.strip()}
            token=self.token(self.plans,plan,90)
            return {'token':token,'session':summary(b),'notBefore':start,'deadline':end,'prompt':plan['prompt']}
        if name=='confirm_schedule':
            if a.get('confirmed') is not True:raise Error('必须明确确认安排。')
            plan=self.get(self.plans,a.get('token'),pop=True);b=plan['b']
            if a.get('threadId')!=b['threadId']:raise Error('确认的会话不一致。')
            # Keep stdio protocol clean even if the original worker logs a launch failure.
            with contextlib.redirect_stdout(sys.stderr):
                p,j=self.arm(plan['exe'],b['threadId'],plan['end'],plan['earliest'],plan['prompt'],True,root=self.root,expected_identity=d.identity(b))
            return {'job':safe_job(p,j)}
        if name=='list_jobs':return {'jobs':[j for _,_,j in self.jobs()]}
        if name=='prepare_cancel':
            p,j=self.find_job(a.get('id'))
            if j['state'] not in ('armed','waiting') or j['cancelRequested']:raise Error('任务已经提交、结束或正在取消，不能撤回。')
            token=self.token(self.cancels,j['id'],60)
            return {'token':token,'id':j['id'],'title':j['title']}
        if name=='confirm_cancel':
            if a.get('confirmed') is not True:raise Error('必须明确确认取消。')
            jid=self.get(self.cancels,a.get('token'),pop=True)
            if jid!=a.get('id'):raise Error('确认任务不一致。')
            p,j=self.find_job(jid)
            if j['state'] not in ('armed','waiting'):raise Error('任务已经提交或结束，无法撤回。')
            d.cancel_path(p).touch()
            return {'requested':True,'id':jid}
        raise Error('未知工具。')
S={'type':'string'};B={'type':'boolean'};I={'type':'integer','enum':[6,12,24]}
def tool(name,title,description,params,req=(),entry=False,write=False):
    meta={'ui':{'resourceUri':URI,'visibility':['model','app']} if entry else {'visibility':['app']}}
    out={'name':name,'title':title,'description':description,'inputSchema':{'type':'object','properties':params,'required':list(req),'additionalProperties':False},'annotations':{'readOnlyHint':not write,'destructiveHint':False,'idempotentHint':not write,'openWorldHint':False},'_meta':meta}
    if entry:
        meta['openai/ui']={'entrypoints':[{'type':'global'}]}
        out['icons']=[{'src':'data:image/png;base64,'+base64.b64encode((BASE/'assets/app-icon-64.png').read_bytes()).decode('ascii'),'mimeType':'image/png','sizes':['64x64']}]
    return out
TOOLS=[
tool('open_auto_resume','自动续跑','打开本机自动续跑管理，不读取会话，不创建任务。',{},entry=True),
tool('recent_sessions','最近会话','仅列出当前账户本机未归档会话元数据。',{}),
tool('probe_session','检查会话','检查指定会话最近一轮及真实普通额度。',{'thread':S},['thread']),
tool('prepare_schedule','准备续跑','生成精确会话的一次性续跑确认。',{'check':S,'hours':I,'earliest':S,'prompt':S},['check']),
tool('confirm_schedule','确认安排续跑','经明确确认，为已核实的原会话安排一次续跑。',{'token':S,'threadId':S,'confirmed':B},['token','threadId','confirmed'],write=True),
tool('list_jobs','我的任务','读取共享的本机续跑任务状态，不显示私密账户指纹。',{}),
tool('prepare_cancel','准备取消','生成尚未提交任务的取消确认。',{'id':S},['id']),
tool('confirm_cancel','确认取消','经明确确认，对尚未提交的选中任务请求取消。',{'token':S,'id':S,'confirmed':B},['token','id','confirmed'],write=True)]
def friendly(e):
    if isinstance(e,Error):return str(e)
    if isinstance(e,d.Unknown):return '本机 Codex 查询暂时不可用，请重新检查。没有发送消息。'
    if isinstance(e,d.Stop):
        msg=str(e)
        for a,b in [('This failed turn already has a job','这次额度中断已经安排过，请在我的任务查看。'),('No eligible time','预计额度恢复超过截止时间。'),('original chat','原会话或设置已变化，请重新检查。'),('quota failure','最新一轮不是已核实的额度中断。'),('Both Codex quota','无法验证五小时和周额度。'),('Ordinary usage','无法验证正常额度，请重新检查。'),('Account ID','无法确认账户，请检查桌面端登录状态。')]:
            if a.lower() in msg.lower():return b
        return '操作已安全停止：'+label(msg,150)
    return '本机读取或写入失败；请检查 Codex 登录与权限。'
def dispatch(method,params,svc):
    if method=='initialize':
        supported=['2025-03-26','2025-06-18','2025-11-25']
        p=params.get('protocolVersion')
        return {'protocolVersion':p if p in supported else supported[-1],'capabilities':{'tools':{},'resources':{}},'serverInfo':{'name':'codex-auto-resume','version':VERSION}}
    if method=='ping':return {}
    if method=='tools/list':return {'tools':TOOLS}
    if method=='resources/list':return {'resources':[{'uri':URI,'name':'自动续跑','mimeType':MIME}]}
    if method=='resources/templates/list':return {'resourceTemplates':[]}
    if method=='resources/read' and params.get('uri') in (URI,LEGACY_URI,PREVIOUS_URI,TUNING_URI):return {'contents':[{'uri':params['uri'],'mimeType':MIME,'text':(BASE/'assets/index.html').read_text(encoding='utf8'),'_meta':{'ui':{'csp':{'resourceDomains':[],'connectDomains':[],'frameDomains':[],'baseUriDomains':[]}},'openai/ui':{'availableDisplayModes':['inline','fullscreen'],'preferredDisplayMode':'fullscreen'}}}]}
    if method=='tools/call':
        try:
            data=svc.call(params.get('name'),params.get('arguments',{}))
            return {'content':[{'type':'text','text':'操作完成，详细结果仅显示在本机自动续跑界面。'}],'structuredContent':{'ok':True},'_meta':{'autoResume':data}}
        except (Error,d.Stop,d.Unknown,OSError,ValueError,TypeError,KeyError) as e:
            return {'content':[{'type':'text','text':friendly(e)}],'isError':True}
    raise Error('不支持的 RPC。')
def diagnostic(event):
    # No user data, tool arguments, titles, quotas, UUIDs or messages are logged.
    try:
        log=d.ROOT.parent/'mcp-ui-diagnostic.log'
        if not (d.ROOT.parent/'enable-mcp-diagnostics').exists():return
        log.parent.mkdir(parents=True,exist_ok=True)
        if log.exists() and log.stat().st_size>32768:log.write_text('',encoding='utf8')
        with log.open('a',encoding='utf8') as f:f.write(dt.datetime.now().astimezone().isoformat()+' '+VERSION+' '+event+chr(10))
    except OSError:pass
def main():
    sys.stdin.reconfigure(encoding='utf8');sys.stdout.reconfigure(encoding='utf8')
    svc=Service()
    for raw in sys.stdin:
        try:
            obj=json.loads(raw)
            if 'id' not in obj:continue
            method=obj.get('method');params=obj.get('params') or {}
            if method in ('initialize','tools/list','resources/list','resources/read'):diagnostic(method)
            elif method=='tools/call':
                name=params.get('name')
                if name in {t['name'] for t in TOOLS}:diagnostic('tools/call '+name)
            try:r={'result':dispatch(method,params,svc)}
            except Error:r={'error':{'code':-32601,'message':'不支持的 RPC'}}
            if method=='tools/call' and r.get('result',{}).get('isError'):diagnostic('tools/call error')
            print(json.dumps({'jsonrpc':'2.0','id':obj['id'],**r},ensure_ascii=False),flush=True)
        except (ValueError,TypeError,KeyError):continue
if __name__=='__main__':main()
