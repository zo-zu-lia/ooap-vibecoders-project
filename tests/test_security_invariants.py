"""Security invariants checked against the running Docker deployment and real OIDC."""
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import pytest

from conftest import API, database_check

pytestmark = pytest.mark.integration
WORKSPACE = '00000000-0000-4000-8000-000000000010'
EDITOR = '00000000-0000-4000-8000-000000000002'
FINANCE = '00000000-0000-4000-8000-000000000005'


def test_demo_seed_does_not_restore_removed_membership(accounts):
    result=database_check(f'''
import json
from app.db import connection, seed
with connection() as conn:
    assert conn.execute("SELECT 1 FROM app_metadata WHERE key='local_demo_seed'").fetchone()
    conn.execute("DELETE FROM memberships WHERE workspace_id=%s AND principal_id=%s",('{WORKSPACE}','{EDITOR}'))
    seed(conn)
    remains=conn.execute("SELECT 1 FROM memberships WHERE workspace_id=%s AND principal_id=%s",('{WORKSPACE}','{EDITOR}')).fetchone()
    conn.rollback()
print(json.dumps({{'regranted':bool(remains)}}))
''')
    assert result['regranted'] is False


def test_audit_cannot_be_updated_deleted_or_truncated(accounts):
    result=database_check('''
import json
import psycopg
from app.db import connection
blocked=[]
with connection() as conn:
    row=conn.execute('SELECT id FROM audit_events LIMIT 1').fetchone()
    assert row
    for operation, params in [
        ('UPDATE audit_events SET result=result WHERE id=%s', (row['id'],)),
        ('DELETE FROM audit_events WHERE id=%s', (row['id'],)),
        ('TRUNCATE TABLE audit_events', None),
    ]:
        try:
            with conn.transaction(force_rollback=True):
                conn.execute(operation, params)
        except (psycopg.errors.RaiseException,psycopg.errors.InsufficientPrivilege):
            blocked.append(operation.split()[0])
    conn.rollback()
print(json.dumps({'blocked':blocked}))
''')
    assert result['blocked']==['UPDATE','DELETE','TRUNCATE']


def test_oidc_refresh_and_identity_failure_are_fail_closed(accounts):
    api=API('viewer')
    try:
        cookie=api.client.cookies.get('fileflow_session')
        assert cookie
        # Obtain the hash locally. The plaintext cookie never enters SQL or output.
        import hashlib
        key=hashlib.sha256(cookie.encode()).hexdigest()
        database_check(f'''
from app.db import connection
with connection() as conn:
    conn.execute("UPDATE sessions SET identity_checked_at=now()-interval '10 minutes' WHERE id_hash=%s",('{key}',))
''')
        def identity(_):
            return api.get('/me')['id']

        with ThreadPoolExecutor(max_workers=8) as requests:
            subjects = list(requests.map(identity, range(8)))
        assert subjects == [api.me['id']] * 8, 'Concurrent requests must share a valid Dex refresh'
        database_check(f'''
from app.db import connection
from app.security import cipher
with connection() as conn:
    conn.execute("UPDATE sessions SET identity_checked_at=now()-interval '10 minutes',refresh_token_encrypted=%s WHERE id_hash=%s",
                 (cipher().encrypt(b'nonexistent-refresh-token').decode(),'{key}'))
''')
        error=api.get('/workspaces',expected=401)
        assert error['code']=='UNAUTHENTICATED' and error['retryable'] is False
        assert database_check(f'''
import json
from app.db import connection
with connection() as conn:
    row=conn.execute("SELECT revoked_at IS NOT NULL AND refresh_token_encrypted IS NULL AS revoked FROM sessions WHERE id_hash=%s",('{key}',)).fetchone()
    print(json.dumps(row['revoked']))
''')
        api.get('/me',expected=401)
    finally:
        api.client.close()


def test_session_encrypted_with_previous_key_requires_sign_in():
    import hashlib
    api=API('viewer')
    try:
        key=hashlib.sha256(api.client.cookies.get('fileflow_session').encode()).hexdigest()
        database_check(f'''
from app.db import connection
from cryptography.fernet import Fernet
with connection() as conn:
    conn.execute("UPDATE sessions SET identity_checked_at=now()-interval '10 minutes',refresh_token_encrypted=%s WHERE id_hash=%s",
                 (Fernet(Fernet.generate_key()).encrypt(b'previous-key-token').decode(),'{key}'))
''')
        api.get('/me',expected=401)
        api.get('/workspaces',expected=401)
    finally:
        api.client.close()
    replacement=API('viewer')
    try:
        assert replacement.get('/me')['id']==api.me['id']
    finally:
        replacement.client.close()


def test_share_secret_only_appears_in_encrypted_replay_cache(accounts):
    owner=accounts['owner']
    file_id=owner.upload(name='encrypted-share-'+uuid4().hex+'.txt')['fileId']
    idem=str(uuid4())
    share=owner.post(f'/files/{file_id}/share-links',json={'recipientUserId':FINANCE,'expiresInHours':1},key=idem,expected=201)
    token=share['url'].split('#share=',1)[1]
    # The API returns the secret once and replays it from encrypted storage only.
    result=database_check(f'''
import json
from app.db import connection
with connection() as conn:
    share=conn.execute('SELECT secret_hash FROM share_links WHERE id=%s',('{UUID(share['id'])}',)).fetchone()
    cached=conn.execute('SELECT response,response_encrypted FROM idempotency_records WHERE key=%s',('{UUID(idem)}',)).fetchone()
print(json.dumps({{'hash':share['secret_hash'],'response':cached['response'],'encrypted':bool(cached['response_encrypted'])}}))
''')
    import hashlib
    assert result['hash']==hashlib.sha256(token.encode()).hexdigest()
    assert result['response'] is None and result['encrypted']
    owner.request('DELETE',f'/share-links/{share["id"]}',expected=204)
    owner.post(f'/files/{file_id}/share-links',json={'recipientUserId':FINANCE,'expiresInHours':1},key=idem,expected=409)
