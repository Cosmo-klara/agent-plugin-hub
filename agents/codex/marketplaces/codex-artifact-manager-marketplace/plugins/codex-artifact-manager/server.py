"""Local artifact manager MCP App. All inspection and mutation tools are app-only."""
import base64,collections,io,json,os,pathlib,queue,re,secrets,subprocess,sys,threading,time
from core import *
from codex_location import candidates as registered_codex_candidates
BASE=pathlib.Path(__file__).resolve().parent
VERSION='0.2.1'
URI='ui://artifact-manager/v020/index.html'
LEGACY_URI='ui://artifact-manager/v010/index.html'
MIME='text/html;profile=mcp-app'
class NativeReader:
    def __init__(self):
        root=pathlib.Path(os.environ.get('ProgramFiles',r'C:\Program Files'))/'WindowsApps'
        def ver(p):
            m=re.search(r'OpenAI\.Codex_([\d.]+)_',str(p),re.I);return tuple(map(int,m[1].split('.'))) if m else ()
        choices=registered_codex_candidates()
        if not choices:raise Error('无法识别本机 Codex；也可手动选择项目路径。')
        self.proc=subprocess.Popen([str(choices[0]),'app-server','--stdio'],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding='utf8',bufsize=1,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.q=queue.Queue();self.n=0
        def pump():
            try:
                for line in self.proc.stdout:
                    v=json.loads(line)
                    if 'id'in v:self.q.put(v)
            except (OSError,ValueError):pass
            finally:self.q.put(None)
        threading.Thread(target=pump,daemon=True).start()
        try:self.call('initialize',{'clientInfo':{'name':'codex-artifact-manager','version':VERSION},'capabilities':{'experimentalApi':True}});self.emit({'method':'initialized','params':{}})
        except BaseException:self.close();raise
    def emit(self,v):self.proc.stdin.write(json.dumps(v,ensure_ascii=False)+'\n');self.proc.stdin.flush()
    def call(self,m,p):
        if m not in ('initialize','thread/list'):raise Error('禁止非只读接口。')
        self.n+=1;n=self.n;self.emit({'id':n,'method':m,'params':p});end=time.monotonic()+20
        while time.monotonic()<end:
            try:v=self.q.get(timeout=max(.01,end-time.monotonic()))
            except queue.Empty:break
            if v is None:raise Error('本机 Codex 查询连接已断开。')
            if 'method'in v and 'id'in v:raise Error('本机服务要求额外交互，已停止。')
            if v.get('id')==n:
                if 'error'in v:raise Error('本机 Codex 列表查询失败。')
                return v.get('result',{})
        raise Error('本机 Codex 查询超时。')
    def close(self):
        if self.proc.poll() is None:
            try:self.proc.stdin.close();self.proc.wait(1)
            except (OSError,subprocess.TimeoutExpired):self.proc.terminate();self.proc.wait(5)
    def __enter__(self):return self
    def __exit__(self,*_):self.close()
def native_projects():
    groups={}
    with NativeReader() as r:
        for archived in (False,True):
            page=r.call('thread/list',{'archived':archived,'currentAccountOnly':True,'useStateDbOnly':True,'sortKey':'updated_at','sortDirection':'desc','limit':100})
            for t in page.get('data',[]):
                raw=t.get('cwd')
                if not raw:continue
                try:root=root_path(raw)
                except (OSError,Error,ValueError):continue
                key=os.path.normcase(str(root));g=groups.setdefault(key,{'root':str(root),'name':root.name,'sessions':[]})
                g['sessions'].append({'id':clip(t.get('id'),50),'title':clip(t.get('name') or t.get('title') or '未命名会话',180),'created':epoch(t.get('createdAt')),'updated':epoch(t.get('updatedAt'))})
    for g in groups.values():g['sessions'].sort(key=lambda x:x['updated'],reverse=True)
    return sorted(groups.values(),key=lambda g:max((s['updated']for s in g['sessions']),default=0),reverse=True)
class Service:
    def __init__(self,project_fn=native_projects,git_fn=git_state,scan_limit=MAX_SCAN,keep_store=None):
        self.project_fn=project_fn;self.git_fn=git_fn;self.scan_limit=scan_limit;self.keep=keep_store or KeepStore();self.scans={};self.plans={};self.project_cache=None;self.project_time=0
    def get_scan(self,k):
        if not isinstance(k,str) or k not in self.scans:raise Error('扫描记录已过期，请重新扫描。')
        s=self.scans[k]
        if time.monotonic()-s['time']>3600:del self.scans[k];raise Error('扫描记录已过期，请重新扫描。')
        return s
    def invalidate(self,s):
        s['ordered']={};s['by_id']={r['id']:r for r in s['rows']}
    def page(self,s,a):
        cat=a.get('category','candidates');query=clip(a.get('query'),150).casefold();sort=a.get('sort','new')
        if cat not in ('candidates','review','cache','protected','kept','duplicates','all') or sort not in ('new','old','size','name'):raise Error('无效筛选。')
        offset=a.get('offset',0)
        if type(offset)is not int or offset<0:raise Error('无效分页。')
        folder=a.get('folder','')
        if not isinstance(folder,str) or len(folder)>1500:raise Error('无效目录筛选。')
        since=a.get('since');until=a.get('until')
        if since is not None or until is not None:
            if type(since) not in (int,float) or type(until) not in (int,float) or not 0<=since<=until:raise Error('无效时间筛选。')
        key='duplicates' if cat=='duplicates' else sort
        ordered=s.setdefault('ordered',{})
        if key not in ordered:
            funcs={'duplicates':lambda x:(x['duplicate'] or '',-x['modified'],x['rel']),'size':lambda x:(-x['size'],x['rel']),'old':lambda x:(x['modified'],x['rel']),'name':lambda x:x['_search'],'new':lambda x:(-x['modified'],x['rel'])}
            ordered[key]=sorted(s['rows'],key=funcs[key])
        rows=[x for x in ordered[key] if (cat=='all' or cat=='candidates' and x['category']!='protected' or cat=='duplicates' and x['duplicate'] or cat=='kept' and x.get('kept') or x['category']==cat) and (not query or query in x['_search']) and (not folder or x['_dir']==folder) and (since is None or since<=x['modified']<=until)]
        return {'rows':[public_row(x) for x in rows[offset:offset+PAGE]],'total':len(rows),'next':offset+PAGE if offset+PAGE<len(rows) else None}
    def ids(self,ids):
        if not isinstance(ids,list) or not 1<=len(ids)<=MAX_BATCH or any(not isinstance(x,str) for x in ids) or len(set(ids))!=len(ids):raise Error('请选择 1 至 100 个不同的文件。')
        return ids
    def choose(self,s,ids):
        out=[]
        for i in self.ids(ids):
            row=s['by_id'].get(i)
            if not row or row['category']=='protected':raise Error('包含未知或受保护文件，已拒绝。')
            out.append(row)
        return out
    def apply_protections(self,s):
        apply_kept(s['rows'],self.keep.read(s['root']));self.invalidate(s)
    def guard_kept(self,root,row):
        if KeepStore.key(row['rel']) in self.keep.read(root):raise Error('文件已被标记保留，拒绝移动。')
    def issue(self,value):
        now=time.monotonic();self.plans={k:v for k,v in self.plans.items() if v[0]>now}
        while len(self.plans)>=20:self.plans.pop(next(iter(self.plans)))
        token=secrets.token_urlsafe(24);self.plans[token]=(now+90,value);return token
    def consume(self,a,operation):
        if a.get('confirmed')is not True:raise Error('必须明确确认。')
        t=a.get('token');plan=self.plans.pop(t,None) if isinstance(t,str) else None
        if not plan or plan[0]<time.monotonic() or plan[1]['operation']!=operation:raise Error('确认信息已失效，请重新核对。')
        return plan[1]
    def summary(self,s):
        cat=collections.Counter(x['category'] for x in s['rows'])
        folders=collections.Counter(x['_dir'] for x in s['rows'] if x['category']!='protected')
        return {'total':len(s['rows']),'review':cat['review'],'cache':cat['cache'],'protected':cat['protected'],'kept':sum(bool(x.get('kept')) for x in s['rows']),'candidateBytes':sum(x['size'] for x in s['rows'] if x['category']!='protected'),'git':s['mode'],'folders':[{'name':k,'count':v} for k,v in sorted(folders.items(),key=lambda t:(-t[1],t[0].casefold()))[:100]],**s['report']}
    def call(self,name,a):
        if not isinstance(a,dict):raise Error('无效参数。')
        if name=='open_artifact_manager':return {'ready':True}
        if name=='list_projects':
            if a.get('fresh')is True or self.project_cache is None or time.monotonic()-self.project_time>20:self.project_cache=self.project_fn();self.project_time=time.monotonic()
            return {'projects':self.project_cache}
        if name=='scan_project':
            root=root_path(a.get('root'));mode,rows,report=scan(root,self.git_fn,self.scan_limit)
            key=secrets.token_hex(18)
            while len(self.scans)>=3:self.scans.pop(next(iter(self.scans)))
            s={'root':root,'rows':rows,'time':time.monotonic(),'mode':mode,'report':report,'hashes':{},'hash_failed':set(),'previews':collections.OrderedDict()};self.apply_protections(s);self.scans[key]=s
            return {'scan':key,'root':str(root),'name':root.name,'summary':self.summary(s),'page':self.page(s,{}),'isolated':journal_records(root)}
        if name=='list_rows':return self.page(self.get_scan(a.get('scan')),a)
        if name=='find_duplicates':
            s=self.get_scan(a.get('scan'));self.apply_protections(s);d=duplicate_groups(s['root'],s['rows'],s['hashes'],s['hash_failed']);self.invalidate(s);return {**d,'page':self.page(s,{'category':'duplicates'}),'summary':self.summary(s)}
        if name=='set_keep':
            s=self.get_scan(a.get('scan'));keep=a.get('keep')
            if type(keep)is not bool:raise Error('无效保护状态。')
            self.apply_protections(s);ids=self.ids(a.get('ids'));rows=[]
            for i in ids:
                row=s['by_id'].get(i)
                if not row or (keep and row['category']=='protected') or (not keep and not row.get('kept')):raise Error('选择不符合保留规则的文件。')
                p=resolve_rel(s['root'],row['rel'])
                if file_fp(p)!=tuple(row['fp']):raise Error('文件变化，请重新扫描。')
                rows.append(row)
            # Re-evaluate the underlying classification for an unkeep action.
            if not keep:
                mode,tracked=self.git_fn(s['root']);s['mode']=mode
                for row in rows:
                    cat,why=classify(row['rel'],resolve_rel(s['root'],row['rel']).lstat(),mode,tracked);row['_base_category']=cat;row['_base_reason']=why
            self.keep.change(s['root'],[r['rel'] for r in rows],keep);self.apply_protections(s)
            return {'changed':len(rows),'summary':self.summary(s),'kept':keep}

        if name in ('preview','reveal'):
            s=self.get_scan(a.get('scan'));row=s['by_id'].get(a.get('id'))
            if not row:raise Error('文件不在扫描中。')
            path=resolve_rel(s['root'],row['rel'])
            if file_fp(path)!=tuple(row['fp']):raise Error('文件已变化，请刷新。')
            if name=='reveal':
                if os.name!='nt':raise Error('仅支持 Windows 文件管理器。')
                subprocess.Popen(['explorer.exe','/select,'+str(path)]);return {'opened':True}
            v={'row':public_row(row),'kind':'metadata'}
            if row['category']=='protected' or KeepStore.key(row['rel']) in self.keep.read(s['root']):return v
            previews=s['previews'];cached=previews.pop(row['id'],None)
            if cached and cached[0]==tuple(row['fp']):
                previews[row['id']]=cached;return {**cached[1],'row':public_row(row)}
            ext=path.suffix.lower()
            if ext in ('.png','.jpg','.jpeg','.webp','.bmp','.gif','.tif','.tiff') and row['size']<=30*1024*1024:
                try:
                    from PIL import Image
                    with Image.open(path) as im:
                        if im.width*im.height>40_000_000:raise ValueError()
                        im.thumbnail((720,520));im=im.convert('RGB');out=io.BytesIO();im.save(out,'JPEG',quality=78,optimize=True)
                    if out.tell()<=300000:v.update(kind='image',data='data:image/jpeg;base64,'+base64.b64encode(out.getvalue()).decode())
                except Exception:pass  # Corrupt or oversized local images fall back to metadata.
            elif ext in ('.txt','.log','.md','.json','.jsonl','.csv','.tsv') and row['size']<=32*1024*1024:
                with path.open('rb') as f:b=f.read(16000)
                v.update(kind='text',text=b.decode('utf8','replace'),truncated=row['size']>len(b))
            if file_fp(path)!=tuple(row['fp']):raise Error('文件在预览时修改，请刷新。')
            if v['kind'] in ('image','text'):
                previews[row['id']]=(tuple(row['fp']),v)
                while len(previews)>8:previews.popitem(last=False)
            return v
        if name=='prepare_isolate':
            s=self.get_scan(a.get('scan'));rows=self.choose(s,a.get('ids'));mode,tracked=self.git_fn(s['root'])
            for row in rows:self.guard_kept(s['root'],row);fresh_candidate(s['root'],row,mode,tracked)
            token=self.issue({'operation':'isolate','root':s['root'],'scan':a['scan'],'rows':rows})
            return {'token':token,'files':[public_row(x) for x in rows],'bytes':sum(x['size'] for x in rows)}
        if name=='confirm_isolate':
            plan=self.consume(a,'isolate');root=root_path(str(plan['root']));mode,tracked=self.git_fn(root);done=[];failed=[]
            for row in plan['rows']:
                try:self.guard_kept(root,row);done.append({'id':row['id'],'record':isolate_one(root,row,mode,tracked)})
                except (Error,OSError,ValueError) as e:failed.append({'id':row['id'],'name':row['name'],'reason':str(e) if isinstance(e,Error) else '文件被占用或路径变化，未确认完成'})
            s=self.scans.get(plan['scan'])
            if s:
                removed={x['id'] for x in done};s['rows']=[r for r in s['rows'] if r['id'] not in removed];self.apply_protections(s)
            return {'done':done,'failed':failed,'isolated':journal_records(root),'summary':self.summary(s) if s else None}
        if name=='list_isolated':return {'rows':journal_records(self.get_scan(a.get('scan'))['root'])}
        if name in ('prepare_restore','prepare_purge'):
            s=self.get_scan(a.get('scan'));ids=a.get('ids')
            if not isinstance(ids,list) or not 1<=len(ids)<=MAX_BATCH or any(not isinstance(x,str) for x in ids) or len(set(ids))!=len(ids):raise Error('请选择明确的隔离记录。')
            entries=[]
            for jid in ids:
                _,_,m,orig,data,fp=verify_isolated(s['root'],jid)
                if name=='prepare_restore' and orig.exists():raise Error('原位置已有文件，不能覆盖。')
                entries.append({'id':jid,'name':orig.name,'rel':m['rel'],'size':m['size'],'fp':fp})
            op=name.split('_')[1];token=self.issue({'operation':op,'root':s['root'],'entries':entries})
            return {'token':token,'files':[{k:v for k,v in x.items() if k!='fp'} for x in entries],'bytes':sum(x['size'] for x in entries)}
        if name in ('confirm_restore','confirm_purge'):
            op=name.split('_')[1]
            if op=='purge' and a.get('phrase')!='永久删除':raise Error('永久清除需要手动输入“永久删除”。')
            plan=self.consume(a,op);root=root_path(str(plan['root']));done=[];failed=[]
            for x in plan['entries']:
                try:(restore_one if op=='restore' else purge_one)(root,x['id'],x['fp']);done.append(x['id'])
                except (Error,OSError,ValueError) as e:failed.append({'id':x['id'],'name':x['name'],'reason':str(e) if isinstance(e,Error) else '路径或权限变化，未确认完成'})
            return {'done':done,'failed':failed,'isolated':journal_records(root),'refresh':True}
        raise Error('未知工具。')

S={'type':'string'};B={'type':'boolean'};N={'type':'number'};I={'type':'integer'};A={'type':'array','items':S,'maxItems':100}
def tool(name,title,description,params,required=(),entry=False,write=False,destructive=False):
    t={'name':name,'title':title,'description':description,'inputSchema':{'type':'object','properties':params,'required':list(required),'additionalProperties':False},'annotations':{'readOnlyHint':not write,'destructiveHint':destructive,'idempotentHint':not write,'openWorldHint':False},'_meta':{'ui':{'resourceUri':URI,'visibility':['model','app']} if entry else {'visibility':['app']}}}
    if entry:
        t['_meta']['openai/ui']={'entrypoints':[{'type':'global'}]}
        t['icons']=[{'src':'data:image/png;base64,'+base64.b64encode((BASE/'assets/icon.png').read_bytes()).decode(),'mimeType':'image/png','sizes':['64x64']}]
    return t
TOOLS=[
tool('open_artifact_manager','中间产物管理','打开本机中间产物管理界面，不扫描或清理。',{},entry=True),
tool('list_projects','项目列表','只读取当前账户本机 Codex 会话目录元数据。',{'fresh':B}),
tool('scan_project','扫描选定项目','有界扫描用户明确选择的项目文件元数据，不清理。',{'root':S},['root']),
tool('list_rows','筛选产物','按类型、时间和关键词浏览扫描结果。',{'scan':S,'category':S,'query':S,'sort':S,'folder':S,'offset':I,'since':N,'until':N},['scan']),
tool('find_duplicates','候选文件查重','分批 SHA-256 查重，复用已验证哈希，不修改。',{'scan':S},['scan']),
 tool('set_keep','保留规则','用户明确选择文件并标记保留或撤销个人保留标记，不修改项目文件。',{'scan':S,'ids':A,'keep':B},['scan','ids','keep'],write=True),
tool('preview','预览选定产物','仅在界面中读取选定候选的有限图片或文本。',{'scan':S,'id':S},['scan','id']),
tool('reveal','在资源管理器中定位','定位明确选定文件，不运行文件。',{'scan':S,'id':S},['scan','id']),
tool('prepare_isolate','准备可恢复清理','生成绑定确认信息，再次校验文件保护条件。',{'scan':S,'ids':A},['scan','ids']),
tool('confirm_isolate','确认移入隔离区','用户明确确认后移动选定普通文件，可恢复。',{'token':S,'confirmed':B},['token','confirmed'],write=True),
tool('list_isolated','隔离区','查看当前项目中本管理器隔离的文件。',{'scan':S},['scan']),
tool('prepare_restore','准备恢复','核对隔离记录与无覆盖恢复条件。',{'scan':S,'ids':A},['scan','ids']),
tool('confirm_restore','确认恢复','明确确认后恢复，绝不覆盖已有文件。',{'token':S,'confirmed':B},['token','confirmed'],write=True),
tool('prepare_purge','准备永久清除','只为隔离区中已核实文件创建确认。',{'scan':S,'ids':A},['scan','ids']),
tool('confirm_purge','确认永久清除','只能永久清除隔离区中明确选中的普通文件记录，须输入确认文字。',{'token':S,'confirmed':B,'phrase':S},['token','confirmed','phrase'],write=True,destructive=True)]
def dispatch(m,p,s):
    if m=='initialize':
        versions=['2025-03-26','2025-06-18','2025-11-25'];v=p.get('protocolVersion');return {'protocolVersion':v if v in versions else versions[-1],'capabilities':{'tools':{},'resources':{}},'serverInfo':{'name':'codex-artifact-manager','version':VERSION}}
    if m=='ping':return {}
    if m=='tools/list':return {'tools':TOOLS}
    if m=='resources/list':return {'resources':[{'uri':URI,'name':'中间产物管理','mimeType':MIME}]}
    if m=='resources/templates/list':return {'resourceTemplates':[]}
    if m=='resources/read' and p.get('uri') in (URI,LEGACY_URI):return {'contents':[{'uri':p['uri'],'mimeType':MIME,'text':(BASE/'assets/index.html').read_text(encoding='utf8'),'_meta':{'ui':{'csp':{'resourceDomains':[],'connectDomains':[],'frameDomains':[],'baseUriDomains':[]}},'openai/ui':{'availableDisplayModes':['inline','fullscreen'],'preferredDisplayMode':'fullscreen'}}}]}
    if m=='tools/call':
        try:
            data=s.call(p.get('name'),p.get('arguments',{}))
            return {'content':[{'type':'text','text':'操作完成，文件信息仅在本机界面显示。'}],'structuredContent':{'ok':True},'_meta':{'artifactManager':data}}
        except (Error,OSError,ValueError,TypeError,KeyError) as e:
            return {'content':[{'type':'text','text':str(e) if isinstance(e,Error) else '本机文件读取或操作失败，请检查项目路径和权限。'}],'isError':True}
    raise Error('不支持的 RPC。')
def trace(event):
    try:
        p=pathlib.Path(os.environ.get('LOCALAPPDATA',str(pathlib.Path.home())))/'CodexArtifactManager'
        if not (p/'enable-diagnostics').exists():return
        f=p/'diagnostic.log'
        if f.exists() and f.stat().st_size>32768:f.write_text('',encoding='utf8')
        with f.open('a',encoding='utf8') as o:o.write(str(time.time())+' '+VERSION+' '+event+chr(10))
    except OSError:pass
def main():
    sys.stdin.reconfigure(encoding='utf8');sys.stdout.reconfigure(encoding='utf8');s=Service()
    for raw in sys.stdin:
        try:
            obj=json.loads(raw)
            if 'id' not in obj:continue
            m=obj.get('method');params=obj.get('params') or {}
            if m in ('initialize','tools/list','resources/list','resources/read'):trace(m)
            elif m=='tools/call' and params.get('name') in {t['name'] for t in TOOLS}:trace('tools/call '+params['name'])
            try:r={'result':dispatch(m,params,s)}
            except Error:r={'error':{'code':-32601,'message':'不支持的方法'}}
            if r.get('result',{}).get('isError'):trace('tool error')
            print(json.dumps({'jsonrpc':'2.0','id':obj['id'],**r},ensure_ascii=False),flush=True)
        except (ValueError,TypeError,KeyError):continue
if __name__=='__main__':main()
