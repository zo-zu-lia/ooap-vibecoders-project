"""Mature cohort arithmetic, privacy boundaries, and event deduplication."""
import json
import subprocess
import textwrap
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import pytest

from conftest import ROOT, database_check

WORKSPACE='00000000-0000-4000-8000-000000000010'
FINANCE='00000000-0000-4000-8000-000000000020'


def remote_python(source):
    source = 'from app.db import close_pool\ntry:\n' + textwrap.indent(source, '    ') + '\nfinally:\n    close_pool()\n'
    return subprocess.run([str(ROOT/'scripts/compose.sh'),'exec','-T','api','python','-c',source],
                          text=True,capture_output=True,timeout=30)


@pytest.mark.integration
def test_analytics_access_and_incomplete_observation_windows(accounts):
    owner,viewer,admin=(accounts[r] for r in ('owner','viewer','security'))
    viewer.get('/analytics',params={'workspaceId':WORKSPACE},expected=403)
    owner.get('/analytics',params={'workspaceId':FINANCE},expected=403)
    owner.get('/analytics',expected=403)
    admin.get('/analytics',params={'days':31},expected=400)
    # Compare the same past and current activity without assuming a fresh demo.
    scope={'workspaceId':WORKSPACE}
    participants=admin.get('/analytics',params=scope)['sampleActors']
    scoped=owner.get('/analytics',params=scope)
    assert scoped['privacySuppressed'] == (participants < 5)
    if scoped['privacySuppressed']:
        assert scoped['sampleActors'] is None
        assert all(m['value'] is None and m['status']=='suppressed' for m in scoped['metrics'])
        assert all(f['matureSteps'] is None for f in scoped['funnels'].values())
    summary=admin.get('/analytics',params={'days':7})
    assert [m['id'] for m in summary['metrics']]==[f'B{i:02d}' for i in range(1,13)]
    assert summary['quality']['isSynthetic'] is True
    assert summary['quality']['notes']
    assert summary['period']['timezone']=='Europe/Kyiv'
    assert set(summary['funnels'])=={'upload','sharing'}
    assert all(m['value'] is None or isinstance(m['value'],(int,float)) for m in summary['metrics'])


@pytest.mark.integration
def test_upload_and_share_activity_use_source_workspace(accounts):
    owner, recipient = accounts['owner'], accounts['finance']
    file_id = owner.upload()['fileId']
    share = owner.post(f'/files/{file_id}/share-links', expected=201,
                       json={'recipientUserId':recipient.me['id'], 'expiresInHours':1})
    try:
        recipient.post('/share-links/resolve', json={'token':share['url'].split('#share=',1)[1]})
        counts = database_check(f"""
import json, time
from app.analytics import summarize
from app.db import connection
with connection(autocommit=True) as conn:
    # Isolate the upload from share creation. Both actions use the same owner,
    # so a single distinct-actor count would hide a missing upload event.
    times = conn.execute('''SELECT u.created_at AS started, s.created_at AS shared,
        a.created_at AS resolved FROM upload_sessions u
        JOIN share_links s ON s.file_id=u.file_id
        JOIN audit_events a ON a.target_id=u.file_id AND a.action='SHARE_RESOLVED'
        WHERE s.id=%s''', ('{share['id']}',)).fetchone()
    deadline = time.monotonic() + 5
    while True:
        end = conn.execute('SELECT now() AS t').fetchone()['t']
        def active(start, stop, scope):
            return summarize(conn,start,stop,scope)['metrics'][0]['value']
        counts = [active(times['started'],times['shared'],'{WORKSPACE}'),
                  active(times['resolved'],end,'{WORKSPACE}'),
                  active(times['started'],end,'{FINANCE}')]
        if counts == [1,1,0] or time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    print(json.dumps(counts))
""")
        assert counts == [1, 1, 0]
    finally:
        owner.request('DELETE', f'/share-links/{share["id"]}', expected=204)
        owner.request('DELETE', f'/files/{file_id}', expected=204)


