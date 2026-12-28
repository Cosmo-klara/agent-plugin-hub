"""Conservative local artifact inventory and recoverable quarantine."""
import collections,contextlib,hashlib,json,os,pathlib,re,secrets,sqlite3,stat,subprocess,time,uuid
QNAME='.codex-artifact-quarantine'
MAX_SCAN=18000
MAX_DEPTH=24
PAGE=160
MAX_BATCH=100
MAX_HASH_BYTES=1024*1024*1024
MAX_HASH_FILE=128*1024*1024
MAX_HASH_FILES=500
class Error(Exception):pass
def clip(v,n=300):return str(v or '')[:n]
def is_reparse(st):return stat.S_ISLNK(st.st_mode) or bool(getattr(st,'st_file_attributes',0)&0x400)
def same(a,b):return os.path.normcase(str(a))==os.path.normcase(str(b))
def inside(p,r):
    try:p.relative_to(r);return True
    except ValueError:return False
def no_links(path):
    path=pathlib.Path(path)
    for part in reversed([path,*path.parents]):
        if is_reparse(part.lstat()):raise Error('含链接或其他重解析路径，已拒绝。')
    return path
def root_path(raw):
    if not isinstance(raw,str) or not raw.strip() or len(raw)>1500:raise Error('请选择具体的本机项目文件夹。')
    p=pathlib.Path(raw.strip().strip('"'))
    if not p.is_absolute() or str(p).startswith(('\\\\','//')) or '..' in p.parts:raise Error('只支持本机绝对路径，不扫描网络共享或上级跳转。')
    no_links(p);p=p.resolve(strict=True)
    if not p.is_dir() or p==p.parent:raise Error('请选择项目目录，而非磁盘根目录。')
    home=pathlib.Path.home().resolve()
    if any(same(p,x) for x in [home,home/'Documents',home/'Desktop',home/'Downloads']) or inside(home,p):raise Error('扫描范围过大，请选择具体项目子目录。')
    denied=[home/'.codex',home/'.agents',home/'.git',home/'.aws',home/'AppData']
    for key in ('SystemRoot','ProgramFiles','ProgramFiles(x86)','ProgramData'):
        if os.environ.get(key):denied.append(pathlib.Path(os.environ[key]))
    if any(inside(p,x.resolve()) for x in denied if x.exists()):raise Error('系统、账户和应用数据目录不在清理范围。')
    if any(part.lower() in ('.git','.codex','.agents',QNAME) for part in p.parts):raise Error('受保护目录不能作为项目根。')
    return p
def rel_parts(raw):
    if not isinstance(raw,str) or not raw or len(raw)>1500:raise Error('无效路径。')
    p=pathlib.PurePath(raw.replace('\\','/'))
    if p.is_absolute() or any(x in ('..','.') or ':' in x or x.endswith(('.', ' ')) for x in p.parts):raise Error('不安全的路径片段。')
    return p.parts
def resolve_rel(root,rel,kind='file'):
    parts=rel_parts(rel);p=root.joinpath(*parts)
    if not inside(p,root) or p==root:raise Error('路径不在选定项目内。')
    no_links(root);current=root
    for i,part in enumerate(parts):
        current=current/part;st=current.lstat()
        if is_reparse(st):raise Error('拒绝链接或重解析点。')
        if i<len(parts)-1 and not stat.S_ISDIR(st.st_mode):raise Error('父路径不是目录。')
    if kind=='file' and (not stat.S_ISREG(st.st_mode) or st.st_nlink!=1):raise Error('仅支持普通、非硬链接文件。')
    if kind=='dir' and not stat.S_ISDIR(st.st_mode):raise Error('目标不是目录。')
    return current
