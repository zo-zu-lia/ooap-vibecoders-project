"""Opt-in local metadata burst. Use --mixed for 50 isolated Dex viewers."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
from statistics import mean
import subprocess
from tempfile import TemporaryDirectory
import threading
import time
from uuid import uuid4

import yaml

from conftest import API, ROOT

WORKSPACE = '00000000-0000-4000-8000-000000000010'
BROWSE = f'/api/v1/workspaces/{WORKSPACE}/items'
SEARCH = f'/api/v1/search?workspaceId={WORKSPACE}&q=metadata'
LOAD_ORIGIN = 'http://localhost:18080'


@contextmanager
def mixed_viewers():
    """Use private volumes and a disposable Dex configuration, even on failure."""
    roles = [f'load{i:02}' for i in range(50)]
    config = yaml.safe_load((ROOT / '.local/dex.yaml').read_text())
    if config['issuer'] != 'http://localhost:8080/dex':
        raise RuntimeError('The mixed run requires the standard local Dex configuration.')
    viewer = next(p for p in config['staticPasswords'] if p['email'] == 'viewer@fileflow.local')
    config['staticPasswords'] = [
        dict(viewer, username=role, email=f'{role}@fileflow.local', userID=str(uuid4()))
        for role in roles
    ]
    config['issuer'] = LOAD_ORIGIN + '/dex'
    config['staticClients'][0]['redirectURIs'] = [LOAD_ORIGIN + '/auth/callback']
    config['storage']['config']['file'] = '/tmp/dex.db'
    with TemporaryDirectory(dir=ROOT / '.local') as directory, ExitStack() as stack:
        dex = Path(directory) / 'dex.yaml'
        dex.write_text(json.dumps(config))
        dex.chmod(0o600)
        override = Path(directory) / 'compose.yaml'
        override.write_text(f"""
services:
  dex:
    user: "{os.getuid()}:{os.getgid()}"
    volumes: !override ["{dex}:/etc/dex/config.yaml:ro"]
  storage:
    ports: !reset []
  api:
    environment:
      DATABASE_URL: postgresql://fileflow_app:${{APP_DB_PASSWORD}}@postgres:5432/fileflow
      S3_ENDPOINT: http://storage:9000
      OIDC_INTERNAL_URL: http://dex:5556/dex
      APP_ORIGIN: {LOAD_ORIGIN}
      OIDC_ISSUER: {LOAD_ORIGIN}/dex
      LOCAL_DEMO: "true"
  migrate:
    environment:
      DATABASE_URL: postgresql://fileflow:${{POSTGRES_PASSWORD}}@postgres:5432/fileflow
      LOCAL_DEMO: "true"
  proxy:
    ports: !override ["127.0.0.1:18080:8080"]
""")
        project = 'fileflow-load-' + uuid4().hex[:12]
        compose = [str(ROOT / 'scripts/compose.sh'), '-p', project, '-f', 'compose.yaml', '-f', str(override)]
        stack.callback(subprocess.run, [*compose, 'down', '-v'], check=True)
        subprocess.run([*compose, 'up', '-d', '--no-build', '--wait', 'proxy'], check=True)
        clients = []
        for role in roles:
            api = API(role, origin=LOAD_ORIGIN)
            stack.callback(api.client.close)
            clients.append(api)
        assert len({api.me['id'] for api in clients}) == 50
        # Only the isolated database receives these memberships and metadata.
        subprocess.run([*compose, 'exec', '-T', 'postgres', 'psql', '-U', 'fileflow',
                        '-d', 'fileflow', '-v', 'ON_ERROR_STOP=1', '-q'], check=True, text=True,
                       input=f"""
INSERT INTO memberships(workspace_id, principal_id, role)
SELECT '{WORKSPACE}', p.id, 'VIEWER' FROM principals p JOIN users u ON p.user_id=u.id
WHERE u.email ~ '^load[0-9]{{2}}@fileflow[.]local$';
INSERT INTO files(id, workspace_id, folder_id, name, normalized_name, created_by)
SELECT gen_random_uuid(), '{WORKSPACE}', f.id, 'metadata-' || n, 'metadata-' || n, u.id
FROM folders f CROSS JOIN users u CROSS JOIN generate_series(1, 25) AS n
WHERE f.workspace_id='{WORKSPACE}' AND f.parent_id IS NULL AND u.email='owner@fileflow.local';
""")
        yield clients


def burst(clients, mixed):
    barrier = threading.Barrier(50)

    def request(i):
        route = SEARCH if mixed and i % 2 else BROWSE
        client = clients[i % len(clients)].client
        barrier.wait(timeout=10)
        started = time.perf_counter()
        response = client.get(route, follow_redirects=False)
        elapsed = (time.perf_counter() - started) * 1000
        if mixed and response.status_code == 200:
            assert len(response.json()['items']) == 25
        return response.status_code, elapsed

    with ThreadPoolExecutor(max_workers=50) as pool:
        results = list(pool.map(request, range(50)))
    times = sorted(duration for _, duration in results)
    report = dict(concurrentRequests=50, accounts=len(clients), browse=25 if mixed else 50,
                  search=25 if mixed else 0, successes=sum(s == 200 for s, _ in results),
                  p95Ms=round(times[47], 2), meanMs=round(mean(times), 2), maxMs=round(times[-1], 2),
                  scope='One local burst through the proxy, excluding sign-in.')
    filename = 'metadata-load-mixed.json' if mixed else 'metadata-load.json'
    (ROOT / '.local' / filename).write_text(json.dumps(report, indent=2))
    print(json.dumps(report), flush=True)
    assert report['successes'] == 50, report
    assert report['p95Ms'] <= 700, report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--mixed', action='store_true', help='25 browse and 25 search requests in a temporary stack')
    if parser.parse_args().mixed:
        with mixed_viewers() as clients:
            burst(clients, mixed=True)
    else:
        with ExitStack() as stack:
            clients = []
            for role in ('editor', 'viewer'):
                api = API(role)
                stack.callback(api.client.close)
                assert api.client.get(BROWSE).status_code == 200
                clients.append(api)
            burst(clients, mixed=False)


if __name__ == '__main__':
    main()