@pytest.mark.integration
def test_mature_synthetic_cohorts_and_replay_deduplication(accounts):
    # Entire fixture rolls back. No fictional storage bytes are published.
    source='''
import json
from datetime import datetime,timedelta,timezone
from uuid import UUID,uuid4
from app.db import connection
from app.analytics import record_event,summarize
from app.security import audit
owner=UUID('00000000-0000-4000-8000-000000000001')
recipient=UUID('00000000-0000-4000-8000-000000000005')
observed_at=datetime.now(timezone.utc)
started=observed_at-timedelta(days=3)
recent=observed_at-timedelta(hours=1)
with connection() as conn:
    wid,folder,file=uuid4(),uuid4(),uuid4()
    conn.execute('INSERT INTO workspaces(id,name,quota_bytes) VALUES (%s,%s,100000)',(wid,'analytics fixture'))
    conn.execute("INSERT INTO folders(id,workspace_id,name,normalized_name) VALUES (%s,%s,'','')",(folder,wid))
    conn.execute("INSERT INTO files(id,workspace_id,folder_id,name,normalized_name,created_by,latest_version_no) VALUES (%s,%s,%s,'fixture','fixture',%s,8)",(file,wid,folder,owner))
    for index in range(11):
        upload,object=uuid4(),uuid4()
        created_at=recent if index==10 else started
        state='READY' if index<6 else 'PROCESSING' if index<8 else 'EXPIRED'
        if index==10:
            state='INITIATED'
        conn.execute("""INSERT INTO upload_sessions(id,workspace_id,folder_id,file_id,actor_id,name,normalized_name,object_key,size_bytes,sha256,
            content_type,part_size_bytes,part_count,state,created_at,expires_at,version_no)
            VALUES (%s,%s,%s,%s,%s,'fixture','fixture',%s,1,%s,'text/plain',8388608,1,%s,%s,%s,%s)""",
            (upload,wid,folder,file,owner,str(upload),'a'*64,state,created_at,created_at+timedelta(days=1),index+1 if index<8 else None))
        if index<8:
            conn.execute('INSERT INTO storage_objects(id,workspace_id,object_key,size_bytes,sha256) VALUES (%s,%s,%s,1,%s)',(object,wid,str(upload),'a'*64))
            conn.execute('INSERT INTO file_versions(file_id,version_no,object_id,scan_status,created_by,created_at,upload_id) VALUES (%s,%s,%s,%s,%s,%s,%s)',
                (file,index+1,object,'CLEAN' if index<6 else 'PENDING_SCAN',owner,started+timedelta(minutes=2),upload))
        if index<6:
            conn.execute("INSERT INTO audit_events(id,actor_id,action,target_id,workspace_id,result,request_id,created_at,effect_key) VALUES (%s,NULL,'SCAN_CLEAN',%s,%s,'SUCCESS',%s,%s,%s)",
                (uuid4(),file,wid,uuid4(),started+timedelta(minutes=3),'scan:'+str(upload)))
        if index<3:
            for retry in range(10):
                record_event(conn,event_name='download.link_issued',actor_id=owner,workspace_id=wid,resource_id=file,
                    version_no=index+1,operation_id='fixture-download-'+str(index),occurred_at=started+timedelta(minutes=4))
    for index in range(6):
        link=uuid4()
        created_at=recent if index==5 else started
        conn.execute('INSERT INTO share_links(id,file_id,recipient_user_id,created_by,secret_hash,created_at,expires_at,revoked_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)',
            (link,file,recipient,owner,str(uuid4()),created_at,created_at+timedelta(hours=24),started+timedelta(hours=2) if index==4 else None))
        if 0<index<4:
            record_event(conn,event_name='share.resolve_attempted',actor_id=recipient,workspace_id=wid,resource_id=link,
                operation_id=uuid4(),occurred_at=started+timedelta(hours=1))
        if index<3 or index==5:
            record_event(conn,event_name='share.resolve_succeeded',actor_id=recipient,workspace_id=wid,resource_id=link,
                operation_id=uuid4(),occurred_at=created_at+timedelta(minutes=30))
    result=summarize(conn,started-timedelta(minutes=1),observed_at,wid)
    result['downloadObservations']=conn.execute("SELECT count(*) AS n FROM analytics_events WHERE workspace_id=%s AND event_name='download.link_issued'",(wid,)).fetchone()['n']
    conn.rollback()
print(json.dumps(result))
'''
    response=remote_python(source)
    assert response.returncode==0,response.stderr
    result=json.loads(response.stdout)
    metrics={m['id']:m for m in result['metrics']}
    assert metrics['B03']['value']==80
    assert metrics['B04']['value']==60
    assert metrics['B09']['value']==60
    assert result['funnels']['upload']==dict(
        initiated=11,committed=8,ready=6,linkIssued=3,mature=10,provisional=1,
        matureSteps=dict(initiated=10,committed=8,ready=6,linkIssued=3),
    )
    assert result['funnels']['sharing']==dict(
        created=6,attempted=5,resolved=4,mature=5,provisional=1,
        matureSteps=dict(created=5,attempted=4,resolved=3),
    )
    assert result['downloadObservations']==3,'Ten replays must count as one issuance event'


