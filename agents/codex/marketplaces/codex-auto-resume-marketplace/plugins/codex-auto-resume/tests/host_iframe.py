"""Exercise actual app JS through an opaque sandboxed iframe, as a host does."""
import pathlib,subprocess,tempfile,json,re,base64,time
p=pathlib.Path(__file__).resolve().parents[1]
source=(p/'assets/index.html').read_text(encoding='utf8')
extra=r"""
bridge.then(async()=>{
 const results=[];
 function check(name,yes){results.push([name,!!yes]);if(!yes)throw Error(name)}
 const pause=()=>new Promise(r=>setTimeout(r,100));
 try{
  await pause();check("global iframe is not demo",!demo);
  check("host theme negotiated",document.documentElement.dataset.theme==="dark");
  check("private list_jobs rendered",jobRows.length===1&&$("jobs").innerText.includes("HOST TASK"));
  $("pick").click();await pause();check("recent session via host bridge",$("picker").open&&$("picklist").innerText.includes("HOST SESSION"));
  $("picklist").querySelector("button").click();await pause();check("probe from host",checked?.session.title==="HOST SESSION"&&!$("schedule").disabled);
  await prepare();check("confirm modal only after private plan",$("confirm").open&&$("confirmbody").innerText.includes("HOST SESSION"));
  $("reject").click();check("cancel dialog no send",!$("confirm").open);
  $("pick").click();await pause();check("reopen cached picker",$("picker").open&&$("picklist").innerText.includes("HOST SESSION"));$("pickclose").click();
  const previous=checked; $("thread").value="invalid";await probe();check("host errors surfaced",$("status").classList.contains("error")&&checked===null);
 }catch(e){results.push(["ERROR "+e.message,false])}
 window.parent.postMessage({type:"resume-host-test",results},"*");
}).catch(e=>window.parent.postMessage({type:"resume-host-test",results:[["initialization failed "+e.message,false]]},"*"));
"""
child=source.replace('</script>',extra+'</script>')
encoded=base64.b64encode(child.encode()).decode()
parent=r"""<!doctype html><meta charset="utf-8"><iframe id="app" sandbox="allow-scripts" style="width:100%;height:90vh;border:0"></iframe><pre id="result">pending</pre>
<script>
const child=CHILD_DATA;
const frame=document.getElementById("app"),seen=[];
const id="01234567-89ab-4cde-8fab-0123456789ab",now=Date.now()/1000;
const session={id,title:"HOST SESSION",project:"Demo",model:"gpt-6.3-astra",effort:"persistent",quotaFailure:true,turnStatus:"failed",quota:{short:{used:100,reset:now+3600},week:{used:30,reset:now+10000},ordinary:false}};
window.addEventListener("message",e=>{
 if(e.source!==frame.contentWindow)return;
 const m=e.data;if(m?.type==="resume-host-test"){
  const all=[...m.results,["initialize before notification",seen.indexOf("ui/initialize")===0&&seen.indexOf("ui/notifications/initialized")>0],["only requested read and prepare tools",!seen.includes("confirm_schedule")],["recent metadata reused",seen.filter(x=>x==="recent_sessions").length===1]];
  document.getElementById("result").textContent=JSON.stringify(all);return;
 }
 if(m?.jsonrpc!=="2.0")return;
 seen.push(m.method);
 if(m.method==="ui/initialize"){e.source.postMessage({jsonrpc:"2.0",id:m.id,result:{protocolVersion:"2026-01-26",hostInfo:{name:"Mock Codex",version:"1"},hostCapabilities:{},hostContext:{theme:"dark",displayMode:"fullscreen"}}},"*");return}
 if(m.method!=="tools/call")return;
 const n=m.params.name,a=m.params.arguments;seen.push(n);
 let v,error;
 if(n==="list_jobs")v={jobs:[{id:"job-demo",threadId:id,title:"HOST TASK",project:"Demo",model:"gpt-6.3-astra",effort:"persistent",state:"waiting",notBefore:now+3800,deadline:now+43200}]};
 else if(n==="recent_sessions")v={rows:[{id,title:session.title,project:session.project}]};
 else if(n==="probe_session"){if(a.thread!==id)error="Invalid thread target";else v={check:"mock-check",session}}
 else if(n==="prepare_schedule")v={token:"mock",session,notBefore:now+3800,deadline:now+43200,prompt:"continue"};
 else error="Unsupported test action";
 e.source.postMessage({jsonrpc:"2.0",id:m.id,result:error?{isError:true,content:[{type:"text",text:error}]}:{structuredContent:{ok:true},content:[{type:"text",text:"OK"}],_meta:{autoResume:v}}},"*");
});
frame.srcdoc=new TextDecoder().decode(Uint8Array.from(atob(child),x=>x.charCodeAt(0)));
</script>""".replace('CHILD_DATA',json.dumps(encoded))
chrome=r'C:\Program Files\Google\Chrome\Application\chrome.exe'
with tempfile.TemporaryDirectory(prefix='clara-resume-iframe-',ignore_cleanup_errors=True) as tmp:
 t=pathlib.Path(tmp);f=t/'host.html';f.write_text(parent,encoding='utf8')
 proc=subprocess.Popen([chrome,'--headless','--disable-gpu','--no-first-run','--remote-debugging-port=0','--user-data-dir='+str(t/'profile'),f.as_uri()],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
 try:
  portfile=t/'profile'/'DevToolsActivePort'
  for i in range(100):
   if portfile.exists():break
   time.sleep(.1)
  port=portfile.read_text().splitlines()[0]
  js=t/'read.mjs'
  js.write_text('''const port=process.argv[2];let page;for(let i=0;i<50;i++){const tabs=await (await fetch("http://127.0.0.1:"+port+"/json/list")).json();page=tabs.find(t=>t.type==="page"&&t.url.includes("host.html"));if(page)break;await new Promise(r=>setTimeout(r,100))}if(!page)throw Error("No test page");const ws=new WebSocket(page.webSocketDebuggerUrl);await new Promise((r,j)=>{ws.addEventListener("open",r,{once:true});ws.addEventListener("error",j,{once:true})});let id=0;function request(expression){return new Promise((r,j)=>{const n=++id;const listener=e=>{const d=JSON.parse(e.data);if(d.id===n){ws.removeEventListener("message",listener);r(d.result?.result?.value)}};ws.addEventListener("message",listener);ws.send(JSON.stringify({id:n,method:"Runtime.evaluate",params:{expression,returnByValue:true}}))})}let value;for(let i=0;i<80;i++){value=await request("document.getElementById('result')?.textContent");if(value&&value!=="pending")break;await new Promise(r=>setTimeout(r,100))}if(!value||value==="pending"){console.error(await request("JSON.stringify(seen)"));throw Error("No iframe result")}console.log(value);ws.close()''',encoding='utf8')
  r=subprocess.run(['node',str(js),port],capture_output=True,text=True,encoding='utf8',errors='replace',timeout=30)
  if r.returncode:raise RuntimeError(r.stderr[-1500:])
  v=json.loads(r.stdout);print('sandboxed host checks',sum(x[1] for x in v),'/',len(v),v);assert all(x[1] for x in v)
 finally:
  proc.terminate()
  try:proc.wait(5)
  except subprocess.TimeoutExpired:proc.kill();proc.wait()
