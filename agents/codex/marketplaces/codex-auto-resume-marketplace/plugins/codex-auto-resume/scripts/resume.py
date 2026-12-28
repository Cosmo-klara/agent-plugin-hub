"""Watch one explicitly selected quota-blocked thread on an existing App Server."""
import argparse, datetime, json, os, pathlib, queue, re, subprocess, threading, time, uuid

class Stop(Exception): pass
class Unknown(Exception): pass

def parse_id(s):
    m=re.fullmatch(r"(?:codex://threads/)?([0-9a-fA-F-]{36})(?:\?hostId=local)?",s)
    if not m: raise Stop("Use an exact local thread ID or link")
    return str(uuid.UUID(m[1]))

def timestamp(s):
    x=datetime.datetime.fromisoformat(s)
    if x.tzinfo is None: raise Stop("Explicit UTC offset required")
    return x.timestamp()

class RPC:
    def __init__(self,exe,sock=None,observer=False):
        cmd=[exe,"app-server","--stdio"] if observer else [exe,"app-server","proxy"]
        if sock and not observer: cmd+=["--sock",sock]
        self.p=subprocess.Popen(cmd,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding="utf-8",bufsize=1)
        self.q=queue.Queue(); self.seq=0
        def read():
            try:
                for line in self.p.stdout: self.q.put(json.loads(line))
            except (OSError,ValueError): pass
            finally: self.q.put(None)
        threading.Thread(target=read,daemon=True).start()
        try:
            self.call("initialize",{"clientInfo":{"name":"codex-auto-resume","version":"0.3.0"},"capabilities":{"experimentalApi":True}})
            self.write({"method":"initialized","params":{}})
        except BaseException: self.close(); raise
    def write(self,v):
        try: self.p.stdin.write(json.dumps(v)+"\n"); self.p.stdin.flush()
        except OSError as e: raise Unknown("Control connection unavailable") from e
    def call(self,method,params):
        self.seq+=1; i=self.seq
        self.write({"id":i,"method":method,"params":params})
        end=time.monotonic()+30
        while time.monotonic()<end:
            try: r=self.q.get(timeout=max(.01,end-time.monotonic()))
            except queue.Empty: raise Unknown("Control connection timeout")
            if r is None: raise Unknown("Existing control connection closed")
            if r.get("id")==i and ("result" in r or "error" in r):
                if "error" in r: raise Stop(method+" rejected by server")
                return r["result"]
            if "method" in r and "id" in r: raise Stop("Server requires interaction; no automatic approvals")
        raise Unknown("Control response timeout")
    def close(self):
        if self.p.poll() is None:
            self.p.terminate()
            try: self.p.wait(timeout=5)
            except subprocess.TimeoutExpired: self.p.kill(); self.p.wait()
    def __enter__(self): return self
    def __exit__(self,*_): self.close()

def snapshot(r,tid):
    t=r.call("thread/read",{"threadId":tid,"includeTurns":False})["thread"]
    if t.get("id")!=tid or t.get("status",{}).get("type") not in ("idle","notLoaded","systemError"):
        raise Stop("Thread mismatch, active, or unknown")
    if not all(t.get(k) for k in ("model","reasoningEffort","cwd")): raise Stop("Cannot verify model/mode/workspace")
    turns=r.call("thread/turns/list",{"threadId":tid,"limit":1,"sortDirection":"desc","itemsView":"summary"}).get("data",[])
    if len(turns)!=1: raise Stop("Cannot verify latest turn")
    last=turns[0]
    if last.get("status")!="failed" or not last.get("id") or not re.search(r"usage limit|rate.limit|quota|额度|限额",(last.get("error") or {}).get("message",""),re.I):
        raise Stop("Latest turn isn't a verified quota failure")
    return (tid,last["id"],t["model"],t["reasoningEffort"],t["cwd"]),t["status"]["type"]

