import pathlib, sys, tempfile, time, unittest
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"scripts"))
import resume
T="01ab0000-1111-7222-8333-444444444444"
F="01ab0000-1111-7222-8333-555555555555"
N="01ab0000-1111-7222-8333-666666666666"
class Fake:
    def __init__(self,**k): self.k=k; self.calls=[]
    def call(self,m,p):
        self.calls.append((m,p)); k=self.k
        if m=="thread/read": return {"thread":{"id":T,"model":k.get("model","gpt-6.3-astra"),"reasoningEffort":k.get("effort","persistent"),"cwd":"D:/test","status":{"type":k.get("status","idle")}}}
        if m=="thread/turns/list":
            assert p["sortDirection"]=="desc"
            return {"data":[{"id":k.get("turn",F),"status":k.get("turn_status","failed"),"error":{"message":k.get("error","usage limit")}}]}
        if m=="account/rateLimits/read": return {"accountId":k.get("account","test"),"ordinaryUsageAllowed":k.get("ordinary",True),"rateLimits":{"primary":{"windowDurationMins":300,"usedPercent":k.get("short",0),"resetsAt":111},"secondary":{"windowDurationMins":10080,"usedPercent":k.get("weekly",45),"resetsAt":222}}}
        if m=="turn/start":
            if k.get("uncertain"): raise resume.Unknown("connection lost")
            return {"turn":{"id":N,"status":"inProgress"}}
        raise AssertionError(m)
class Cases(unittest.TestCase):
    def setUp(self): self.baseline=resume.inspect(Fake(),T)
    def test_same_thread_no_overrides(self):
        with tempfile.TemporaryDirectory() as d:
            r=Fake(); f=pathlib.Path(d)/"r"
            self.assertEqual(resume.send_once(r,self.baseline,0,f,"continue")["turnId"],N)
            self.assertEqual(r.calls[-1][1],{"threadId":T,"input":[{"type":"text","text":"continue"}]})
            with self.assertRaises(resume.Stop): resume.send_once(r,self.baseline,0,f,"continue")
    def test_quota_blocks(self):
        for k in ({"short":100},{"weekly":100},{"ordinary":False}):
            with tempfile.TemporaryDirectory() as d:
                r=Fake(**k); self.assertIsNone(resume.send_once(r,self.baseline,0,pathlib.Path(d)/"r","continue"))
                self.assertNotIn("turn/start",[m for m,_ in r.calls])
    def test_changed_state(self):
        for k in ({"effort":"high"},{"turn":N},{"status":"active"},{"turn_status":"completed"},{"error":"network"},{"account":"other"}):
            with tempfile.TemporaryDirectory() as d:
                r=Fake(**k)
                with self.assertRaises(resume.Stop): resume.send_once(r,self.baseline,0,pathlib.Path(d)/"r","continue")
                self.assertNotIn("turn/start",[m for m,_ in r.calls])
    def test_unknown_no_retry(self):
        with tempfile.TemporaryDirectory() as d:
            f=pathlib.Path(d)/"r"
            with self.assertRaises(resume.Unknown): resume.send_once(Fake(uncertain=True),self.baseline,0,f,"continue")
            with self.assertRaises(resume.Stop): resume.send_once(Fake(),self.baseline,0,f,"continue")
    def test_not_before(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(resume.send_once(Fake(),self.baseline,time.time()+60,pathlib.Path(d)/"r","continue"))
    def test_arbitrary_model_and_mode(self):
        for model,effort in (("gpt-6.2-sol","high"),("gpt-6.3-astra","medium"),("gpt-6.3-astra","persistent"),("gpt-6.1-terra","low")):
            with tempfile.TemporaryDirectory() as d:
                r=Fake(model=model,effort=effort)
                baseline=resume.inspect(r,T)
                self.assertEqual(baseline[0][2:4],(model,effort))
                receipt=resume.send_once(r,baseline,0,pathlib.Path(d)/"r","continue")
                self.assertEqual(receipt["threadId"],T)
                self.assertEqual(set(r.calls[-1][1]),{"threadId","input"})
    def test_model_changed(self):
        with tempfile.TemporaryDirectory() as d:
            r=Fake(model="gpt-6.2-sol")
            with self.assertRaises(resume.Stop):
                resume.send_once(r,self.baseline,0,pathlib.Path(d)/"r","continue")
            self.assertNotIn("turn/start",[m for m,_ in r.calls])
    def test_link(self): self.assertEqual(resume.parse_id("codex://threads/"+T),T)
if __name__=="__main__": unittest.main()
