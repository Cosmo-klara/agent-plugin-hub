import pathlib,tempfile,unittest,time,uuid,json,sys
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import server as s
import desktop_resume as d
ID='01234567-89ab-4cde-8fab-0123456789ab'
TURN='11234567-89ab-4cde-8fab-0123456789ab'
OTHER='21234567-89ab-4cde-8fab-0123456789ab'
class T(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name);self.now=int(time.time());self.sent=[]
        self.b={'threadId':ID,'turnId':TURN,'title':'PRIVATE TITLE','model':'gpt-6.3-astra','effort':'persistent','cwd':'D:/Projects/Test','turnStatus':'failed','quotaFailure':True,'accountUsage':{'account':'PRIVATE HASH','short':{'usedPercent':100,'resetsAt':self.now+3600},'week':{'usedPercent':44,'resetsAt':self.now+99999},'ordinary':False}}
        def fake_arm(exe,tid,until,earliest,prompt,open_desktop,root,expected_identity):
            self.assertEqual(expected_identity,d.identity(self.b));self.assertEqual(tid,ID);self.assertEqual(root,self.root);self.sent.append(tid)
            j={'jobId':str(uuid.uuid4()),'state':'armed','baseline':self.b,'notBefore':self.now+3780,'deadline':until,'prompt':prompt}
            p=self.root/(ID+'-'+TURN+'.json');p.write_text(json.dumps(j),encoding='utf8');return p,j
        self.s=s.Service(root=self.root,observe=lambda e,t:self.b,arm=fake_arm,find_exe=lambda:'fake.exe',pick=lambda:[{'id':ID,'title':'PRIVATE TITLE','project':'Test'}],clock=lambda:self.now)
    def tearDown(self):self.tmp.cleanup()
    def check(self):return self.s.call('probe_session',{'thread':'codex://threads/'+ID})
    def plan(self):return self.s.call('prepare_schedule',{'check':self.check()['check'],'hours':12})
    def accept(self,x):return self.s.call('confirm_schedule',{'token':x['token'],'threadId':ID,'confirmed':True})
    def test_opener_and_privacy(self):
        a=s.dispatch('tools/list',{},self.s)['tools'];self.assertEqual(a[0]['_meta']['openai/ui']['entrypoints'],[{'type':'global'}]);self.assertTrue(all(t['_meta']['ui']['visibility']==['app'] for t in a[1:]))
        self.assertEqual(self.s.call('open_auto_resume',{}),{'ready':True});self.assertFalse(self.sent)
        p=s.dispatch('tools/call',{'name':'probe_session','arguments':{'thread':ID}},self.s);self.assertIn('PRIVATE TITLE',json.dumps(p['_meta']));self.assertNotIn('PRIVATE TITLE',json.dumps(p['content']));self.assertNotIn('PRIVATE HASH',json.dumps(p));self.assertNotIn('D:/Projects',json.dumps(p))
    def test_requires_confirm_and_bound_session(self):
        x=self.plan()
        with self.assertRaises(s.Error):self.s.call('confirm_schedule',{'token':x['token'],'threadId':ID,'confirmed':False})
        with self.assertRaises(s.Error):self.s.call('confirm_schedule',{'token':x['token'],'threadId':OTHER,'confirmed':True})
        self.assertFalse(self.sent)
    def test_once_and_exact_identity(self):
        x=self.plan();self.assertEqual(x['notBefore'],self.now+3780);self.accept(x);self.assertEqual(len(self.sent),1)
        with self.assertRaises(s.Error):self.accept(x)
    def test_expiry(self):
        x=self.plan();self.now+=100
        with self.assertRaises(s.Error):self.accept(x)
        self.assertFalse(self.sent)
    def test_not_quota_failure(self):
        self.b['quotaFailure']=False
        with self.assertRaises(s.Error):self.plan()
        self.assertFalse(self.sent)
    def test_weekly_limit(self):
        self.b['accountUsage']['week']={'usedPercent':100,'resetsAt':self.now+99999}
        with self.assertRaises(s.Error):self.plan()
        self.assertFalse(self.sent)
    def test_cancel(self):
        j=self.accept(self.plan())['job'];c=self.s.call('prepare_cancel',{'id':j['id']})
        with self.assertRaises(s.Error):self.s.call('confirm_cancel',{'id':j['id'],'token':c['token'],'confirmed':False})
        self.assertFalse(list(self.root.glob('*.cancel')))
        self.s.call('confirm_cancel',{'id':j['id'],'token':c['token'],'confirmed':True});self.assertTrue(self.s.call('list_jobs',{})['jobs'][0]['cancelRequested'])
    def test_cancel_after_send_refused(self):
        j=self.accept(self.plan())['job'];c=self.s.call('prepare_cancel',{'id':j['id']})
        p=next(self.root.glob('*.json'));v=d.read(p);v['state']='queued';d.put(p,v)
        with self.assertRaises(s.Error):self.s.call('confirm_cancel',{'id':j['id'],'token':c['token'],'confirmed':True})
        self.assertFalse(list(self.root.glob('*.cancel')))
    def test_invalid_inputs(self):
        with self.assertRaises(s.Error):self.s.call('probe_session',{'thread':'../../foo'})
        with self.assertRaises(s.Error):self.s.call('prepare_schedule',{'check':self.check()['check'],'hours':True})
        with self.assertRaises(s.Error):self.s.call('prepare_schedule',{'check':self.check()['check'],'hours':12,'prompt':' '})
    def test_job_cache_and_cancel_marker(self):
        j=self.accept(self.plan())['job']
        p=next(self.root.glob('*.json'))
        self.assertEqual(self.s.call('list_jobs',{})['jobs'][0]['state'],'armed')
        from unittest.mock import patch
        with patch.object(d,'read',wraps=d.read) as reader:
            self.s.call('list_jobs',{});self.assertEqual(reader.call_count,0)
            d.cancel_path(p).touch()
            self.assertTrue(self.s.call('list_jobs',{})['jobs'][0]['cancelRequested'])
            self.assertEqual(reader.call_count,0)
            v=d.read(p);v['state']='queued';d.put(p,v)
            self.assertEqual(self.s.call('list_jobs',{})['jobs'][0]['state'],'queued')
            self.assertGreaterEqual(reader.call_count,2)
    def test_legacy_resource_supported(self):
        self.assertEqual(s.dispatch('resources/read',{'uri':s.LEGACY_URI},self.s)['contents'][0]['uri'],s.LEGACY_URI)
    def test_resource(self):
        v=s.dispatch('resources/read',{'uri':s.URI},self.s)['contents'][0];self.assertEqual(v['_meta']['openai/ui']['preferredDisplayMode'],'fullscreen');self.assertIn('ui/initialize',v['text'])
if __name__=='__main__':unittest.main()