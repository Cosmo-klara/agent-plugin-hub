import pathlib,subprocess,tempfile,re,json
p=pathlib.Path(__file__).resolve().parents[1]
source=p/'assets/index.html'
test=r"""
setTimeout(async()=>{
const results=[];
function check(n,v){results.push([n,!!v]);if(!v)throw Error(n)}
const pause=()=>new Promise(r=>setTimeout(r,30));
try{
check("initial read and two quotas",checked?.session.quotaFailure&&$("check").querySelectorAll(".quota").length===2);
check("schedule eligible only after probe",!$("schedule").disabled);
check("jobs initially two",jobRows.length===2);
$("pick").click();await pause();check("recent picker", $("picker").open&&$("picklist").querySelectorAll(".pick").length===2);
$("pickquery").value="Research";renderPicker();check("picker local filter",$("picklist").querySelectorAll(".pick").length===1);$("pickclose").click();
const original=fixtureJobs.length;await prepare();check("confirmation before schedule",$("confirm").open&&fixtureJobs.length===original);$("reject").click();check("cancel plan no job",fixtureJobs.length===original);
await prepare();$("accept").click();await pause();check("confirmed plan creates one demo job",fixtureJobs.length===original+1&&jobRows.length===original+1);
check("clears checked state",checked===null&&$("schedule").disabled);
await cancel(fixtureJobs[0].id);check("cancel confirmation", $("confirm").open&&fixtureJobs[0].state==="waiting");$("accept").click();await pause();check("cancel only after click",fixtureJobs[0].state==="cancelled");
$("thread").value=fixtureId;await probe();$("thread").value="other";$("thread").dispatchEvent(new Event("input"));check("changed input invalidates check",$("schedule").disabled&&!checked);
applyTheme({theme:"dark"});check("dark follows host",document.documentElement.dataset.theme==="dark");applyTheme({theme:"light"});
}catch(e){results.push(["ERROR "+e.message,false])}
const z=document.createElement("pre");z.id="test-results";z.textContent=JSON.stringify(results);document.body.append(z);
},600);
"""
chrome=pathlib.Path(r'C:\Program Files\Google\Chrome\Application\chrome.exe')
def run(file,opts,tmp):
 profile=pathlib.Path(tmp)/('profile-'+next(tempfile._get_candidate_names()))
 args=[str(chrome),'--headless','--disable-gpu','--no-first-run','--no-default-browser-check','--user-data-dir='+str(profile)]+opts+[file.as_uri()]
 r=subprocess.run(args,capture_output=True,text=True,encoding='utf8',errors='replace',timeout=35)
 if r.returncode:raise RuntimeError(r.stderr[-1500:])
 return r.stdout
with tempfile.TemporaryDirectory(prefix='clara-resume-ui-',ignore_cleanup_errors=True) as tmp:
 tmp=pathlib.Path(tmp)
 text=source.read_text(encoding='utf8')
 # JS parse check before executing the browser.
 js=tmp/'check.js';js.write_text(text.split('<script>',1)[1].split('</script>',1)[0],encoding='utf8')
 subprocess.run(['node','--check',str(js)],check=True)
 t=tmp/'test.html';t.write_text(text.replace('</script>',test+'</script>'),encoding='utf8')
 dom=run(t,['--virtual-time-budget=4000','--dump-dom'],tmp)
 v=json.loads(re.search(r'<pre id="test-results">(.*?)</pre>',dom,re.S).group(1))
 print('UI interactions',len(v),sum(bool(x[1]) for x in v),'passed');print(v);assert all(x[1] for x in v)
 out=p.parents[2]/'codex-auto-resume-mcp-preview'
 out.mkdir(exist_ok=True)
 for name,w,h,extra in [('light.png',1200,900,[]),('dark.png',1200,900,['--force-dark-mode']),('narrow.png',600,920,[])]:
  f=out/name
  run(source,['--force-device-scale-factor=1','--window-size='+str(w)+','+str(h),'--virtual-time-budget=1600','--screenshot='+str(f)]+extra,tmp)
  print(name,f.stat().st_size)