def fingerprint(st):return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)
def file_fp(p):return fingerprint(p.lstat())
def epoch(x):return x/1000 if isinstance(x,(int,float)) and x>1e12 else x if isinstance(x,(int,float)) else 0
SKIP={'.git','.hg','.svn','.codex','.agents','.aws','.venv','venv','node_modules','vendor','site-packages','.idea','.vscode','.mypy_cache','.pytest_cache','.ruff_cache','.cache','checkpoints','weights','datasets','dataset','raw','raw_data','raw-data','secrets','credentials',QNAME}
PROTECTED_PARTS={'raw','raw_data','raw-data','dataset','datasets','ground_truth','ground-truth','golden','baseline','baselines','source','src','secrets','credentials','release','releases','published','deliverables','final'}
TEMP_DIRS={'tmp','temp','scratch','staging','preview','previews','screenshots','drafts','iterations','intermediate','intermediates','test-output','test-results','test_artifacts','test-artifacts'}
OUTPUT_DIRS={'build','dist','out','output','outputs','artifacts','results','runs','reports','exports','render','renders'}
CODE={'.py','.pyw','.js','.ts','.tsx','.jsx','.c','.h','.cpp','.hpp','.cc','.cs','.java','.go','.rs','.rb','.php','.sh','.ps1','.bat','.cmd','.sql','.toml','.yaml','.yml','.ini','.cfg','.env','.dll','.exe','.msi','.lnk','.sys','.ipynb','.ino','.m','.sln','.csproj','.vcxproj'}
RAWDATA={'.h5','.hdf5','.parquet','.npy','.npz','.pkl','.pickle','.pt','.pth','.safetensors','.onnx','.db','.sqlite','.sqlite3','.bin','.las','.pcd','.ply','.bag','.rosbag','.tfrecord'}
DATA={'.csv','.tsv','.json','.jsonl','.xml'}
ASSETS={'.png','.jpg','.jpeg','.webp','.gif','.bmp','.tif','.tiff','.svg','.pdf','.docx','.pptx','.xlsx','.md','.txt','.log','.html','.htm','.zip','.tar','.gz','.7z','.rar','.mp4','.webm','.mov','.wav','.mp3'}
PROTECTED_NAMES={'readme','license','copying','changelog','agents.md','skill.md','package.json','package-lock.json','requirements.txt','pyproject.toml','cargo.toml','dockerfile','makefile'}
MARK=re.compile(r'(^|[._\-\s])(preview|draft|iteration|iter\d+|scratch|temp|tmp|debug|test-output|test-result)(?=$|[._\-\s])',re.I)
FINAL=re.compile(r'(^|[._\-\s])(final|release|published|deliverable|finalized|baseline|golden|raw|dataset|source|original)(?=$|[._\-\s])',re.I)
def git_state(root):
    cmd=['git','-C',str(root)];kw=dict(capture_output=True,timeout=10,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
    try:
        g=subprocess.run(cmd+['rev-parse','--is-inside-work-tree'],**kw)
        if g.returncode:return ('unknown' if any((a/'.git').exists() for a in (root,*root.parents)) else 'none',set())
        g=subprocess.run(cmd+['ls-files','-z','--','.'],**kw)
        if g.returncode:return 'unknown',set()
        return 'git',{git_key(os.fsdecode(x)) for x in g.stdout.split(b'\0') if x}
    except (OSError,subprocess.TimeoutExpired):return ('unknown' if any((a/'.git').exists() for a in (root,*root.parents)) else 'none',set())
def git_key(rel):return os.path.normcase(os.path.normpath(rel)).replace('\\','/')
def classify(rel,st,git_mode,tracked,now=None):
    p=pathlib.PurePosixPath(rel.replace('\\','/'));parts=[x.lower() for x in p.parts[:-1]];name=p.name.lower();ext=p.suffix.lower()
    if git_mode=='unknown':return 'protected','Git 状态无法核实'
    if git_key(rel) in tracked:return 'protected','Git 已跟踪文件'
    if st.st_nlink!=1:return 'protected','硬链接或文件状态异常'
    if any(x in PROTECTED_PARTS for x in parts) or FINAL.search(name):return 'protected','正式输出 / 原始数据命名或目录'
    if name in PROTECTED_NAMES or p.stem.lower() in ('readme','license','changelog') or name.startswith('.') or ext in CODE or ext in RAWDATA:return 'protected','源码、配置、原始数据或关键文件类型'
    if any(x.startswith('.') for x in parts):return 'protected','隐藏配置目录'
    if (now or time.time())-st.st_mtime<120:return 'protected','最近 2 分钟内有修改'
    if '__pycache__' in parts and ext in ('.pyc','.pyo'):return 'cache','Python 可重建字节码缓存'
    temp=any(x in TEMP_DIRS for x in parts);output=any(x in OUTPUT_DIRS for x in parts)
    if ext in DATA and not temp:return 'protected','可能是原始实验记录或配置'
    if ext in ASSETS or (ext in DATA and temp):
        if temp:return 'review','临时 / 预览目录，仍需确认'
        if MARK.search(name):return 'review','迭代 / 草稿命名，仍需确认'
        if output:return 'review','生成结果目录，可能仍有价值'
    return 'protected','来源或用途不明确，默认保护'
def public_row(r):return {k:v for k,v in r.items() if k!='fp' and not k.startswith('_')}
def scan(root,git_fn=git_state,limit=MAX_SCAN):
    mode,tracked=git_fn(root);rows=[];errors=0;skipped=0;truncated=False;n=0;now=time.time();deadline=time.monotonic()+9
    stack=[(root,0)]
    while stack:
        if n>=limit or time.monotonic()>=deadline:truncated=True;break
        folder,depth=stack.pop()
        if depth>MAX_DEPTH:skipped+=1;continue
        try:
            no_links(folder)
            with os.scandir(folder) as it:
                for entry in it:
                    n+=1
                    if n>=limit or time.monotonic()>=deadline:truncated=True;break
                    name=entry.name;lower=name.lower();p=pathlib.Path(entry.path)
                    try:
                        st=entry.stat(follow_symlinks=False)
                        if is_reparse(st):skipped+=1;continue
                        if stat.S_ISDIR(st.st_mode):
                            if lower in SKIP or (lower.startswith('.') and lower!='__pycache__') or (p/'.git').exists():skipped+=1;continue
                            stack.append((p,depth+1));continue
                        if not stat.S_ISREG(st.st_mode):skipped+=1;continue
                        # On Windows DirEntry.stat may have zero file identity/link fields.
                        # Use lstat for the same identity representation used at confirmation.
                        st=p.lstat()
                        if is_reparse(st) or not stat.S_ISREG(st.st_mode):skipped+=1;continue
                        rel=p.relative_to(root).as_posix();cat,why=classify(rel,st,mode,tracked,now)
                        rows.append({'id':secrets.token_hex(12),'name':name,'rel':rel,'size':st.st_size,'modified':st.st_mtime,'created':st.st_ctime,'category':cat,'reason':why,'fp':fingerprint(st),'duplicate':None,'type':p.suffix.lower() or 'other','_search':rel.casefold(),'_dir':pathlib.PurePosixPath(rel).parent.as_posix(),'kept':False})
                    except (OSError,ValueError):errors+=1
                if truncated:break
        except (OSError,Error):errors+=1
    return mode,rows,{'visited':n,'errors':errors,'skipped':skipped,'truncated':truncated}

def atomic_json(p,j):
    tmp=p.with_name(p.name+'.'+uuid.uuid4().hex+'.tmp')
    with tmp.open('x',encoding='utf8') as f:json.dump(j,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
    os.replace(tmp,p)
def journal_root(root,create=False):
    q=root/QNAME
    if not q.exists():
        if not create:return None
        q.mkdir(exist_ok=False)
        atomic_json(q/'marker.json',{'kind':'codex-artifact-quarantine','version':1,'root':str(root)})
        (q/'.gitignore').write_text('*\n',encoding='utf8')
    resolve_rel(root,QNAME,'dir')
    marker=resolve_rel(root,QNAME+'/marker.json')
    with marker.open(encoding='utf8') as f:meta=json.load(f)
    if meta.get('kind')!='codex-artifact-quarantine' or not same(meta.get('root',''),root):raise Error('隔离目录不是本管理器创建的，拒绝操作。')
    return q
def record(root,jid):
    try:
        if str(uuid.UUID(jid))!=jid:raise ValueError()
    except (TypeError,ValueError,AttributeError):raise Error('无效隔离记录。')
    q=journal_root(root)
    if not q:raise Error('隔离区不存在。')
    rel=QNAME+'/'+jid
    folder=resolve_rel(root,rel,'dir');p=resolve_rel(root,rel+'/record.json')
    m=json.loads(p.read_text(encoding='utf8'))
    if m.get('id')!=jid or not same(m.get('root',''),root):raise Error('隔离记录不匹配。')
    orig=root.joinpath(*rel_parts(m.get('rel')))
    if orig==root or not inside(orig,root) or QNAME in orig.relative_to(root).parts:raise Error('无效原始路径。')
    data=folder/'data'
    if data.exists():resolve_rel(root,rel+'/data')
    return folder,p,m,orig,data
def journal_records(root):
    q=journal_root(root)
    if not q:return []
    rows=[]
    for d in q.iterdir():
        try:
            if not d.is_dir() or is_reparse(d.lstat()):continue
            _,_,m,original,data=record(root,d.name)
            if m.get('state') not in ('quarantined','pending','purging') and not data.exists():continue
            status=m.get('state','unknown')
            if data.exists() and status=='pending' and not original.exists():status='quarantined'
            rows.append({'id':m['id'],'name':original.name,'rel':m['rel'],'size':m.get('size',0),'state':status,'when':m.get('when',0),'present':data.exists()})
        except (OSError,Error,ValueError,KeyError,TypeError):continue
    return sorted(rows,key=lambda x:x['when'],reverse=True)
def fresh_candidate(root,row,git_mode,tracked):
    p=resolve_rel(root,row['rel']);st=p.lstat()
    if any((x/".git").exists() for x in p.parents if x!=root and inside(x,root)):raise Error("发现嵌套 Git 仓库，拒绝移动。")
    if fingerprint(st)!=tuple(row['fp']):raise Error('文件在扫描后变化，请刷新后再确认。')
    category,_=classify(row['rel'],st,git_mode,tracked)
    if category not in ('review','cache'):raise Error('文件现在属于保护范围，已拒绝。')
    return p
def isolate_one(root,row,mode,tracked):
    p=fresh_candidate(root,row,mode,tracked);q=journal_root(root,True)
    jid=str(uuid.uuid4());folder=q/jid;folder.mkdir(exist_ok=False);resolve_rel(root,QNAME+'/'+jid,'dir')
    rec=folder/'record.json';data=folder/'data'
    m={'id':jid,'root':str(root),'rel':row['rel'],'size':row['size'],'when':time.time(),'state':'pending','originalFp':list(row['fp'])}
    atomic_json(rec,m)
    p=fresh_candidate(root,row,mode,tracked)
    if data.exists():raise Error('隔离目标冲突，未移动。')
    if os.name!='nt':raise Error('只允许 Windows 无覆盖原子移动。')
    os.rename(p,data)
    m['quarantineFp']=list(file_fp(data));m['state']='quarantined';atomic_json(rec,m)
    return jid
def verify_isolated(root,jid):
    folder,rec,m,orig,data=record(root,jid)
    if not data.exists():raise Error('隔离文件不存在。')
    if m.get('state') not in ('quarantined','pending'):raise Error('隔离记录不是可操作状态。')
    fp=list(file_fp(data));expected=m.get('quarantineFp')
    if expected and fp!=expected:raise Error('隔离文件已经变化，拒绝操作。')
    if not expected and fp[:4]!=m.get('originalFp',[])[:4]:raise Error('无法核实中断记录的原文件身份。')
    return folder,rec,m,orig,data,fp
def restore_one(root,jid,expected):
    _,rec,m,orig,data,fp=verify_isolated(root,jid)
    if fp!=expected:raise Error('隔离文件在确认后变化。')
    if orig.exists():raise Error('原位置已有文件，不覆盖。')
    if not inside(orig.parent,root):raise Error('原目录超出项目。')
    no_links(orig.parent)
    if not orig.parent.is_dir():raise Error('原父目录不存在。')
    if os.name!='nt':raise Error('仅支持 Windows 无覆盖原子恢复。')
    if orig.exists():raise Error('原位置冲突。')
    os.rename(data,orig);m['state']='restored';m['finished']=time.time();atomic_json(rec,m)
def purge_one(root,jid,expected):
    _,rec,m,_,data,fp=verify_isolated(root,jid)
    if fp!=expected:raise Error('隔离文件在确认后变化。')
    m['state']='purging';atomic_json(rec,m)
    # Only one exact journal-owned ordinary file. Never recursive deletion.
    try:data.unlink()
    except OSError:
        m['state']='quarantined';atomic_json(rec,m);raise
    m['state']='purged';m['finished']=time.time();atomic_json(rec,m)
class KeepStore:
    # User-approved protections persist separately from the project. No file contents stored.
    def __init__(self,path=None):
        self.path=pathlib.Path(path) if path else pathlib.Path(os.environ.get('LOCALAPPDATA',str(pathlib.Path.home())))/'CodexArtifactManager'/'protected.sqlite'
    @staticmethod
    def rootkey(root):return hashlib.sha256(os.path.normcase(str(root)).encode('utf8')).hexdigest()
    @staticmethod
    def key(rel):return hashlib.sha256(git_key(rel).encode('utf8')).hexdigest()
    def read(self,root):
        p=self.path
        if not p.exists():return set()
        no_links(p)
        try:
            with contextlib.closing(sqlite3.connect(p.as_uri()+'?mode=ro',uri=True,timeout=3)) as conn:
                return {r[0] for r in conn.execute('SELECT rel FROM kept WHERE root=?',(self.rootkey(root),))}
        except sqlite3.Error:raise Error('保留规则数据库无法读取，为安全起见拒绝清理。')
    def change(self,root,rels,keep):
        p=self.path;p.parent.mkdir(parents=True,exist_ok=True);no_links(p.parent)
        if p.exists():no_links(p)
        rows=[(self.rootkey(root),self.key(r)) for r in rels]
        try:
            with contextlib.closing(sqlite3.connect(p,timeout=5)) as conn,conn:
                conn.execute('CREATE TABLE IF NOT EXISTS kept(root TEXT NOT NULL,rel TEXT NOT NULL,PRIMARY KEY(root,rel))')
                if keep:conn.executemany('INSERT OR IGNORE INTO kept(root,rel) VALUES(?,?)',rows)
                else:conn.executemany('DELETE FROM kept WHERE root=? AND rel=?',rows)
        except sqlite3.Error:raise Error('保留规则保存失败，未修改项目文件。')
def apply_kept(rows,keys):
    for r in rows:
        if '_base_category' not in r:r['_base_category']=r['category'];r['_base_reason']=r['reason']
        if keys and '_keep_key' not in r:r['_keep_key']=KeepStore.key(r['rel'])
        keep=bool(keys) and r.get('_keep_key') in keys
        r['kept']=keep;r['category']='protected' if keep else r['_base_category']
        r['reason']='你明确标记为保留' if keep else r['_base_reason']
        if keep:r['duplicate']=None
    counts=collections.Counter(r['duplicate'] for r in rows if r['duplicate'])
    for r in rows:
        if r['duplicate'] and counts[r['duplicate']]<2:r['duplicate']=None
def duplicate_groups(root,rows,cache=None,failed=None):
    # Continue across bounded batches instead of repeatedly hashing the same first 500.
    cache={} if cache is None else cache;failed=set() if failed is None else failed
    groups=collections.defaultdict(list);oversize=0
    for r in rows:
        r['duplicate']=None
        if r['category']=='protected':continue
        if r['size']>MAX_HASH_FILE:oversize+=1
        elif r['size']>0:groups[r['size']].append(r)
    work=[x for group in groups.values() if len(group)>1 for x in group]
    work_ids={r['id'] for r in work}
    for k in list(cache):
        if k not in work_ids:cache.pop(k,None)
    failed.intersection_update(work_ids)
    matches=collections.defaultdict(list);used=0;hashed=0;reused=0;end=time.monotonic()+12
    changed=set();new=[];parents={}
    def cached_fingerprint(row):
        # Cached hashes are never used to delete files. Check every file's fresh identity,
        # while verifying each shared parent only once in this advisory pass.
        pp=pathlib.PurePosixPath(row['rel']);parent=pp.parent.as_posix()
        if parent not in parents:parents[parent]=no_links(root) if parent=='.' else resolve_rel(root,parent,'dir')
        p=parents[parent]/pp.name;st=p.lstat()
        if is_reparse(st) or not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:raise Error('链接或文件变化')
        return fingerprint(st)
    # Every cached hash is revalidated against the scan fingerprint before display.
    for r in work:
        k=r['id']
        if k not in cache:
            if k not in failed:new.append(r)
            continue
        try:
            if cached_fingerprint(r)!=tuple(r['fp']) or cache[k][0]!=tuple(r['fp']):raise Error('文件变化')
            matches[(r['size'],cache[k][1])].append(r);reused+=1
        except (Error,OSError):cache.pop(k,None);failed.add(k);changed.add(k)
    attempted=0
    for r in new:
        if attempted>=MAX_HASH_FILES or used+r['size']>MAX_HASH_BYTES or time.monotonic()>end:break
        k=r['id'];attempted+=1;used+=r['size']
        try:
            path=resolve_rel(root,r['rel'])
            if file_fp(path)!=tuple(r['fp']):raise Error('文件变化')
            h=hashlib.sha256();complete=True
            with path.open('rb') as f:
                for b in iter(lambda:f.read(1024*1024),b''):
                    if time.monotonic()>end:complete=False;break
                    h.update(b)
            if not complete:break
            if file_fp(path)!=tuple(r['fp']):raise Error('文件变化')
            digest=h.digest();cache[k]=(tuple(r['fp']),digest);matches[(r['size'],digest)].append(r);hashed+=1
        except (Error,OSError):failed.add(k);changed.add(k)
    count=0;potential=0
    for (size,digest),group in matches.items():
        if len(group)>1:
            count+=1;potential+=size*(len(group)-1)
            for r in group:r['duplicate']=digest.hex()[:10]
    pending=sum(1 for r in work if r['id'] not in cache and r['id'] not in failed)
    return {'groups':count,'matched':sum(1 for x in rows if x['duplicate']),'potentialBytes':potential,'hashed':hashed,'reused':reused,'checked':len(cache),'workTotal':len(work),'pending':pending,'unverified':len(failed),'oversize':oversize,'bytesReadUpper':used,'partial':pending>0}
