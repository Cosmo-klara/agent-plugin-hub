import pathlib,sys,tempfile,time,unittest,subprocess,json
from unittest.mock import patch,MagicMock
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/"scripts"))
import desktop_resume as d
T="01ab0000-1111-7222-8333-444444444444";F="01ab0000-1111-7222-8333-555555555555";N="01ab0000-1111-7222-8333-666666666666"
def base(**changes):
    v={"threadId":T,"turnId":F,"quotaFailure":True,"model":"gpt-6.3-astra","effort":"persistent","cwd":"D:/test","accountUsage":{"account":"hash","ordinary":True,"short":{"usedPercent":100,"resetsAt":2000},"week":{"usedPercent":50,"resetsAt":9000}}}
    v.update(changes);return v
class Tests(unittest.TestCase):
    def test_delay(self):
        self.assertEqual(d.initial_delay(base(),1000,None),2180)
        self.assertEqual(d.initial_delay(base(),1000,3000),3000)
    def test_change_and_quota_guard(self):
        a=base(); b=base()
        self.assertFalse(d.eligible(a,b))
        b["accountUsage"]["short"]["usedPercent"]=0
        self.assertTrue(d.eligible(a,b))
        b["accountUsage"]["week"]["usedPercent"]=100
        self.assertFalse(d.eligible(a,b))
        with self.assertRaises(d.Stop):d.eligible(a,base(effort="high"))
        with self.assertRaises(d.Stop):d.eligible(a,base(turnId=N))
    def test_queue_no_overrides(self):
        def run(cmd,**kw):
            self.assertEqual(cmd,["codex","queue","--thread",T,"--message","test"])
            return subprocess.CompletedProcess(cmd,0,f"Queued message {N} for thread {T}.","")
        self.assertEqual(d.enqueue("codex",T,"test",run),N)
    def test_bad_receipt(self):
        def run(cmd,**kw):return subprocess.CompletedProcess(cmd,0,"Queued something","")
        with self.assertRaises(d.Unknown):d.enqueue("codex",T,"test",run)
    def test_verify_marker_only_in_user(self):
        marker="[Codex Auto Resume:example]"
        class Fake:
            def __init__(self,match):self.match=match
            def call(self,m,p):
                if m=="thread/turns/list":return {"data":[{"id":N,"status":"inProgress","items":[{"type":"agentMessage","text":marker}]},{"id":F,"status":"failed"}]}
                if m=="thread/items/list":return {"data":[{"item":{"type":"userMessage","content":[{"type":"text","text":marker if self.match else "other"}]}}]}
                if m=="thread/read":return {"thread":{"model":"gpt-6.3-astra","reasoningEffort":"persistent"}}
                raise AssertionError(m)
        self.assertIsNone(d.verify_once(Fake(False),T,F,marker))
        self.assertEqual(d.verify_once(Fake(True),T,F,marker)["turnId"],N)
    def test_observer_rejects_model_calls(self):
        self.assertNotIn("turn/start",d.Observer.ALLOWED)
        self.assertNotIn("thread/resume",d.Observer.ALLOWED)
    def test_worker_end_to_end_mock(self):
        with tempfile.TemporaryDirectory() as folder:
            p=pathlib.Path(folder)/"job.json"; a=base();b=base()
            b["accountUsage"]["short"]["usedPercent"]=0
            j={"state":"armed","jobId":"abc","baseline":a,"exe":"codex","notBefore":time.time()-1,"deadline":time.time()+120,"prompt":"continue","openDesktop":False}
            d.put(p,j)
            with patch.object(d,"enqueue",return_value="queue-id") as queued, patch.object(d,"Observer") as read_process, patch.object(d,"verify_once",return_value={"turnId":N,"turnStatus":"inProgress","model":a["model"],"effort":a["effort"]}):
                d.worker(p,observe_fn=lambda *_:b)
                queued.assert_called_once()
                self.assertEqual(d.read(p)["state"],"started")
                self.assertEqual(d.read(p)["turnId"],N)
    def test_worker_cancel_before_enqueue(self):
        with tempfile.TemporaryDirectory() as folder:
            p=pathlib.Path(folder)/"job.json"; a=base()
            d.put(p,{"state":"armed","jobId":"abc","baseline":a,"exe":"codex","notBefore":time.time()-1,"deadline":time.time()+120,"prompt":"continue","openDesktop":False})
            d.cancel_path(p).touch()
            with patch.object(d,"enqueue") as queued:
                d.worker(p,observe_fn=lambda *_:a)
                queued.assert_not_called()
                self.assertEqual(d.read(p)["state"],"cancelled")
    def test_transient_quota_service_read(self):
        class Fail:
            def call(self,*_):raise d.Stop("account rate limit read rejected")
        with self.assertRaises(d.Unknown):d.account(Fail())
    def test_live_order_queue_then_open_link(self):
        with tempfile.TemporaryDirectory() as folder:
            p=pathlib.Path(folder)/"job.json"; a=base();b=base()
            b["accountUsage"]["short"]["usedPercent"]=0
            d.put(p,{"state":"armed","jobId":"abc","baseline":a,"exe":"codex","notBefore":time.time()-1,"deadline":time.time()+120,"prompt":"continue","openDesktop":True})
            events=[]
            def q(*_):events.append("queue");return "queue-id"
            def link(uri):events.append(uri)
            with patch.object(d,"enqueue",side_effect=q),patch.object(d.os,"startfile",side_effect=link,create=True),patch.object(d,"Observer"),patch.object(d,"verify_once",return_value={"turnId":N,"turnStatus":"completed","model":a["model"],"effort":a["effort"]}):
                d.worker(p,observe_fn=lambda *_:b)
            self.assertEqual(events,["queue","codex://threads/"+T])
            self.assertEqual(d.read(p)["state"],"completed")
    def test_marker_not_in_assistant_or_reasoning(self):
        self.assertFalse(d.text_mark({"type":"agentMessage","content":[{"type":"text","text":"m"}]},"m"))
        self.assertFalse(d.text_mark({"type":"reasoning","content":[{"type":"text","text":"m"}]},"m"))
if __name__=="__main__":unittest.main()
