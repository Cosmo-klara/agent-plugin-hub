"""Headless browser regression with fictional data only."""
import pathlib,subprocess,tempfile,json,re
p=pathlib.Path(__file__).resolve().parents[1]
source=(p/'assets/index.html').read_text(encoding='utf8')
test=r"""
setTimeout(async()=>{
const results=[];const pause=()=>new Promise(r=>setTimeout(r,50));
function check(n,v){results.push([n,!!v]);if(!v)throw Error(n)}
try{
check("initial demo scan",scanId==="demo-scan"&&rows.length===7);
check("no selection by default",selected.size===0&&$("isolate").disabled);
check("candidate checkboxes enabled after scan",$("list").querySelectorAll("input:not(:disabled)").length===7);
$("folder").value="previews";changeFilter();await pause();check("folder filter",rows.length===2);$("folder").value="";changeFilter();await pause();
check("project names not full paths",$("projects").options[1].text==="Agent-Lab");
$("category").value="protected";changeFilter();await pause();
check("protected files no actions",rows.length===3&&$("list").querySelectorAll("input:disabled").length===3);
$("category").value="candidates";changeFilter();await pause();
const row=rows.find(x=>x.id==="demo-3");await selectDetail(row);
check("text preview",$("detail").innerText.includes("测试完成"));
 await markKeep(true,[row.id]);check("keep removes candidate",!rows.some(x=>x.id===row.id));$("category").value="kept";changeFilter();await pause();check("kept view protected",rows.length===1&&rows[0].kept&&$("list").querySelectorAll("input:disabled").length===1);await selectDetail(rows[0]);check("unkeep available",$("detail").innerText.includes("取消保留标记"));await markKeep(false,[row.id]);$("category").value="candidates";changeFilter();await pause();check("unkeep only restores candidate",rows.some(x=>x.id===row.id));
check("explicit page select",selected.size===0);
await duplicates();check("duplicate grouping",total===2&&rows.every(x=>x.duplicate));
selectRow(rows[0],true);check("selected one duplicate",selected.size===1);
const orig=demoRows.length;await prepare("isolate");check("isolation confirmation",$("confirm").open&&demoRows.length===orig);
$("reject").click();check("cancel no file change",demoRows.length===orig);
await prepare("isolate");$("accept").click();await pause();check("accepted fixture isolation",demoRows.length===orig-1);
switchTab("isolated");await pause();const record=isolated.find(x=>x.id.startsWith("bin-demo-")&&x.id!=="bin-demo-1");selectRow(record,true);await prepare("restore");check("restore confirmation",$("confirm").open);$("accept").click();await pause();check("restored fixture",demoRows.length===orig);
const v=isolated[0];selectRow(v,true);await prepare("purge");check("purge initially disabled",$("accept").disabled);$("phrase").value="永久删除";$("phrase").dispatchEvent(new Event("input"));check("purge typed confirmation",!$("accept").disabled);$("reject").click();check("purge canceled",isolated.length>=1);
$("projects").value="1";$("projects").dispatchEvent(new Event("change"));check("switch clears prior scope",scanId===null&&selected.size===0&&$("isolate").disabled);
theme({theme:"dark"});check("theme follows host",document.documentElement.dataset.theme==="dark");theme({theme:"light"});
}catch(e){results.push(["ERROR "+e.message,false])}
const z=document.createElement("pre");z.id="test-results";z.textContent=JSON.stringify(results);document.body.append(z)
},700);
"""
chrome=r'C:\Program Files\Google\Chrome\Application\chrome.exe'
with tempfile.TemporaryDirectory(prefix='clara-artifact-ui-',ignore_cleanup_errors=True) as tmp:
 t=pathlib.Path(tmp);js=t/'check.js';js.write_text(source.split('<script>',1)[1].split('</script>',1)[0],encoding='utf8');subprocess.run(['node','--check',str(js)],check=True)
 f=t/'test.html';f.write_text(source.replace('</script>',test+'</script>'),encoding='utf8')
 def run(file,options):
  profile=t/('profile-'+next(tempfile._get_candidate_names()))
  r=subprocess.run([chrome,'--headless','--disable-gpu','--no-first-run','--user-data-dir='+str(profile)]+options+[file.as_uri()],capture_output=True,text=True,encoding='utf8',errors='replace',timeout=40)
  if r.returncode:raise RuntimeError(r.stderr[-1000:])
  return r.stdout
 result=run(f,['--virtual-time-budget=4000','--dump-dom'])
 v=json.loads(re.search(r'<pre id="test-results">(.*?)</pre>',result,re.S).group(1));print('UI checks',sum(x[1]for x in v),'/',len(v),v);assert all(x[1] for x in v)
 out=p.parents[2]/'codex-artifact-manager-preview';out.mkdir(exist_ok=True)
 for name,w,h,extra in [('light.png',1360,920,[]),('dark.png',1360,920,['--force-dark-mode']),('narrow.png',650,940,[])]:
  dest=out/name;run(p/'assets/index.html',['--force-device-scale-factor=1','--window-size='+str(w)+','+str(h),'--virtual-time-budget=2000','--screenshot='+str(dest)]+extra);print(dest.name,dest.stat().st_size)
