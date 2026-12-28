"""Windows standalone monitor: read real quota, queue exact chat, verify a new turn."""
import argparse, datetime, hashlib, json, os, pathlib, re, subprocess, sys, time, uuid
from resume import RPC, Stop, Unknown, parse_id, timestamp

ROOT=pathlib.Path(os.environ.get("LOCALAPPDATA",str(pathlib.Path.home())))/"CodexAutoResume"/"jobs"
DELAY=180
POLL=60
VERIFY_SECONDS=180
DEFAULT_PROMPT="继续刚才因使用限额耗尽而中断的工作。从已保存的进度接着执行，遵循会话原有模型、推理模式、权限和任务要求，完成后汇报实际结果。"

class Observer(RPC):
    """Separate short-lived stdio process, strictly a read-only client."""
    ALLOWED={"initialize","thread/read","thread/turns/list","thread/items/list","account/rateLimits/read"}
    def __init__(self,exe):
        # Start only a metadata reader. No resume/start/queue operations are permitted here.
        super().__init__(exe,observer=True)
    def call(self,method,params):
        if method not in self.ALLOWED: raise Stop("Read-only observer prohibits "+method)
        return super().call(method,params)

def account(r):
    # First-party provider is checked in observe(). Select default account quota
    # for an unloaded thread; require the Codex windows and account ID.
    try: u=r.call("account/rateLimits/read",{"excludeResetCreditDetails":True})
    except Stop as e: raise Unknown("Quota service unavailable; no send") from e
    if not u.get("accountId"): raise Stop("Account ID unavailable")
    s=(u.get("rateLimitsByLimitId") or {}).get("codex") or u.get("rateLimits")
    if not s or s.get("spendControlReached") is True: raise Stop("No ordinary Codex quota verified")
    w={x.get("windowDurationMins"):x for x in (s.get("primary"),s.get("secondary")) if isinstance(x,dict)}
    for n in (300,10080):
        if n not in w or type(w[n].get("usedPercent")) is not int or not 0<=w[n]["usedPercent"]<=100: raise Stop("Both Codex quota windows required")
    return {"account":hashlib.sha256(u["accountId"].encode()).hexdigest(),"short":w[300],"week":w[10080],"ordinary":u.get("ordinaryUsageAllowed") is True}

def observe(r,tid):
    t=r.call("thread/read",{"threadId":tid,"includeTurns":False})["thread"]
    if t.get("id")!=tid or t.get("modelProvider")!="openai": raise Stop("Only the exact first-party Codex chat is supported")
    if not all(t.get(k) for k in ("model","reasoningEffort","cwd")): raise Stop("Original model, mode or workspace cannot be verified")
    turns=r.call("thread/turns/list",{"threadId":tid,"limit":1,"sortDirection":"desc","itemsView":"summary"}).get("data",[])
    if len(turns)!=1 or not turns[0].get("id"): raise Stop("No latest turn verified")
    v=turns[0]
    # No transcript is stored: only status and classifier result.
    err=(v.get("error") or {}).get("message","")
    quota=(v.get("status")=="failed" and bool(re.search(r"usage limit|rate.limit|quota|额度|限额",err,re.I)))
    return {"threadId":tid,"turnId":v["id"],"turnStatus":v.get("status"),"quotaFailure":quota,"model":t["model"],"effort":t["reasoningEffort"],"cwd":t["cwd"],"title":t.get("name") or t.get("title") or tid,"accountUsage":account(r)}

def observation(exe,tid):
    with Observer(exe) as r: return observe(r,tid)

def identity(x):
    return tuple(x[k] for k in ("threadId","turnId","model","effort","cwd"))+(x["accountUsage"]["account"],)

def eligible(base,now):
    if identity(base)!=identity(now) or not now["quotaFailure"]: raise Stop("The original chat, failed turn, account or model settings changed")
    u=now["accountUsage"]
    return u["ordinary"] and u["short"]["usedPercent"]<100 and u["week"]["usedPercent"]<100

def initial_delay(base,now,user_start):
    if not base["quotaFailure"]: raise Stop("The target's latest turn is not a quota failure")
    u=base["accountUsage"]; start=max(now,user_start or now)
    for key in ("short","week"):
        if u[key]["usedPercent"]>=100:
            if type(u[key].get("resetsAt")) is not int: raise Stop(key+" reset time unavailable")
            start=max(start,u[key]["resetsAt"]+DELAY)
    if not u["ordinary"] and all(u[k]["usedPercent"]<100 for k in ("short","week")): raise Stop("Ordinary usage is unavailable for an unknown reason")
    return start

def put(path,data):
    temp=path.with_suffix("."+uuid.uuid4().hex+".tmp")
    temp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding="utf8")
    os.replace(temp,path)

def read(path): return json.loads(path.read_text(encoding="utf8"))
def cancel_path(path): return path.with_suffix(".cancel")

