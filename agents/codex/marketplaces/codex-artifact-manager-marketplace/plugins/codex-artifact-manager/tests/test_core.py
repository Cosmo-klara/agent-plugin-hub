import os,pathlib,tempfile,time,unittest,json,sys,subprocess
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]))
import core as c,server as s
class T(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix='artifact-fixture-',dir=pathlib.Path.home()/'Documents',ignore_cleanup_errors=True)
        self.root=pathlib.Path(self.tmp.name);self.tracked=set()
        self.keep=c.KeepStore(self.root/'keep-fixture.sqlite');self.s=s.Service(project_fn=lambda:[],git_fn=lambda r:('git',self.tracked),keep_store=self.keep)
        self.put('previews/iteration-1.png',b'ABCDEF')
        self.put('previews/iteration-2.png',b'ABCDEF')
        self.put('previews/iteration-3.png',b'XXXXXX')
        self.put('tmp/old.log',b'old test log')
        self.put('__pycache__/cached.pyc',b'cache')
        self.put('src/main.py',b'print(1)')
        self.put('results/record.jsonl',b'raw experimental data')
        self.put('deliverables/final.pdf',b'final')
        self.put('outputs/active.pdf',b'active',old=False)
        self.put('previews/git-preview.png',b'written but tracked')
        self.tracked.add(c.git_key('previews/git-preview.png'))
    def tearDown(self):self.tmp.cleanup()
    def put(self,rel,b,old=True):
        p=self.root/rel;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(b)
        if old:os.utime(p,(time.time()-3600,time.time()-3600))
        return p
    def scan(self):return self.s.call('scan_project',{'root':str(self.root)})
    def rows(self,info,category='all'):
        return self.s.call('list_rows',{'scan':info['scan'],'category':category})['rows']
    def pick(self,info,rel):return next(x for x in self.rows(info) if x['rel']==rel)
    def prepare(self,info,*paths):return self.s.call('prepare_isolate',{'scan':info['scan'],'ids':[self.pick(info,x)['id'] for x in paths]})
    def isolate(self,info,rel):
        plan=self.prepare(info,rel);r=self.s.call('confirm_isolate',{'token':plan['token'],'confirmed':True})
        self.assertEqual(len(r['done']),1,r);return r['done'][0]['record']
    def test_candidate_classification(self):
        i=self.scan()
        self.assertEqual(self.pick(i,'previews/iteration-1.png')['category'],'review')
        self.assertEqual(self.pick(i,'__pycache__/cached.pyc')['category'],'cache')
        for p in ['src/main.py','results/record.jsonl','deliverables/final.pdf','outputs/active.pdf','previews/git-preview.png']:
            self.assertEqual(self.pick(i,p)['category'],'protected',p)
        self.assertEqual(i['summary']['protected'],5)
    def test_no_mutation_before_confirmation(self):
        i=self.scan();p=self.prepare(i,'tmp/old.log')
        with self.assertRaises(c.Error):self.s.call('confirm_isolate',{'token':p['token'],'confirmed':False})
        self.assertTrue((self.root/'tmp/old.log').exists());self.assertFalse((self.root/c.QNAME).exists())
    def test_isolate_restore_exact_content(self):
        i=self.scan();id=self.isolate(i,'tmp/old.log');self.assertFalse((self.root/'tmp/old.log').exists())
        self.assertEqual((self.root/c.QNAME/id/'data').read_bytes(),b'old test log')
        p=self.s.call('prepare_restore',{'scan':i['scan'],'ids':[id]});r=self.s.call('confirm_restore',{'token':p['token'],'confirmed':True})
        self.assertEqual(r['done'],[id]);self.assertEqual((self.root/'tmp/old.log').read_bytes(),b'old test log')
    def test_restore_never_overwrites(self):
        i=self.scan();id=self.isolate(i,'tmp/old.log');p=self.s.call('prepare_restore',{'scan':i['scan'],'ids':[id]})
        self.put('tmp/old.log',b'new original');r=self.s.call('confirm_restore',{'token':p['token'],'confirmed':True})
        self.assertFalse(r['done']);self.assertEqual((self.root/'tmp/old.log').read_bytes(),b'new original')
    def test_purge_requires_typed_phrase(self):
        i=self.scan();id=self.isolate(i,'tmp/old.log');p=self.s.call('prepare_purge',{'scan':i['scan'],'ids':[id]})
        with self.assertRaises(c.Error):self.s.call('confirm_purge',{'token':p['token'],'confirmed':True,'phrase':'yes'})
        self.assertTrue((self.root/c.QNAME/id/'data').exists())
        r=self.s.call('confirm_purge',{'token':p['token'],'confirmed':True,'phrase':'永久删除'})
        self.assertEqual(r['done'],[id]);self.assertFalse((self.root/c.QNAME/id/'data').exists());self.assertTrue((self.root/'src/main.py').exists())
    def test_protected_never_selected(self):
        i=self.scan()
        with self.assertRaises(c.Error):self.prepare(i,'src/main.py')
        with self.assertRaises(c.Error):self.prepare(i,'previews/git-preview.png')
    def test_changed_between_prepare_and_confirm(self):
        i=self.scan();p=self.prepare(i,'tmp/old.log');self.put('tmp/old.log',b'changed')
        r=self.s.call('confirm_isolate',{'token':p['token'],'confirmed':True});self.assertEqual(len(r['failed']),1);self.assertTrue((self.root/'tmp/old.log').exists())
    def test_newly_git_tracked_refused(self):
        i=self.scan();p=self.prepare(i,'tmp/old.log');self.tracked.add(c.git_key('tmp/old.log'))
        r=self.s.call('confirm_isolate',{'token':p['token'],'confirmed':True});self.assertEqual(len(r['failed']),1);self.assertTrue((self.root/'tmp/old.log').exists())
    def test_hardlink_protected(self):
        link=self.root/'previews/link.png';os.link(self.root/'previews/iteration-1.png',link);i=self.scan()
        self.assertEqual(self.pick(i,'previews/link.png')['category'],'protected')
    def test_expired_and_reused_token(self):
        i=self.scan();p=self.prepare(i,'tmp/old.log');t=p['token'];self.s.plans[t]=(time.monotonic()-1,self.s.plans[t][1])
        with self.assertRaises(c.Error):self.s.call('confirm_isolate',{'token':t,'confirmed':True})
        p=self.prepare(i,'tmp/old.log');self.s.call('confirm_isolate',{'token':p['token'],'confirmed':True})
        with self.assertRaises(c.Error):self.s.call('confirm_isolate',{'token':p['token'],'confirmed':True})
    def test_duplicates_content_not_same_size(self):
        i=self.scan();r=self.s.call('find_duplicates',{'scan':i['scan']})
        self.assertEqual(r['groups'],1);self.assertEqual(r['matched'],2);self.assertEqual(r['potentialBytes'],6)
        self.assertEqual({x['name'] for x in r['page']['rows']},{'iteration-1.png','iteration-2.png'})
    def test_keep_persists_and_cannot_be_isolated(self):
        i=self.scan();row=self.pick(i,'tmp/old.log')
        plan=self.prepare(i,'tmp/old.log')
        self.s.call('set_keep',{'scan':i['scan'],'ids':[row['id']],'keep':True})
        self.assertTrue(self.pick(i,'tmp/old.log')['kept'])
        r=self.s.call('confirm_isolate',{'token':plan['token'],'confirmed':True})
        self.assertEqual(len(r['failed']),1);self.assertTrue((self.root/'tmp/old.log').exists())
        later=s.Service(project_fn=lambda:[],git_fn=lambda r:('git',self.tracked),keep_store=self.keep);scan=later.call('scan_project',{'root':str(self.root)})
        rows=later.call('list_rows',{'scan':scan['scan'],'category':'kept'})['rows']
        self.assertEqual(len(rows),1);self.assertEqual(rows[0]['rel'],'tmp/old.log')
    def test_unkeep_does_not_unprotect_git(self):
        i=self.scan();row=self.pick(i,'tmp/old.log')
        self.s.call('set_keep',{'scan':i['scan'],'ids':[row['id']],'keep':True})
        self.tracked.add(c.git_key('tmp/old.log'))
        self.s.call('set_keep',{'scan':i['scan'],'ids':[row['id']],'keep':False})
        new=self.pick(i,'tmp/old.log');self.assertFalse(new['kept']);self.assertEqual(new['category'],'protected')
        with self.assertRaises(c.Error):self.prepare(i,'tmp/old.log')
    def test_folder_and_sort_index(self):
        i=self.scan();x=self.s.call('list_rows',{'scan':i['scan'],'folder':'previews','category':'candidates','sort':'size'})
        self.assertEqual(x['total'],3);self.assertTrue(all(r['rel'].startswith('previews/') for r in x['rows']))
        z=self.s.get_scan(i['scan']);first=z['ordered']['size'];self.s.call('list_rows',{'scan':i['scan'],'folder':'tmp','category':'candidates','sort':'size'})
        self.assertIs(first,z['ordered']['size'])
    def test_incremental_duplicate_hash(self):
        from unittest.mock import patch
        i=self.scan()
        with patch.object(c,'MAX_HASH_FILES',2):
            first=self.s.call('find_duplicates',{'scan':i['scan']})
            self.assertEqual(first['hashed'],2);self.assertTrue(first['partial'])
            second=self.s.call('find_duplicates',{'scan':i['scan']})
            self.assertEqual(second['reused'],2);self.assertEqual(second['hashed'],1);self.assertFalse(second['partial'])
            third=self.s.call('find_duplicates',{'scan':i['scan']})
            self.assertEqual(third['hashed'],0);self.assertEqual(third['reused'],3);self.assertEqual(third['bytesReadUpper'],0)
    def test_cached_hash_changes_are_not_claimed(self):
        i=self.scan();self.s.call('find_duplicates',{'scan':i['scan']})
        self.put('previews/iteration-2.png',b'CHANGED')
        r=self.s.call('find_duplicates',{'scan':i['scan']});self.assertEqual(r['groups'],0);self.assertGreaterEqual(r['unverified'],1)
    def test_cached_preview_identity(self):
        i=self.scan();row=self.pick(i,'tmp/old.log')
        a=self.s.call('preview',{'scan':i['scan'],'id':row['id']});b=self.s.call('preview',{'scan':i['scan'],'id':row['id']})
        self.assertEqual(a['text'],b['text']);self.assertEqual(len(self.s.get_scan(i['scan'])['previews']),1)
        self.put('tmp/old.log',b'new')
        with self.assertRaises(c.Error):self.s.call('preview',{'scan':i['scan'],'id':row['id']})
    def test_legacy_resource(self):
        self.assertEqual(s.dispatch("resources/read",{"uri":s.LEGACY_URI},self.s)["contents"][0]["uri"],s.LEGACY_URI)
    def test_scope_and_traversal(self):
        with self.assertRaises(c.Error):c.root_path(str(pathlib.Path.home()))
        with self.assertRaises(c.Error):c.resolve_rel(self.root,'../secret.txt')
        with self.assertRaises(c.Error):self.s.call('prepare_isolate',{'scan':'fake','ids':['bad']})
    def test_scan_limit(self):
        a=s.Service(project_fn=lambda:[],git_fn=lambda r:('none',set()),scan_limit=4).call('scan_project',{'root':str(self.root)})
        self.assertTrue(a['summary']['truncated'])
    def test_journal_conflict(self):
        (self.root/c.QNAME).mkdir();(self.root/c.QNAME/'untouched.txt').write_text('unrelated')
        with self.assertRaises(OSError):c.journal_root(self.root,True)
        self.assertEqual((self.root/c.QNAME/'untouched.txt').read_text(),'unrelated')
    def test_privacy_and_opener(self):
        tools=s.dispatch('tools/list',{},self.s)['tools']
        self.assertEqual(tools[0]['_meta']['openai/ui']['entrypoints'],[{'type':'global'}])
        self.assertTrue(all(t['_meta']['ui']['visibility']==['app'] for t in tools[1:]))
        self.assertTrue(s.dispatch('tools/call',{'name':'open_artifact_manager'},self.s)['_meta']['artifactManager']['ready'])
        r=s.dispatch('tools/call',{'name':'scan_project','arguments':{'root':str(self.root)}},self.s)
        self.assertNotIn(str(self.root),json.dumps(r['content']));self.assertEqual(r['structuredContent'],{'ok':True})
    def test_protected_preview_not_read(self):
        i=self.scan();r=self.s.call('preview',{'scan':i['scan'],'id':self.pick(i,'results/record.jsonl')['id']})
        self.assertEqual(r['kind'],'metadata');self.assertNotIn('text',r)
    def test_nested_repo_skipped(self):
        self.put('nested/.git',b'gitdir: somewhere');self.put('nested/previews/preview.png',b'test')
        i=self.scan();self.assertFalse(any(x['rel'].startswith('nested/') for x in self.rows(i)))
    def test_symlink_skipped_when_available(self):
        try:os.symlink(self.root/'tmp/old.log',self.root/'previews/link-preview.log')
        except OSError:self.skipTest('Windows symlink unavailable')
        i=self.scan();self.assertFalse(any(x['name']=='link-preview.log' for x in self.rows(i)))
if __name__=='__main__':unittest.main()