def test_share_resolution_events_use_the_expiry_check_time(monkeypatch):
    from app import analytics, core, uploads

    checked_at=datetime.now(timezone.utc)
    workspace_id,share_id,file_id,recipient_id,request_id=(uuid4() for _ in range(5))
    actor=SimpleNamespace(id=recipient_id)
    request=SimpleNamespace(state=SimpleNamespace(request_id=request_id,actor_id=recipient_id),path_params={},scope={})
    conn=Mock()
    conn.execute.return_value.fetchone.side_effect=[
        dict(workspace_id=workspace_id),
        dict(id=share_id,file_id=file_id,recipient_user_id=recipient_id,
             revoked_at=None,expires_at=checked_at+timedelta(milliseconds=1)),
        dict(id=file_id,name='fixture',workspace_id=workspace_id),
    ]
    monkeypatch.setattr(core,'connection',lambda: nullcontext(conn))
    monkeypatch.setattr(core,'lock_workspace',Mock())
    monkeypatch.setattr(core,'now',lambda: checked_at)
    monkeypatch.setattr(core,'audit',Mock())
    monkeypatch.setattr(uploads,'download_for_file',Mock(return_value={}))
    record=Mock()
    enqueue=Mock()
    monkeypatch.setattr(analytics,'record_event',record)
    monkeypatch.setattr(analytics,'enqueue_event',enqueue)

    core.resolve_share(core.ResolveInput(token='share-token-fixture-value'),request,actor)
    analytics.observe_request(request,200)

    assert record.call_args.kwargs['event_name']=='share.resolve_succeeded'
    assert record.call_args.kwargs['occurred_at']==checked_at
    enqueue.assert_called_once_with(
        actor_id=recipient_id,event_name='share.resolve_attempted',workspace_id=workspace_id,
        resource_id=share_id,operation_id=request_id,occurred_at=checked_at,result='SUCCESS',reason_code=None,
    )


@pytest.mark.integration
def test_operational_metrics_keep_labels_bounded(accounts):
    accounts['owner'].get(f'/workspaces/{WORKSPACE}/items')
    result=remote_python("import urllib.request; print(urllib.request.urlopen('http://localhost:8000/metrics').read().decode())")
    assert result.returncode==0,result.stderr
    metrics=result.stdout
    assert 'fileflow_http_requests_total' in metrics
    assert 'fileflow_http_request_duration_seconds_bucket' in metrics
    assert 'le="0.7"' in metrics
    assert 'fileflow_jobs_oldest_unfinished_age_seconds' in metrics
    assert 'fileflow_jobs_failed_total' in metrics
    assert 'fileflow_db_connection_budget' in metrics
    assert '/api/v1/workspaces/{workspaceId}/items' in metrics
    assert WORKSPACE not in metrics
    assert '@fileflow.local' not in metrics
    assert 'X-Amz-Signature' not in metrics
