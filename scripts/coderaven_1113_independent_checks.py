"""Independent probes for CodeRaven 1.1.13. Run from extracted source with PYTHONPATH=. . No external services."""
import tempfile, time, json, hashlib
from pathlib import Path
from coderaven.db.database import Database
from coderaven.repo.snapshot import SnapshotService
from coderaven.repo.index import snapshot_manifest_hash

def emit(name, **kw): print(json.dumps({'check':name,**kw},default=str),flush=True)
def run(name, files, exclusions=('.git','node_modules'), max_size=1000,max_files=100, mutate=None):
    with tempfile.TemporaryDirectory() as td:
        root=Path(td); src=root/'src';src.mkdir();db=Database(root/'db.sqlite')
        try:
            for path, content in files.items():
                p=src/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_bytes(content)
            svc=SnapshotService(db,str(root/'repos'),str(root/'work'),list(exclusions),max_size,max_files,str(root/'cache'))
            rid=db.insert('repositories',dict(name=name,source_type='local',local_path=str(src),created_at=time.time(),updated_at=time.time()))
            sid=svc.create(rid); initial=svc.verify_snapshot_integrity(sid)
            if mutate: mutate(svc,db,sid)
            rows=svc.files(sid,include_excluded=True)
            emit(name,snapshot=sid,initial_integrity=initial,after_integrity=svc.verify_snapshot_integrity(sid),stored_manifest=svc.get(sid)['manifest_hash'],recomputed_manifest=snapshot_manifest_hash([dict(r,excluded=bool(r["excluded"])) for r in rows]),indexed=[r['path'] for r in rows],materialized=sorted(str(p.relative_to(svc.snapshot_dir(sid))) for p in svc.snapshot_dir(sid).rglob('*') if p.is_file()))
        finally: db.close()
def drop_both(svc,db,sid):
    (svc.snapshot_dir(sid)/'b.py').unlink(); db.execute('DELETE FROM files WHERE snapshot_id=? AND path=?',(sid,'b.py'))
def edit_both(svc,db,sid):
    data=b'x=9\n';(svc.snapshot_dir(sid)/'a.py').write_bytes(data);db.execute('UPDATE files SET content_hash=? WHERE snapshot_id=? AND path=?',(hashlib.sha256(data).hexdigest(),sid,'a.py'))
def main():
    run('excluded_git_directory',{'a.py':b'x=1\n','.git/config':b'fixture metadata'})
    run('excluded_dependency_directory',{'a.py':b'x=1\n','node_modules/pkg/index.js':b'const a=1;'})
    run('oversized_source',{'a.py':b'x=1\n','large.py':b'#'*1001})
    run('index_file_limit',{'a.py':b'x=1\n','b.py':b'x=2\n'},max_files=1)
    run('paired_index_and_file_loss',{'a.py':b'x=1\n','b.py':b'x=2\n'},mutate=drop_both)
    run('manifest_hash_not_checked',{'a.py':b'x=1\n'},mutate=edit_both)
    run('large_binary_has_no_hash',{'a.py':b'x=1\n','logo.png':b'1'*1001},mutate=lambda s,d,i:(s.snapshot_dir(i)/'logo.png').write_bytes(b'2'*1001))
if __name__=='__main__':main()

def http_checks():
    """Actual FastAPI lifecycle; fixture only at git transport / model endpoint."""
    import os, subprocess
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    from coderaven.main import create_app
    from coderaven.api.context import get_context
    from coderaven.repo import ingest
    from tests.station_fixture import start_station_fixture
    with tempfile.TemporaryDirectory() as td:
        root=Path(td); cfg=root/'config.yaml'; src=root/'source';src.mkdir()
        (src/'a.py').write_text('x=1\ny=2\n')
        subprocess.run(['git','init','-q',str(src)],check=True)
        subprocess.run(['git','-C',str(src),'add','a.py'],check=True)
        subprocess.run(['git','-C',str(src),'-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-qm','fixture'],check=True)
        server,state,port=start_station_fixture('ollama','partial_coverage')
        cfg.write_text(f'''server:\n  host: "127.0.0.1"\nproviders:\n  - name: fixture\n    type: ollama\n    base_url: http://127.0.0.1:{port}\n    default_model: qwen2.5:7b\n    enabled: true\n    context_length: 32768\n    timeout: 600\n    max_tokens_per_call: 4096\naudit:\n  max_concurrent_jobs: 1\n  max_concurrent_agents: 1\n  response_mode: batch\n  agent_output_max_tokens: 4096\n  daily_token_budget: 0\n''')
        env={'CODERAVEN_CONFIG':str(cfg),'CODERAVEN_DATA_DIR':str(root/'data'),'CODERAVEN_REPOS_DIR':str(root/'repos'),'CODERAVEN_WORK_DIR':str(root/'work'),'CODERAVEN_DATABASE__PATH':str(root/'db.sqlite'),'CODERAVEN_REPORT_DIR':str(root/'reports')}
        real_run=ingest._run_git
        def local_git_transport(args,*a,**kw):
            args=[str(src) if x=='https://fixture.invalid/repo.git' else x for x in args]
            return real_run(args,*a,**kw)
        def launch(client,rid):
            r=client.post('/api/audits',json={'repository_id':rid,'mode':'full_repository','agents':['security_reviewer'],'analyzers':['debug-statements'],'verification':False,'review_profile':'exhaustive_audit'})
            if r.status_code != 200:
                raise RuntimeError(r.text)
            jid=r.json()['job_id']
            for _ in range(300):
                row=client.get(f'/api/audits/{jid}').json()
                if row['status'] in ('completed','failed','cancelled'):break
                time.sleep(.025)
            return jid,row
        try:
            with patch.dict(os.environ,env), TestClient(create_app()) as client:
                with patch.object(ingest,'_run_git',local_git_transport):
                    r=client.post('/api/repositories',json={'name':'real-git-clone','source_type':'git','url':'https://fixture.invalid/repo.git'})
                if r.status_code != 200:
                    raise RuntimeError(r.text)
                jid,row=launch(client,r.json()['repository_id']); ctx=get_context()
                emit('http_git_import_audit',import_status=r.status_code,imported=r.json(),status=row['status'],error=row.get('error'),model_calls=len([a for a in state.requests if a['path']=='/api/chat']),events=ctx.events.replay(jid))
                # Import the same repository as local: local ingestion strips .git.
                r=client.post('/api/repositories',json={'name':'partial-ack','source_type':'local','path':str(src)})
                if r.status_code != 200:
                    raise RuntimeError(r.text)
                jid,row=launch(client,r.json()['repository_id']); ctx=get_context()
                ck=json.loads(ctx.db.query_one('SELECT checkpoint_json FROM jobs WHERE id=?',(jid,))['checkpoint_json'])
                from coderaven.core.jobs import JobManager
                emit('http_partial_ack_recovery',status=row['status'],error=row.get('error'),coverage=[dict(x) for x in ctx.db.query('SELECT file_path,ai_state,role_states_json FROM coverage WHERE job_id=?',(jid,))],agent_runs=[dict(x) for x in ctx.db.query('SELECT agent_role,status,error,calls FROM agent_runs WHERE job_id=?',(jid,))],work=ck.get('stage_data',{}).get('ai_work'),summary=ck.get('stage_data',{}).get('summarize'),remaining=JobManager.remaining_work_items(ck),recover=ctx.job_manager.recover(jid),model_requests=len([a for a in state.requests if a['path']=='/api/chat']))
        finally: server.shutdown(); server.server_close()