def mark_receipt(path,job,state,**kw):
    job.update(kw);job["state"]=state;job["updatedAt"]=datetime.datetime.now().astimezone().isoformat()
    put(path,job)
    print(json.dumps({"job":job["jobId"],"state":state,**kw},ensure_ascii=False),flush=True)

def validate_exe(exe):
    p=pathlib.Path(exe)
    if not p.is_absolute() or not p.is_file() or p.name.lower()!="codex.exe": raise Stop("Select the installed codex.exe")
    return str(p)

def enqueue(exe,tid,prompt,run=subprocess.run):
    """Official queue; no --resume, no model/effort overrides, no new thread."""
    v=run([exe,"queue","--thread",tid,"--message",prompt],capture_output=True,text=True,encoding="utf8",errors="replace",timeout=45)
    m=re.search(r"Queued message ([0-9a-fA-F-]{36}) for thread ([0-9a-fA-F-]{36})",v.stdout or "")
    if v.returncode or not m or m[2].lower()!=tid.lower(): raise Unknown("Queue receipt missing or mismatched; do not retry automatically")
    return m[1]

def text_mark(item,marker):
    # Do not inspect or log model reasoning. Match only user input's text.
    if item.get("type")!="userMessage":return False
    for x in item.get("content",[]):
        if isinstance(x,dict) and x.get("type")=="text" and marker in x.get("text",""):return True
    return False

def verify_once(r,tid,baseline,marker):
    turns=r.call("thread/turns/list",{"threadId":tid,"limit":5,"sortDirection":"desc","itemsView":"summary"}).get("data",[])
    for t in turns:
        if t.get("id")==baseline:break
        if not t.get("id"):continue
        matched=any(text_mark(x,marker) for x in t.get("items",[]))
        if not matched:
            page=r.call("thread/items/list",{"threadId":tid,"turnId":t["id"],"limit":8,"sortDirection":"asc","deferImages":True})
            matched=any(text_mark(x.get("item",{}),marker) for x in page.get("data",[]))
        if matched:
            # Receipt proves a new turn with the exact marker, not just a queued item.
            live=r.call("thread/read",{"threadId":tid,"includeTurns":False})["thread"]
            return {"turnId":t["id"],"turnStatus":t.get("status"),"model":live.get("model"),"effort":live.get("reasoningEffort")}
    return None

def worker(path,observe_fn=observation):
    job=read(path); base=job["baseline"]; exe=job["exe"]; tid=base["threadId"]
    if job["state"] not in ("armed","waiting"): raise Stop("Only an armed job can run")
    # Exclusive worker lock prevents multiple launches. Do not automatically
    # recover stale worker locks; a lost process requires review.
    lock=path.with_suffix(".lock")
    try:
        with lock.open("x",encoding="utf8") as f:f.write(str(os.getpid()))
    except FileExistsError:raise Stop("A worker is already active or needs review")
    try:
        mark_receipt(path,job,"waiting")
        while time.time()<job["deadline"]:
            if cancel_path(path).exists(): mark_receipt(path,job,"cancelled");return
            if time.time()<job["notBefore"]:
                time.sleep(min(15,max(0,job["notBefore"]-time.time())));continue
            try:
                current=observe_fn(exe,tid)
                if not eligible(base,current):time.sleep(POLL);continue
            except Unknown:time.sleep(POLL);continue
            except Stop as e:mark_receipt(path,job,"stopped",reason=str(e));return
            # Second fresh read closes the ordinary check/dispatch gap as far as possible.
            # A transient read error may be retried only before sending.
            try:
                if not eligible(base,observe_fn(exe,tid)):
                    time.sleep(POLL);continue
            except Unknown:
                time.sleep(POLL);continue
            if job.get("openDesktop") and os.name!="nt":
                mark_receipt(path,job,"stopped",reason="Windows desktop required");return
            if cancel_path(path).exists() or time.time()>=job["deadline"]:
                mark_receipt(path,job,"cancelled" if cancel_path(path).exists() else "expired");return
            mark_receipt(path,job,"sending") # durable before any possibly delivered request
            if cancel_path(path).exists():mark_receipt(path,job,"cancelled");return
            try:
                receipt=enqueue(exe,tid,job["prompt"]+"\n\n[Codex Auto Resume:"+job["jobId"]+"]")
            except (Unknown,subprocess.TimeoutExpired,OSError) as e:
                mark_receipt(path,job,"uncertain",reason=str(e));return
            mark_receipt(path,job,"queued",queueId=receipt)
            # Live Windows test: queue first, then open the exact thread URI.
            # This invites the desktop to consume the existing queue, not send again.
            if job.get("openDesktop"):
                try: os.startfile("codex://threads/"+tid)
                except OSError:
                    mark_receipt(path,job,"queued",queueId=receipt,warning="Could not open original Desktop chat; verifying without retry")
            marker="[Codex Auto Resume:"+job["jobId"]+"]"
            end=time.time()+VERIFY_SECONDS
            while time.time()<end:
                try:
                    with Observer(exe) as r: found=verify_once(r,tid,base["turnId"],marker)
                    if found:
                        status=found["turnStatus"]
                        if found["model"]!=base["model"] or found["effort"]!=base["effort"]:
                            mark_receipt(path,job,"mode_changed",**found);return
                        if status in ("inProgress","completed"):
                            mark_receipt(path,job,"started" if status=="inProgress" else "completed",**found);return
                        if status in ("failed","interrupted"):
                            mark_receipt(path,job,"turn_failed",**found);return
                except (Unknown,Stop,OSError,KeyError):pass
                time.sleep(5)
            mark_receipt(path,job,"queued_unverified",reason="No matching new turn observed; check original chat. No automatic resend.");return
        mark_receipt(path,job,"expired")
    except (Stop,Unknown,OSError,ValueError,KeyError) as e:
        mark_receipt(path,job,"stopped" if job["state"] in ("armed","waiting") else "uncertain",reason=str(e))
    finally:
        lock.unlink(missing_ok=True)