def inspect(r,tid):
    ident,status=snapshot(r,tid)
    if status=="notLoaded":
        v=r.call("thread/resume",{"threadId":tid,"excludeTurns":True})
        if v.get("thread",{}).get("id")!=tid or v.get("model")!=ident[2] or v.get("reasoningEffort")!=ident[3]:
            raise Stop("Resumed mode differs or unavailable")
        if snapshot(r,tid)[0]!=ident: raise Stop("Thread changed while loading")
    u=r.call("account/rateLimits/read",{"threadId":tid,"excludeResetCreditDetails":True})
    if not u.get("accountId"): raise Stop("Cannot verify account identity")
    s=(u.get("rateLimitsByLimitId") or {}).get("codex") or u.get("rateLimits")
    if not s or s.get("spendControlReached") is True: raise Stop("Ordinary quota unavailable")
    w={a.get("windowDurationMins"):a for a in (s.get("primary"),s.get("secondary")) if isinstance(a,dict)}
    for n in (300,10080):
        if n not in w or type(w[n].get("usedPercent")) is not int or not 0<=w[n]["usedPercent"]<=100: raise Stop("Both quota windows required")
    return ident,u["accountId"],w[300],w[10080],u.get("ordinaryUsageAllowed") is True

def send_once(r,baseline,not_before,receipt,prompt):
    x=inspect(r,baseline[0][0])
    if x[:2]!=baseline[:2]: raise Stop("Thread, account, mode or failed turn changed")
    if time.time()<not_before or not x[4] or x[2]["usedPercent"]>=100 or x[3]["usedPercent"]>=100: return None
    if snapshot(r,baseline[0][0])[0]!=baseline[0]: raise Stop("Thread advanced before send")
    receipt.parent.mkdir(parents=True,exist_ok=True)
    try:
        with receipt.open("x",encoding="utf8") as f:
            f.write("Delivery uncertain; inspect original thread before retry."); f.flush(); os.fsync(f.fileno())
    except FileExistsError: raise Stop("Prior send or uncertain receipt exists")
    result=r.call("turn/start",{"threadId":x[0][0],"input":[{"type":"text","text":prompt}]})
    turn=result.get("turn",{})
    if not turn.get("id") or turn["id"]==x[0][1]: raise Unknown("No new turn receipt; don't resend")
    data={"threadId":x[0][0],"turnId":turn["id"],"status":turn.get("status")}
    receipt.write_text(json.dumps(data),encoding="utf8")
    return data

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--codex",required=True,help="Exact installed codex executable")
    p.add_argument("--socket",help="Existing control socket, if explicitly known")
    sp=p.add_subparsers(dest="cmd",required=True)
    a=sp.add_parser("probe"); a.add_argument("--thread",required=True)
    a=sp.add_parser("watch"); a.add_argument("--thread",required=True); a.add_argument("--confirm",action="store_true")
    a.add_argument("--until",required=True); a.add_argument("--not-before")
    a.add_argument("--prompt",default="继续刚才因使用限额耗尽而中断的工作，从已保存的进度接着执行。保留原有模型模式、权限及用户要求，完成后报告实际结果。")
    args=p.parse_args(); tid=parse_id(args.thread)
    if args.cmd=="watch" and not args.confirm: raise Stop("Explicit --confirm is required")
    with RPC(args.codex,args.socket) as r: baseline=inspect(r,tid)
    print(json.dumps({"thread":baseline[0],"short":baseline[2],"weekly":baseline[3],"ordinary":baseline[4]},ensure_ascii=False),flush=True)
    if args.cmd=="probe": return
    now=time.time(); until=timestamp(args.until)
    if not now<until<=now+86400: raise Stop("Deadline must be within next 24 hours")
    reset=baseline[2].get("resetsAt")
    if type(reset) is not int: raise Stop("Reset timestamp unavailable")
    start=max(now,reset+180 if baseline[2]["usedPercent"]>=100 else now,timestamp(args.not_before) if args.not_before else now)
    if start>until: raise Stop("No eligible time before deadline")
    receipt=pathlib.Path(os.environ.get("LOCALAPPDATA",str(pathlib.Path.home())))/"CodexAutoResume"/"receipts"/(tid+"-"+parse_id(baseline[0][1])+".json")
    if receipt.exists(): raise Stop("Prior send receipt exists")
    while time.time()<until:
        if time.time()<start: time.sleep(min(60,max(0,start-time.time()))); continue
        try:
            with RPC(args.codex,args.socket) as r: result=send_once(r,baseline,start,receipt,args.prompt)
            if result: print(json.dumps(result),flush=True); return
        except Unknown:
            if receipt.exists(): raise
            print("Connection unavailable before delivery; checking again",flush=True)
        time.sleep(min(60,max(0,until-time.time())))
    print("Deadline reached; no send")
if __name__=="__main__":
    try: main()
    except (Stop,Unknown,KeyError,ValueError,OSError) as e: print("Stopped safely:",e); raise SystemExit(2)
