"""Execute MCP App in an opaque sandboxed iframe using fictional tool results."""
import pathlib,subprocess,tempfile,json,re,base64,time
p=pathlib.Path(__file__).resolve().parents[1]
source=(p/'assets/index.html').read_text(encoding='utf8')
extra=r"""
bridge.then(async()=>{
 const results=[];const pause=()=>new Promise(r=>setTimeout(r,100));
 function check(n,v){results.push([n,!!v]);if(!v)throw Error(n)}
 try{
  await pause();check("real iframe not demo",!demo);check("host theme",document.documentElement.dataset.theme==="dark");check("no automatic scan",scanId===null);
  $("projects").value="0";syncScope();await scanProject();
  check("explicit scan through host",scanId==="host-scan"&&rows.length===1);
  await selectDetail(rows[0]);check("private preview", $("detail").innerText.includes("HOST FIXTURE ONLY"));
  check("no preselected files",selected.size===0);check("selectable candidate",!$("list").querySelector("input").disabled);
  selectRow(rows[0],true);await prepare("isolate");check("explicit private confirmation", $("confirm").open&&$("confirmFiles").innerText.includes("preview.txt"));
  $("reject").click();check("canceled without mutation",!$("confirm").open);
  await markKeep(true,[rows[0].id]);check("host keep removed candidate",rows.length===0);$("category").value="kept";changeFilter();await pause();check("host keep protected row",rows.length===1&&rows[0].kept);await markKeep(false,[rows[0].id]);$("category").value="candidates";changeFilter();await pause();check("host unkeep",rows.length===1&&!rows[0].kept);
 }catch(e){results.push(["ERROR "+e.message,false])}
 window.parent.postMessage({type:"artifact-host-test",results},"*")
}).catch(e=>window.parent.postMessage({type:"artifact-host-test",results:[["init error "+e.message,false]]},"*"));
"""
encoded=base64.b64encode(source.replace('</script>',extra+'</script>').encode()).decode()
parent=r"""<!doctype html><meta charset="utf-8"><iframe id="app" sandbox="allow-scripts" style="width:100%;height:90vh;border:0"></iframe><pre id="result">pending</pre><script>
const child=CHILD_DATA,frame=document.getElementById("app"),seen=[];
let row={id:"host-row",name:"preview.txt",rel:"previews/preview.txt",size:200,modified:Date.now()/1000-86400,category:"review",reason:"HOST review candidate"};
window.addEventListener("message",e=>{if(e.source!==frame.contentWindow)return;const m=e.data;if(m?.type==="artifact-host-test"){document.getElementById("result").textContent=JSON.stringify([...m.results,["host init order",seen[0]==="ui/initialize"&&seen.indexOf("ui/notifications/initialized")>0],["no confirmed destructive tool",!seen.some(x=>x.startsWith("confirm_"))]]);return}if(m?.jsonrpc!=="2.0")return;seen.push(m.method);
if(m.method==="ui/initialize"){e.source.postMessage({jsonrpc:"2.0",id:m.id,result:{protocolVersion:"2026-01-26",hostInfo:{name:"Mock Codex",version:"1"},hostCapabilities:{},hostContext:{theme:"dark",displayMode:"fullscreen"}}},"*");return}
if(m.method!=="tools/call")return;const n=m.params.name;seen.push(n);let v;
if(n==="list_projects")v={projects:[{root:"D:\\SyntheticProject",name:"Synthetic",sessions:[]}]};else if(n==="scan_project")v={scan:"host-scan",root:"D:\\SyntheticProject",name:"Synthetic",summary:{total:1,review:1,cache:0,protected:0,candidateBytes:200,git:"none",skipped:0,errors:0,truncated:false},page:{rows:[row],total:1,next:null},isolated:[]};else if(n==="set_keep"){row={...row,kept:m.params.arguments.keep,category:m.params.arguments.keep?"protected":"review"};v={changed:1,summary:{total:1,review:row.kept?0:1,cache:0,protected:row.kept?1:0,kept:row.kept?1:0,candidateBytes:row.kept?0:200,folders:[]}}}else if(n==="list_rows"){let c=m.params.arguments.category;const rows=c==="kept"&&row.kept||c==="candidates"&&!row.kept?[row]:[];v={rows,total:rows.length,next:null}}else if(n==="preview")v={row,kind:"text",text:"HOST FIXTURE ONLY"};else if(n==="prepare_isolate")v={token:"mock-token",files:[row],bytes:200};else v={};
e.source.postMessage({jsonrpc:"2.0",id:m.id,result:{structuredContent:{ok:true},content:[{type:"text",text:"OK"}],_meta:{artifactManager:v}}},"*");
});frame.srcdoc=new TextDecoder().decode(Uint8Array.from(atob(child),x=>x.charCodeAt(0)));
</script>""".replace('CHILD_DATA',json.dumps(encoded))

chrome=r'C:\Program Files\Google\Chrome\Application\chrome.exe'
with tempfile.TemporaryDirectory(prefix='clara-artifact-iframe-',ignore_cleanup_errors=True) as tmp:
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