def arm(exe,tid,until,not_before,prompt,open_desktop=True,root=ROOT,launch=True,expected_identity=None):
    base=observation(exe,tid);now=time.time()
    if expected_identity is not None and identity(base)!=expected_identity: raise Stop("原会话在检查后发生变化，请重新检查")
    if not now<until<=now+86400:raise Stop("Deadline must be within next 24 hours")
    start=initial_delay(base,now,not_before)
    if start>until:raise Stop("No eligible time before deadline")
    root.mkdir(parents=True,exist_ok=True)
    path=root/(tid+"-"+parse_id(base["turnId"])+".json")
    job={"jobId":str(uuid.uuid4()),"state":"armed","baseline":base,"exe":exe,"notBefore":start,"deadline":until,"prompt":prompt,"openDesktop":open_desktop}
    try:
        with path.open("x",encoding="utf8") as f:json.dump(job,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
    except FileExistsError:raise Stop("This failed turn already has a job; inspect prior receipt instead of duplicating")
    if launch:
        if os.name!="nt":raise Stop("Windows detached worker is required")
        log=path.with_suffix(".log")
        try:
            with log.open("ab") as out:
                subprocess.Popen([sys.executable,str(pathlib.Path(__file__).resolve()),"worker","--job",str(path)],stdin=subprocess.DEVNULL,stdout=out,stderr=out,creationflags=subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP,close_fds=True)
        except OSError as e:mark_receipt(path,job,"launch_failed",reason=str(e));raise Stop("Detached worker couldn't start") from e
    return path,job

def public(x):
    y=dict(x);u=dict(y["accountUsage"]);u.pop("account",None);y["accountUsage"]=u;return y

def job_path(value):
    p=pathlib.Path(value).resolve()
    if p.parent!=ROOT.resolve() or p.suffix!=".json":raise Stop("Job file must be inside the Auto Resume jobs directory")
    return p

def main():
    p=argparse.ArgumentParser(description=__doc__);s=p.add_subparsers(dest="cmd",required=True)
    for name in ("probe","arm"):
        a=s.add_parser(name);a.add_argument("--codex",required=True);a.add_argument("--thread",required=True)
        if name=="arm":
            a.add_argument("--confirm",action="store_true");a.add_argument("--until",required=True);a.add_argument("--not-before")
            a.add_argument("--prompt",default=DEFAULT_PROMPT);a.add_argument("--no-open-desktop",action="store_true")
    for name in ("worker","status","cancel"):
        a=s.add_parser(name);a.add_argument("--job",required=True)
    a=s.add_parser("list")
    args=p.parse_args()
    if args.cmd in ("probe","arm"):
        exe=validate_exe(args.codex);tid=parse_id(args.thread)
        if args.cmd=="probe":print(json.dumps(public(observation(exe,tid)),ensure_ascii=False,indent=2));return
        if not args.confirm:raise Stop("Explicit --confirm required")
        path,job=arm(exe,tid,timestamp(args.until),timestamp(args.not_before) if args.not_before else None,args.prompt,not args.no_open_desktop)
        print(json.dumps({"job":str(path),"state":job["state"],"nextCheck":datetime.datetime.fromtimestamp(job["notBefore"]).astimezone().isoformat()},ensure_ascii=False));return
    if args.cmd=="list":
        print(json.dumps([{"job":str(x),"state":read(x).get("state"),"thread":read(x).get("baseline",{}).get("title")} for x in sorted(ROOT.glob("*.json"))],ensure_ascii=False,indent=2));return
    path=job_path(args.job)
    if args.cmd=="worker":worker(path)
    elif args.cmd=="status":
        job=read(path);job["baseline"]=public(job["baseline"]);print(json.dumps(job,ensure_ascii=False,indent=2))
    else:
        if read(path)["state"] not in ("armed","waiting"):raise Stop("Already submitted or terminal; cannot undo queued work")
        cancel_path(path).touch();print("Cancellation requested before enqueue; inspect status.")

if __name__=="__main__":
    try: main()
    except (Stop,Unknown,ValueError,KeyError,OSError) as e:print("Stopped safely:",e);raise SystemExit(2)
