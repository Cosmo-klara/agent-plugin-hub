
import json, pathlib, tempfile, unittest, server
ID='01234567-89ab-4cde-8fab-0123456789ab'
OTHER='01234567-89ab-4cde-8fab-0123456789ac'
class Fake:
    active={ID,OTHER}; archived={ID,OTHER}; calls=[]; instances=0; closed=0
    def __init__(self,write=False):self.write=write;Fake.instances+=1
    def __enter__(self):return self
    def __exit__(self,*a):Fake.closed+=1
    def call(self,m,p):
        self.calls.append((m,p))
        if m=='thread/list':
            assert p['currentAccountOnly'] and p['useStateDbOnly']
            ids=self.archived if p['archived'] else self.active-self.archived
            ids=ids.intersection(p.get('includedThreadIds',ids))
            return {'data':[{'id':i,'name':'PRIVATE TITLE','cwd':'TEST','preview':'PRIVATE PROMPT'} for i in ids]}
        if m=='thread/items/list':
            return {'data':[{'item':{'type':'userMessage','content':[{'type':'text','text':'private chosen content'}]}},{'item':{'type':'reasoning','text':'hidden'}},{'item':{'type':'agentMessage','text':'reply'}},{'item':{'type':'commandExecution','text':'sensitive'}}]}
        if m=='thread/unarchive' and self.write:self.archived.remove(p['threadId']);return {}
        raise AssertionError(m)
class T(unittest.TestCase):
    def setUp(self):
        Fake.archived={ID,OTHER};Fake.calls=[];Fake.instances=0;Fake.closed=0;self.tmp=tempfile.TemporaryDirectory();self.s=server.Service(Fake,pathlib.Path(self.tmp.name)/'labels.json')
    def tearDown(self):self.s.close();self.tmp.cleanup()
    def test_entry(self):
        self.assertEqual(self.s.call('open_archive_manager',{}),{'ready':True});self.assertFalse(Fake.calls)
    def test_global_entrypoint_and_fullscreen(self):
        entry=server.dispatch('tools/list',{},self.s)['tools'][0]
        self.assertEqual(entry['_meta']['openai/ui']['entrypoints'],[{'type':'global'}])
        self.assertEqual(entry['inputSchema']['required'],[])
        self.assertTrue(entry['icons'][0]['src'].startswith('data:image/png;base64,'))
        self.assertTrue(self.s.call(entry['name'],{})['ready'])
        self.assertFalse(Fake.calls)
        resource=server.dispatch('resources/read',{'uri':server.URI},self.s)['contents'][0]
        self.assertEqual(resource['_meta']['openai/ui']['preferredDisplayMode'],'fullscreen')
    def test_metadata(self):
        rows=self.s.call('list_archived',{})['rows'];self.assertEqual(len(rows),2);self.assertNotIn('preview',rows[0]);self.assertTrue(Fake.calls[0][1]['archived'])
    def test_preview_filters(self):
        self.assertEqual([x['text'] for x in self.s.call('preview_archived',{'id':ID})['messages']],['private chosen content','reply'])
    def test_requires_archive(self):
        Fake.archived.remove(ID)
        with self.assertRaises(server.ArchiveError):self.s.call('preview_archived',{'id':ID})
        self.assertFalse(any(m=='thread/items/list' for m,p in Fake.calls))
    def test_labels(self):
        self.s.call('set_archive_label',{'id':ID,'label':'note'});self.assertEqual(self.s.labels()[ID],'note')
        self.s.call('set_archive_label',{'id':ID,'label':''});self.assertNotIn(ID,self.s.labels());self.assertEqual(Fake.archived,{ID,OTHER})
    def test_restore_requires_confirmation(self):
        tok=self.s.call('prepare_restore',{'id':ID})['token']
        with self.assertRaises(server.ArchiveError):self.s.call('restore_archive',{'id':ID,'token':tok,'confirmed':False})
        self.assertIn(ID,Fake.archived)
        self.assertTrue(self.s.call('restore_archive',{'id':ID,'token':tok,'confirmed':True})['restored'])
        self.assertNotIn(ID,Fake.archived);self.assertIn(OTHER,Fake.archived)
        with self.assertRaises(server.ArchiveError):self.s.call('restore_archive',{'id':ID,'token':tok,'confirmed':True})
    def test_cross_id(self):
        tok=self.s.call('prepare_restore',{'id':ID})['token']
        with self.assertRaises(server.ArchiveError):self.s.call('restore_archive',{'id':OTHER,'token':tok,'confirmed':True})
        self.assertEqual(Fake.archived,{ID,OTHER})
    def test_private_result(self):
        result=server.dispatch('tools/call',{'name':'preview_archived','arguments':{'id':ID}},self.s)
        self.assertIn('private chosen content',json.dumps(result['_meta']));self.assertNotIn('PRIVATE TITLE',json.dumps(result['content']));self.assertNotIn('private chosen content',json.dumps(result['structuredContent']))
    def test_reuse_reader_and_close(self):
        self.s.call('list_archived',{})
        self.s.call('list_archived',{})
        self.s.call('preview_archived',{'id':ID})
        self.assertEqual(Fake.instances,1)
        self.assertEqual(Fake.closed,0)
        self.assertEqual(Fake.calls[0][1]['limit'],100)
        self.s.close()
        self.assertEqual(Fake.closed,1)
        self.s.call('list_archived',{})
        self.assertEqual(Fake.instances,2)
    def test_explicit_refresh_reopens_reader(self):
        self.s.call('list_archived',{})
        self.s.call('list_archived',{'fresh':True})
        self.assertEqual(Fake.instances,2)
        self.assertEqual(Fake.closed,1)
    def test_failed_read_reconnects(self):
        self.s.call('list_archived',{})
        Fake.archived.remove(ID)
        with self.assertRaises(server.ArchiveError):self.s.call('preview_archived',{'id':ID})
        self.assertEqual(Fake.closed,1)
        self.s.call('list_archived',{})
        self.assertEqual(Fake.instances,2)
    def test_resource(self):
        r=server.dispatch('resources/read',{'uri':server.URI},self.s);self.assertEqual(r['contents'][0]['mimeType'],server.MIME);self.assertIn('ui/initialize',r['contents'][0]['text'])
        self.assertEqual(server.TOOLS[0]['_meta']['ui']['resourceUri'],server.URI)
        self.assertTrue(all(t['_meta']['ui']['visibility']==['app'] for t in server.TOOLS[1:]))
if __name__=='__main__':unittest.main()
