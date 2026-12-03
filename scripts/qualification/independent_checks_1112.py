"""Independent checks for CodeRaven 1.1.11. Run with source root on PYTHONPATH.
All data disposable; GitHub HTTP boundary simulated, no external writes.
Outputs observations, not developer test results.
"""
import asyncio, tempfile, time, json, os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import httpx
from coderaven.db.database import Database
from coderaven.core.events import EventBus
from coderaven.api.sse import event_stream
from coderaven.github.client import GitHubClient, GitHubError
from coderaven.config import GitHubConfig, Config
from coderaven.repo.snapshot import SnapshotService
from coderaven.repo.retrieval import SourceRetriever
from coderaven.agents.context import ContextBuilder
from coderaven.coverage.tracker import CoverageTracker
from coderaven.api.context import AppContext, set_context
from coderaven.api.routes_repos import delete_repository
from coderaven.audit.engine import AuditEngine
from coderaven.ai.manager import ProviderManager
from coderaven.core.cache import ResultCache

async def main():
  with tempfile.TemporaryDirectory(prefix='cr-independent-') as td:
    root=Path(td); db=Database(root/'db.sqlite'); ev=EventBus(db)
    src=root/'src'; src.mkdir(); (src/'a.py').write_text('def original():\n    return 1\n')
    rid=db.insert('repositories',dict(name='fixture',source_type='local',local_path=str(src),created_at=time.time(),updated_at=time.time()))
    snap=SnapshotService(db,str(root/'repos'),str(root/'work'),['.git'],2_000_000,4000,str(root/'cache'))
    sid=snap.create(rid)
    jid=db.insert('jobs',dict(repo_id=rid,snapshot_id=sid,mode='full_repository',status='running',created_at=time.time()))
    def emit(name, **facts): print(json.dumps(dict(check=name,**facts),default=str),flush=True)
    # Real conditional UPDATE, action lifecycle; intercept network boundary only.
    gh=GitHubClient(db,GitHubConfig(token_env='CR_FIXTURE_TOKEN'))  # noqa: S106 -- environment variable name, not a credential
    sent=[]
    async def fake_request(method,path,**kw):
      sent.append((method,path)); return httpx.Response(201, json={},request=httpx.Request(method,'https://fixture.invalid'))
    with patch.dict(os.environ,{'CR_FIXTURE_TOKEN':'fake-test-only'}),patch.object(gh,'_request',fake_request):
      aid=await gh.preview_action(None,'pr_summary','fixture/repo',{'pull_number':1,'body':'fixture'})
      first=await gh.execute_action(aid,True)
      try: second=await gh.execute_action(aid,True)
      except GitHubError as e: second=str(e)
      emit('github_replay',first=first,second=second,submissions=len(sent))
    # Simulate a paginated 501-file PR; never issue a network request.
    files=[{'filename':f'f{i}.py','status':'modified'} for i in range(501)]
    async def pr_request(method,path,**kw):
      if '/files?' in path:
        n=int(path.split('page=')[-1]); value=files[(n-1)*100:n*100]
      elif '/contents/' in path:
        return httpx.Response(200,text='x=1\n')
      else: value={'head':{'sha':'head'},'base':{'sha':'base'}}
      return httpx.Response(200,json=value)
    with patch.object(gh,'_request',pr_request):
      r=await gh.get_pull_request_head_contents('fixture','repo',1)
      emit('pr_cap',changed_total=r['changed_total'],fetched=r['fetched'],requested=r['requested'],incomplete=r['incomplete'],omitted=len(r.get('omitted',[])))
    # Replay an old paused event followed by a resumed running audit.
    ev.publish(jid,'info','old pause',stage='paused'); ev.publish(jid,'info','resumed work',stage='ai_analysis')
    stream=event_stream(SimpleNamespace(events=ev),jid,0)
    frames=[]
    for _ in range(3):
      try: frames.append(await asyncio.wait_for(anext(stream),1))
      except (asyncio.TimeoutError, StopAsyncIteration): frames.append('<no frame within 1s — stream stayed open>')
      if frames and 'stream-close' in str(frames[-1]): break
    await stream.aclose()
    emit('sse_resumed_replay',frames=[str(f)[:60] for f in frames],
         closed_early=any('stream-close' in str(f) for f in frames[:2]))
    # Coverage should be recoverable after failure and successful whole-file inspection.
    cov=CoverageTracker(db); cov.initialize(jid,sid,snap)
    cov.record_analysis_failed(jid,'a.py','ai','fixture failure'); cov.record_agent_review(jid,'a.py','security_reviewer',True,ranges=[(1,2,True)])
    emit('coverage_recovery',state=dict(db.query_one('SELECT ai_state,role_states_json FROM coverage WHERE job_id=?',(jid,))),role_complete=cov.role_fully_examined(jid,'a.py','security_reviewer'))
    # Audit summary counts partial coverage as complete.
    cfg=Config(); cfg.providers=[]; pm=ProviderManager(cfg,db,ev)
    engine=AuditEngine(db,cfg,ev,snap,pm,ResultCache(str(root/'cache')),None)
    checkpoint={'stage_data':{'coverage_finalize':{'total_files':1,'ai':{'partially_examined':1}}}}
    await engine._stage_summarize(jid,checkpoint,asyncio.Event())
    emit('partial_summary',summary=checkpoint['stage_data']['summarize'])
    # Existing snapshot is corrupted after creation; prepare accepts it.
    (snap.snapshot_dir(sid)/'a.py').write_text('def changed():\n    return 2\n')
    cp={}
    try:
      await engine._stage_prepare(jid,cp,asyncio.Event()); accepted=True
    except Exception as e: accepted=str(e)
    emit('existing_snapshot_prepare',integrity=snap.verify_snapshot_integrity(sid),accepted=accepted)
    # Repro source mutation immediately before symbol extraction: simulate a user edit in the publication window.
    original_extract=snap._extract_graph
    (src/'a.py').write_text('def before():\n    return 1\n')
    def edit_then_extract(sid,source_root,manifest):
      (src/'a.py').write_text('def after():\n    return 2\n')
      return original_extract(sid,source_root,manifest)
    with patch.object(snap,'_extract_graph',edit_then_extract): s2=snap.create(rid)
    emit('graph_provenance',pinned=snap.file_content(s2,'a.py'),symbols=snap.symbols_for_file(s2,'a.py'),integrity=snap.verify_snapshot_integrity(s2))
    # Real retriever and prompt assembler, long multibyte file and small retrieval allowance.
    (src/'a.py').write_text('needle = "'+('é'*25000)+'"\n')
    s3=snap.create(rid); rt=SourceRetriever(db,s3,snap)
    chunk=rt._whole_file_chunk('a.py',1,['fixture']); emit('retrieval_unicode',complete=chunk.complete,returned_chars=len(chunk.content),actual_chars=len(snap.file_content(s3,'a.py')),actual_bytes=len(snap.file_content(s3,'a.py').encode()))
    text=ContextBuilder(snap,cfg.audit).focused_evidence(s3,query='needle',affected={'file_path':'a.py','line_start':1},token_budget=200)
    emit('retrieval_budget',requested=200,prompt_chars=len(text),footer=text[-350:])
    # Actual repository deletion route; FK requires jobs before snapshot deletion.
    set_context(AppContext(config=cfg,db=db,events=ev,snapshots=snap,cache=ResultCache(str(root/'cache'))))
    try: deleted=delete_repository(rid,False)
    except Exception as e: deleted=f'{type(e).__name__}: {e}'
    emit('delete_audited_repository',result=deleted,repo_still_exists=bool(db.query_one('SELECT id FROM repositories WHERE id=?',(rid,))))
    db.close()

if __name__=='__main__': asyncio.run(main())