if __name__=='__main__':http_checks()

def stage_checks():
    import asyncio
    from coderaven.config import Config
    from coderaven.core.events import EventBus
    from coderaven.core.cache import ResultCache
    from coderaven.ai.manager import ProviderManager
    from coderaven.api.context import AppContext,set_context
    from coderaven.api.routes_audits import CreateAuditRequest,create_audit
    from coderaven.core.jobs import JobManager
    from coderaven.coverage.tracker import CoverageTracker
    from coderaven.core.cancel import CancelToken
    from types import SimpleNamespace
    with tempfile.TemporaryDirectory() as td:
        root=Path(td); db=Database(root/'db.sqlite');src=root/'src';src.mkdir();(src/'a.py').write_text('x=1\n')
        cfg=Config(); cfg.providers=[];bus=EventBus(db);snap=SnapshotService(db,str(root/'repos'),str(root/'work'),['.git'],10000,100,str(root/'cache'))
        rid=db.insert('repositories',dict(name='stage-fixture',source_type='local',local_path=str(src),created_at=time.time(),updated_at=time.time()));sid=snap.create(rid)
        ctx=AppContext(cfg,db,bus,snap,ResultCache(str(root/'cache')));ctx.manager=ProviderManager(cfg,db,bus);ctx.job_manager=JobManager(db,bus,ctx.engine_factory,max_concurrent=1);set_context(ctx)
        r=create_audit(CreateAuditRequest(repository_id=rid,mode='release_qualification',run_tests=False));jid=r['job_id']; persisted=json.loads(db.query_one('SELECT config_json FROM jobs WHERE id=?',(jid,))['config_json']);db.update('jobs',jid,{'snapshot_id':sid})
        calls=[]
        def recording_runner(*a,**kw):calls.append({'snapshot':a[0],'job':a[1]});return []
        ctx.test_runner=SimpleNamespace(run_all=recording_runner)
        ck={'stage_data':{'prepare':{'job_cfg':persisted,'run_tests_hint':True}}}
        asyncio.run(ctx.engine_factory()._stage_tests(jid,ck,CancelToken()))
        emit('release_test_consent_override',explicit_run_tests=False,persisted_run_tests=persisted['run_tests'],runner_calls=calls,stage=ck['stage_data']['tests'])
        cov=CoverageTracker(db);cov.initialize(jid,sid,snap);cov.record_agent_review(jid,'a.py','security_reviewer',True,ranges=[(1,1,True)])
        ck={'stage_data':{'prepare':{'expected_role_work':[{'role':'security_reviewer','paths':['a.py']},{'role':'logic_reviewer','paths':['a.py']}]},'coverage_finalize':cov.summary(jid),'ai_work':{'security_reviewer':{'items':[{'id':'w0','path':'a.py'}],'completed':['w0'],'failed':[],'deferred':[]},'logic_reviewer':{'items':[{'id':'w0','path':'a.py'}],'completed':[],'failed':[],'deferred':[]}},'verification':{'skipped':'disabled by config'}}}
        asyncio.run(ctx.engine_factory()._stage_summarize(jid,ck,CancelToken()))
        emit('pending_mandatory_work_summary',summary=ck['stage_data']['summarize'])
        db.close()
if __name__=='__main__':stage_checks()
