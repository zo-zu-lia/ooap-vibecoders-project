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
    assert [m['id'] for m in summary['metrics']]==[f'B{i:02d}' for i in range(1,16)]
    assert admin.get('/analytics',params={'sizeBucket':'le_1_mib'})['metrics'][1]['id']=='B02'
    admin.get('/analytics',params={'role':'EDITOR','ttlBucket':'gt_24h'},expected=400)
    admin.get('/analytics',params={'sizeBucket':'unbounded'},expected=400)
    assert summary['quality']['isSynthetic'] is True
    assert summary['quality']['notes']
    assert summary['period']['timezone']=='Europe/Kyiv'
    assert set(summary['funnels'])=={'upload','sharing'}
    assert all(m['value'] is None or isinstance(m['value'],(int,float)) for m in summary['metrics'])


@pytest.mark.integration
def test_upload_and_share_activity_use_source_workspace(accounts):
    owner, recipient = accounts['owner'], accounts['finance']
    upload = owner.upload()
    file_id = upload['fileId']
    share = owner.post(f'/files/{file_id}/share-links', expected=201,
                       json={'recipientUserId':recipient.me['id'], 'expiresInHours':1})
    try:
        recipient.post('/share-links/resolve', json={'token':share['url'].split('#share=',1)[1]})
        activity = database_check(f"""
import hashlib, hmac, json, time
from app.config import settings
from app.db import connection
with connection(autocommit=True) as conn:
    # Both routes have no file or upload ID in their path. Match their exact
    # request IDs even if the analytics queue drains after share creation.
    audits = conn.execute('''SELECT action, actor_id, request_id FROM audit_events
        WHERE (action='UPLOAD_INITIATED' AND target_id=%s)
           OR (action='SHARE_RESOLVED' AND target_id=%s)''',
        ('{upload['uploadId']}', '{file_id}')).fetchall()
    actions = {{}}
    for row in audits:
        actor = hmac.new(settings.app_secret.encode(), ('analytics:' + str(row['actor_id'])).encode(),
                         hashlib.sha256).hexdigest()
        key = f"activity.authorized:{{actor}}:None:{{row['request_id']}}"
        actions[hashlib.sha256(key.encode()).hexdigest()] = row['action']
    deadline = time.monotonic() + 5
    while True:
        events = conn.execute('''SELECT operation_key, workspace_id, workspace_role_at_event FROM analytics_events
            WHERE event_name='activity.authorized' AND result='SUCCESS'
              AND operation_key = ANY(%s)''', (list(actions),)).fetchall()
        if len(events) == len(actions) or time.monotonic() >= deadline:
            break
        time.sleep(0.1)
    print(json.dumps({{actions[e['operation_key']]: [e['workspace_id'],e['workspace_role_at_event']] for e in events}}, default=str))
""")
        assert activity == {'UPLOAD_INITIATED': [WORKSPACE,'OWNER'], 'SHARE_RESOLVED': [WORKSPACE,'NO_MEMBERSHIP']}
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
    conn.execute("UPDATE upload_sessions SET size_bytes=1048577 WHERE workspace_id=%s AND version_no=1",(wid,))
    conn.execute("UPDATE share_links SET ttl_hours=25 WHERE file_id=%s AND revoked_at IS NOT NULL",(file,))
    result['small']=summarize(conn,started-timedelta(minutes=1),observed_at,wid,size='le_1_mib')['funnels']['upload']
    result['long']=summarize(conn,started-timedelta(minutes=1),observed_at,wid,ttl='gt_24h')['funnels']['sharing']
    result['private']=summarize(conn,started-timedelta(minutes=1),observed_at,wid,ttl='gt_24h',owner=True)['metrics'][7]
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
    assert result['small']['initiated']==10 and result['small']['matureSteps']['linkIssued']==2
    assert result['long']['created']==1 and result['long']['resolved']==0
    assert result['private']['status']=='suppressed' and result['private']['value'] is None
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
    monkeypatch.setattr(core,'workspace_role',Mock(return_value=None))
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
    assert 'fileflow_product_http_requests_total ' in metrics
    assert 'fileflow_clamav_db_timestamp_seconds ' in metrics
    assert 'fileflow_clamav_last_success_timestamp_seconds ' in metrics
    assert 'fileflow_analytics_last_success_timestamp_seconds ' in metrics
    assert 'fileflow_jobs_oldest_unfinished_age_seconds' in metrics
    assert 'fileflow_jobs_failed_total' in metrics
    assert 'fileflow_db_connection_budget' in metrics
    assert '/api/v1/workspaces/{workspaceId}/items' in metrics
    assert WORKSPACE not in metrics
    assert '@fileflow.local' not in metrics
    assert 'X-Amz-Signature' not in metrics


@pytest.mark.integration
def test_retention_calendar_windows_distinct_roles_and_privacy(accounts):
    result=database_check("""
import json
from app.analytics import KYIV,record_event,retention_metrics,summarize
from datetime import datetime,timedelta
from uuid import uuid4
from app.db import connection
with connection() as conn:
    # Completed weeks include a Kyiv daylight saving change. No real user data.
    end=datetime(2026,3,30,12,tzinfo=KYIV)
    midnight=end.replace(hour=0)
    wid,other=uuid4(),uuid4()
    for workspace in (wid,other):
        conn.execute("INSERT INTO workspaces(id,name,quota_bytes) VALUES (%s,%s,100000)",(workspace,str(workspace)))
    people=[uuid4() for _ in range(20)]
    for days,ids in [(30,people),(14,people[:12]),(7,people[6:16]),(1,people[6:16]),(0,people)]:
        for actor in ids:
            record_event(conn,'activity.authorized',actor,wid,operation_id=uuid4(),role='EDITOR' if days==7 else 'VIEWER',
                         occurred_at=midnight-timedelta(days=days))
    for actor in people:
        record_event(conn,'activity.authorized',actor,other,operation_id=uuid4(),role='OWNER',occurred_at=midnight-timedelta(days=20))
    record_event(conn,'search.executed',people[7],wid,operation_id=uuid4(),result_bucket='zero',
                 role='EDITOR',occurred_at=midnight-timedelta(days=7))
    conn.execute("UPDATE app_metadata SET value=%s WHERE key='actor_day_started_at'",(midnight.isoformat(),))
    partial=retention_metrics(conn,wid,end,owner=False)
    conn.execute("UPDATE app_metadata SET value=%s WHERE key='actor_day_started_at'",((midnight-timedelta(days=30)).isoformat(),))
    full=retention_metrics(conn,wid,end,owner=True)
    private=retention_metrics(conn,other,end,owner=True)
    filtered=summarize(conn,midnight-timedelta(days=15),end,wid,role='EDITOR')
    print(json.dumps(dict(full=full,partial=partial,private=private,filtered=filtered['metrics'])))
    conn.rollback()
""")
    wau,ratio,returned=result['full']
    assert (wau['weeklyActive'],wau['monthlyActive'])==(10,20)
    assert ratio['value']==50 and ratio['sampleSize']==20
    assert returned['value']==50 and returned['sampleSize']==12
    assert all(m['value'] is None for m in result['partial'])
    assert result['private'][0]['monthlyActive'] is None
    assert result['filtered'][0]['value']==10 and result['filtered'][9]['value']==100
