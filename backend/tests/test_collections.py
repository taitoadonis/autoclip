"""Collection persistence and membership integration tests (isolated SQLite, no pipeline)."""
import json
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from backend.models.base import Base
from backend.models.project import Project
from backend.models.clip import Clip
from backend.models.collection import Collection, clip_collection
from backend.core.database import get_db
from backend.api.v1 import collections, clips, files, projects
from backend.repositories.collection_repository import CollectionRepository
from backend.services.collection_service import CollectionService
from backend.schemas.collection import CollectionCreate


@pytest.fixture
def db():
    engine = create_engine('sqlite://', connect_args={'check_same_thread': False}, poolclass=StaticPool)
    @event.listens_for(engine, 'connect')
    def foreign_keys(connection, _):
        connection.execute('PRAGMA foreign_keys=ON')
    Base.metadata.create_all(engine)
    with Session(engine, autoflush=False) as session:
        session.add_all([Project(id='p', name='Project'), Project(id='other', name='Other')])
        session.flush()
        for cid, duration, score in [('a', 10, 8), ('b', 20, None), ('c', 30, 4), ('d', 5, None)]:
            session.add(Clip(id=cid, project_id='p', title=cid, duration=duration,
                             start_time=0, end_time=duration, score=score))
        session.add(Clip(id='foreign', project_id='other', title='foreign', duration=7, start_time=0, end_time=7))
        session.commit()
        yield session
    engine.dispose()


@pytest.fixture
def client(db, temp_project_dir, monkeypatch):
    from backend.core import path_utils
    monkeypatch.setattr(path_utils, 'get_project_directory', lambda _: temp_project_dir)
    app = FastAPI()
    app.include_router(collections.router, prefix='/api/v1/collections')
    app.include_router(clips.router, prefix='/api/v1/clips')
    app.include_router(projects.router, prefix='/api/v1/projects')
    app.include_router(files.router, prefix='/api/v1')
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as test_client:
        yield test_client


def create(client, ids=None):
    body = dict(project_id='p', name='Collection', description='Summary', metadata={'collection_type': 'manual'})
    if ids is not None:
        body['clip_ids'] = ids
    response = client.post('/api/v1/collections/', json=body)
    assert response.status_code == 200, response.text
    return response.json()['id']


def invariant(db, cid, expected):
    db.expire_all()
    collection = db.get(Collection, cid)
    rows = db.execute(clip_collection.select().where(clip_collection.c.collection_id == cid)
                      .order_by(clip_collection.c.order_index)).all()
    assert [row.clip_id for row in rows] == expected
    assert [row.order_index for row in rows] == list(range(len(expected)))
    assert collection.clip_ids == collection.collection_metadata['clip_ids'] == expected
    assert collection.clips_count == len(rows) == len(expected)
    assert collection.total_duration == sum(db.get(Clip, clip_id).duration for clip_id in expected)


@pytest.mark.parametrize('ids, expected', [(None, []), ([], []), (['b', 'a', 'b'], ['b', 'a'])])
def test_create_persists(client, db, ids, expected):
    cid = create(client, ids)
    invariant(db, cid, expected)
    response = client.get(f'/api/v1/collections/{cid}').json()
    assert response['clip_ids'] == expected
    assert response['total_clips'] == len(expected)
    assert response['name'] == 'Collection'
    assert response['metadata']['collection_type'] == 'manual'
    assert client.get('/api/v1/collections/', params={'project_id': 'p'}).json()['items'][0]['clip_ids'] == expected


@pytest.mark.parametrize('ids, detail', [(['a', 'missing'], 'Clip not found: missing'),
                                        (['a', 'foreign'], 'another project: foreign')])
def test_create_invalid_atomic(client, db, ids, detail):
    response = client.post('/api/v1/collections/', json=dict(project_id='p', name='bad', clip_ids=ids))
    assert response.status_code == 400
    assert detail in response.json()['detail']
    assert db.query(Collection).count() == 0
    assert db.execute(clip_collection.select()).all() == []


def test_create_rolls_back_writer_failure(db, monkeypatch):
    service = CollectionService(db)
    writer = service.repository.replace_members
    def fail(collection, ids):
        writer(collection, ids)
        raise RuntimeError('forced failure')
    monkeypatch.setattr(service.repository, 'replace_members', fail)
    with pytest.raises(RuntimeError):
        service.create_collection(CollectionCreate(project_id='p', name='bad', clip_ids=['a']))
    assert db.query(Collection).count() == 0
    assert db.execute(clip_collection.select()).all() == []


def test_batch_members(client, db):
    cid = create(client, ['a'])
    path = f'/api/v1/collections/{cid}/clips'
    for ids, expected in [(['c', 'b', 'c', 'a'], ['a', 'c', 'b']), (['c', 'b'], ['a', 'c', 'b']), ([], ['a', 'c', 'b'])]:
        response = client.post(path, json={'clip_ids': ids})
        assert response.status_code == 200, response.text
        assert response.json()['clip_ids'] == expected
        invariant(db, cid, expected)
    for ids, expected in [(['c', 'missing', 'foreign', 'c'], ['a', 'b']), (['c'], ['a', 'b']), ([], ['a', 'b']), (['b', 'a'], [])]:
        response = client.request('DELETE', path, json={'clip_ids': ids})
        assert response.status_code == 200, response.text
        assert response.json()['clip_ids'] == expected
        invariant(db, cid, expected)


@pytest.mark.parametrize('bad, detail', [('missing', 'not found'), ('foreign', 'another project')])
def test_add_rejects_invalid_whole_request(client, db, bad, detail):
    cid = create(client, ['a'])
    response = client.post(f'/api/v1/collections/{cid}/clips', json={'clip_ids': ['b', bad]})
    assert response.status_code == 400
    assert detail in response.json()['detail']
    invariant(db, cid, ['a'])


@pytest.mark.parametrize('order', [['a'], ['a', 'b', 'missing'], ['a', 'a'], ['a', 'foreign'], []])
def test_reorder_requires_permutation(client, db, order):
    cid = create(client, ['a', 'b'])
    response = client.patch(f'/api/v1/collections/{cid}/reorder', json=order)
    assert response.status_code == 400
    assert 'full permutation' in response.json()['detail']
    invariant(db, cid, ['a', 'b'])


def test_reorder_and_update(client, db):
    cid = create(client, ['a', 'b', 'c'])
    response = client.patch(f'/api/v1/collections/{cid}/reorder', json=['c', 'a', 'b'])
    assert response.status_code == 200
    invariant(db, cid, ['c', 'a', 'b'])
    for update, expected in [({'name': 'Renamed'}, ['c', 'a', 'b']),
                              ({'clip_ids': ['b', 'b']}, ['b']),
                              ({'metadata': {'clip_ids': ['d', 'a'], 'note': 'kept'}}, ['d', 'a'])]:
        response = client.put(f'/api/v1/collections/{cid}', json=update)
        assert response.status_code == 200, response.text
        invariant(db, cid, expected)
    response = client.put(f'/api/v1/collections/{cid}', json={'name': 'bad', 'clip_ids': ['missing']})
    assert response.status_code == 400
    assert db.get(Collection, cid).name == 'Renamed'
    invariant(db, cid, ['d', 'a'])
    empty = create(client)
    assert client.patch(f'/api/v1/collections/{empty}/reorder', json=[]).status_code == 200


@pytest.mark.parametrize('ids, count, duration, score, scored', [([], 0, 0, None, 0),
    (['a', 'b', 'c'], 3, 60, 6, 2), (['b', 'd'], 2, 25, None, 0)])
def test_stats(client, ids, count, duration, score, scored):
    cid = create(client, ids)
    expected = dict(total_clips=count, total_duration_seconds=duration, avg_score=score, scored_clips=scored)
    assert client.get(f'/api/v1/collections/{cid}/stats').json() == expected
    collection = client.get(f'/api/v1/collections/{cid}').json()
    assert {key: collection[key] for key in expected} == expected
    listing = client.get('/api/v1/collections/', params={'project_id': 'p'}).json()['items'][0]
    assert {key: listing[key] for key in expected} == expected


def test_reads_ignore_drift_and_reconcile_union(client, db):
    cid = create(client, ['b', 'a'])
    collection = db.get(Collection, cid)
    collection.collection_metadata = {'clip_ids': ['c', 'a', 'c', 'd'], 'custom': 'keep'}
    collection.clips_count = 99
    db.execute(clip_collection.update().where(clip_collection.c.collection_id == cid).values(order_index=9))
    db.commit()
    response = client.get(f'/api/v1/collections/{cid}').json()
    assert response['clip_ids'] == ['a', 'b']  # deterministic tie-break
    assert response['total_clips'] == 2
    assert response['metadata']['clip_ids'] == ['a', 'b']
    expected = ['a', 'b', 'c', 'd']
    for _ in range(2):
        response = client.post(f'/api/v1/collections/{cid}/reconcile')
        assert response.status_code == 200, response.text
        assert response.json()['clip_ids'] == expected
        assert response.json()['metadata']['custom'] == 'keep'
        invariant(db, cid, expected)
    assert CollectionService(db).reconcile(cid).clip_ids == expected


def test_reconcile_cross_project_history_never_drops_silently(client, db):
    cid = create(client, ['a'])
    db.get(Collection, cid).collection_metadata = {'clip_ids': ['foreign', 'b']}
    db.commit()
    response = client.post(f'/api/v1/collections/{cid}/reconcile')
    assert response.status_code == 400
    assert db.get(Collection, cid).collection_metadata['clip_ids'] == ['foreign', 'b']
    assert CollectionRepository(db).get_memberships([cid])[cid] == ['a']


def test_clip_collection_ids_and_batch_query(client, db):
    first = create(client, ['a', 'b'])
    second = create(client, ['a'])
    assert client.get('/api/v1/clips/a').json()['collection_ids'] == sorted([first, second])
    assert client.put('/api/v1/clips/a', json={'title': 'Changed'}).json()['collection_ids'] == sorted([first, second])
    assert client.patch('/api/v1/clips/a/title', json={'title': 'Changed again'}).json()['collection_ids'] == sorted([first, second])
    queries = []
    def capture(_, __, statement, ___, ____, _____):
        if statement.lstrip().upper().startswith('SELECT') and 'clip_collection' in statement:
            queries.append(statement)
    event.listen(db.bind, 'before_cursor_execute', capture)
    try:
        response = client.get('/api/v1/clips/', params={'project_id': 'p', 'size': 100})
        assert response.status_code == 200, response.text
        members = {item['id']: item['collection_ids'] for item in response.json()['items']}
        assert members == {'a': sorted([first, second]), 'b': [first], 'c': [], 'd': []}
        assert len(queries) == 1
    finally:
        event.remove(db.bind, 'before_cursor_execute', capture)


def test_testclient_pagination_parameters(client, mock_db_session):
    service = Mock()
    service.get_collections_paginated.return_value = {'items': [], 'pagination': {
        'page': 2, 'size': 3, 'total': 0, 'pages': 0, 'has_next': False, 'has_prev': True}}
    client.app.dependency_overrides[collections.get_collection_service] = lambda: service
    response = client.get('/api/v1/collections/', params={'page': 2, 'size': 3, 'project_id': 'p'})
    assert response.status_code == 200, response.text
    pagination, filters = service.get_collections_paginated.call_args.args
    assert (pagination.page, pagination.size, filters.project_id) == (2, 3, 'p')
    assert client.get('/api/v1/collections/', params={'page': 0}).status_code == 422
    assert client.post('/api/v1/collections/x/clips', json={}).status_code == 422


def test_crud_export_and_delete_record(client, db, temp_project_dir):
    cid = create(client, ['a'])
    export = temp_project_dir / 'export.mp4'
    export.write_bytes(b'collection video')
    db.get(Collection, cid).export_path = str(export)
    db.commit()
    assert client.get(f'/api/v1/collections/{cid}', params={'include_content': True}).json()['video_path'] == str(export)
    assert client.get(f'/api/v1/files/collections/{cid}/download').content == b'collection video'
    assert client.get(f'/api/v1/files/projects/p/collections/{cid}').content == b'collection video'
    assert client.delete(f'/api/v1/collections/{cid}').status_code == 200
    assert db.execute(clip_collection.select()).all() == []
    assert client.get('/api/v1/clips/a').json()['collection_ids'] == []
    assert client.get(f'/api/v1/collections/{cid}').status_code == 404
    assert cid in json.loads((temp_project_dir / 'deleted_collections.json').read_text())['deleted_collection_ids']


@pytest.mark.parametrize('method, suffix, body', [('POST', '/clips', {'clip_ids': []}),
    ('DELETE', '/clips', {'clip_ids': []}), ('PATCH', '/reorder', []), ('GET', '/stats', None),
    ('POST', '/reconcile', None), ('PUT', '', {'name': 'x'}), ('DELETE', '', None)])
def test_missing_collection_404(client, method, suffix, body):
    assert client.request(method, f'/api/v1/collections/missing{suffix}', json=body).status_code == 404


def test_model_helpers_and_repository_compatibility(db):
    service = CollectionService(db)
    collection = service.create_collection(CollectionCreate(project_id='p', name='Model'))
    collection.add_clip(db.get(Clip, 'a'))
    collection.add_clip(db.get(Clip, 'b'), order_index=0)
    collection.add_clip(db.get(Clip, 'a'))
    db.commit()
    invariant(db, collection.id, ['b', 'a'])
    collection.remove_clip(db.get(Clip, 'b'))
    db.commit()
    invariant(db, collection.id, ['a'])
    assert service.repository.find_by(project_id='p') == [collection]
    assert service.repository.get_by_project('p') == [collection]


def test_sync_membership_and_deleted_skip(client, db, temp_project_dir):
    from backend.services.data_sync_service import DataSyncService
    for index, cid in enumerate(['a', 'b']):
        db.get(Clip, cid).clip_metadata = {'id': index + 1, 'original_id': index + 1}
    db.commit()
    source = temp_project_dir / 'collections_metadata.json'
    source.write_text(json.dumps([{'id': 'original', 'collection_title': 'Synced', 'clip_ids': [2, 1, 2]}]))
    sync = DataSyncService(db)
    assert sync._sync_collections_from_filesystem('p', temp_project_dir) == 1
    collection = db.query(Collection).filter_by(name='Synced').one()
    invariant(db, collection.id, ['b', 'a'])
    assert collection.export_path
    assert sync._sync_collections_from_filesystem('p', temp_project_dir) == 1
    invariant(db, collection.id, ['b', 'a'])
    source.write_text(json.dumps([{'id': 'deleted', 'collection_title': 'Deleted', 'clip_ids': [1]}]))
    (temp_project_dir / 'deleted_collections.json').write_text(json.dumps({'deleted_collection_ids': ['deleted']}))
    assert sync._sync_collections_from_filesystem('p', temp_project_dir) == 0
    assert db.query(Collection).count() == 1
    (temp_project_dir / 'step5_collections.json').write_text(json.dumps([
        {'id': 'secondary', 'collection_title': 'Secondary', 'clip_ids': [1, 2, 1]}]))
    assert sync._sync_collections('p', temp_project_dir) == 1
    secondary = db.query(Collection).filter_by(name='Secondary').one()
    invariant(db, secondary.id, ['a', 'b'])
    # Delete records include filesystem IDs, so explicit sync cannot resurrect a deleted collection.
    source.write_text(json.dumps([{'id': 'original', 'collection_title': 'Synced', 'clip_ids': [2, 1]}]))
    assert client.delete(f'/api/v1/collections/{collection.id}').status_code == 200
    assert sync._sync_collections_from_filesystem('p', temp_project_dir) == 0
    assert db.query(Collection).filter_by(name='Synced').count() == 0


def test_legacy_reorder_and_export_use_table_order(client, db, temp_project_dir, monkeypatch):
    from backend.utils.video_processor import VideoProcessor
    cid = create(client, ['a', 'b'])
    path = f'/api/v1/projects/p/collections/{cid}'
    response = client.patch(f'{path}/reorder', json=['b', 'a'])
    assert response.status_code == 200
    assert response.json()['clip_ids'] == ['b', 'a']
    invariant(db, cid, ['b', 'a'])
    assert client.patch(f'{path}/reorder', json=['a']).status_code == 400
    assert client.patch(f'/api/v1/projects/other/collections/{cid}/reorder', json=['a', 'b']).status_code == 400
    for clip_id in ['a', 'b']:
        video = temp_project_dir / f'{clip_id}.mp4'
        video.write_bytes(b'clip')
        db.get(Clip, clip_id).video_path = str(video)
    db.get(Collection, cid).collection_metadata = {'clip_ids': ['a']}
    db.commit()
    inputs = []
    def export(_, paths, output):
        inputs.extend(video.stem for video in paths)
        output.write_bytes(b'exported')
        return True
    monkeypatch.setattr(VideoProcessor, 'create_collection', export)
    monkeypatch.setattr(VideoProcessor, 'extract_thumbnail', lambda *args, **kwargs: False)
    response = client.post(f'{path}/generate')
    assert response.status_code == 200, response.text
    assert inputs == ['b', 'a']
    assert db.get(Collection, cid).export_path == response.json()['output_path']
    assert client.get(f'/api/v1/files/collections/{cid}/download').content == b'exported'


def test_zero_score_and_metadata_create(client, db):
    db.get(Clip, 'a').score = 0
    db.commit()
    response = client.post('/api/v1/collections/', json={
        'project_id': 'p', 'name': 'Legacy metadata', 'metadata': {'clip_ids': ['a', 'a'], 'extra': 1}})
    assert response.status_code == 200
    data = response.json()
    assert data['avg_score'] == 0
    assert data['scored_clips'] == 1
    assert data['metadata']['extra'] == 1
    invariant(db, data['id'], ['a'])
    response = client.post('/api/v1/collections/', json={
        'project_id': 'p', 'name': 'Explicit', 'clip_ids': [], 'metadata': {'clip_ids': ['a']}})
    assert response.json()['clip_ids'] == []
    response = client.post('/api/v1/collections/', json={
        'project_id': 'p', 'name': 'Bad metadata', 'metadata': {'clip_ids': 'a'}})
    assert response.status_code == 400
    assert 'list of strings' in response.json()['detail']


def test_repository_writes_derive_count_and_preserve_transaction_contract(db):
    repo = CollectionRepository(db)
    collection = repo.create(project_id='p', name='Repository', clips_count=99,
                             collection_metadata={'clip_ids': ['b', 'a', 'b']}, auto_commit=False)
    invariant(db, collection.id, ['b', 'a'])
    repo.update(collection.id, clip_ids=['c'], clips_count=50, auto_commit=False)
    invariant(db, collection.id, ['c'])
    repo.update_collection_clips_count(collection.id, 123)
    invariant(db, collection.id, ['c'])
    assert repo.find_by(project_id='p') == [collection]


def test_collection_list_batches_memberships_and_stats(client, db):
    ids = [create(client, ['a']), create(client, ['b']), create(client)]
    queries = []
    def capture(_, __, statement, ___, ____, _____):
        if statement.lstrip().upper().startswith('SELECT') and 'clip_collection' in statement:
            queries.append(statement)
    event.listen(db.bind, 'before_cursor_execute', capture)
    try:
        response = client.get('/api/v1/collections/', params={'project_id': 'p', 'size': 100})
        assert response.status_code == 200
        assert {item['id'] for item in response.json()['items']} == set(ids)
        assert len(queries) == 2
    finally:
        event.remove(db.bind, 'before_cursor_execute', capture)


def test_concurrent_adds_do_not_lose_members(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    engine = create_engine(f'sqlite:///{tmp_path / "concurrent.db"}')
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Project(id='p', name='Concurrent'))
        session.add_all([Clip(id=cid, project_id='p', title=cid, start_time=0, end_time=10, duration=10)
                         for cid in ['a', 'b']])
        session.commit()
        collection = CollectionService(session).create_collection(CollectionCreate(project_id='p', name='Concurrent'))
        cid = collection.id
    barrier = Barrier(2)
    def add(clip_id):
        with Session(engine, autoflush=False) as session:
            barrier.wait()
            CollectionService(session).change_members(cid, [clip_id], 'add')
    with ThreadPoolExecutor(max_workers=2) as executor:
        list(executor.map(add, ['a', 'b']))
    with Session(engine) as session:
        ids = CollectionRepository(session).get_memberships([cid])[cid]
        assert set(ids) == {'a', 'b'}
        invariant(session, cid, ids)
    engine.dispose()


def test_delete_clip_maintains_all_collections(client, db, temp_project_dir):
    first = create(client, ['a', 'b', 'c'])
    second = create(client, ['c', 'a'])
    db.get(Clip, 'a').clip_metadata = {'id': 1, 'original_id': 'original-a'}
    db.commit()
    assert client.delete('/api/v1/clips/a').status_code == 200
    assert db.get(Clip, 'a') is None
    invariant(db, first, ['b', 'c'])
    invariant(db, second, ['c'])
    assert client.get(f'/api/v1/collections/{first}/stats').json()['total_duration_seconds'] == 50
    for cid in [first, second]:
        assert client.post(f'/api/v1/collections/{cid}/reconcile').status_code == 200
    deleted = json.loads((temp_project_dir / 'deleted_clips.json').read_text())['deleted_clip_ids']
    assert set(deleted) == {'a', '1', 'original-a'}
    assert client.delete('/api/v1/clips/a').status_code == 404


def test_delete_clip_failure_rolls_back_membership(client, db, temp_project_dir, monkeypatch):
    cid = create(client, ['a', 'b'])
    writer = CollectionRepository.replace_members
    def fail(repo, collection, ids, **kwargs):
        writer(repo, collection, ids, **kwargs)
        raise RuntimeError('forced deletion failure')
    monkeypatch.setattr(CollectionRepository, 'replace_members', fail)
    assert client.delete('/api/v1/clips/a').status_code == 400
    assert db.get(Clip, 'a') is not None
    invariant(db, cid, ['a', 'b'])
    assert not (temp_project_dir / 'deleted_clips.json').exists()


def test_reconcile_prunes_deleted_clip_from_legacy_mirror(client, db):
    cid = create(client, ['a', 'b'])
    db.delete(db.get(Clip, 'a'))  # Simulate deletion by the old cascade-only path.
    db.commit()
    assert db.get(Collection, cid).collection_metadata['clip_ids'] == ['a', 'b']
    for _ in range(2):
        response = client.post(f'/api/v1/collections/{cid}/reconcile')
        assert response.status_code == 200, response.text
        invariant(db, cid, ['b'])


@pytest.mark.parametrize('entry', ['_sync_collections_from_filesystem', '_sync_collections'])
@pytest.mark.parametrize('edit', ['remove', 'empty', 'update', 'reorder', 'rename'])
def test_sync_preserves_user_membership(client, db, temp_project_dir, entry, edit):
    from backend.services.data_sync_service import DataSyncService
    for index, clip_id in enumerate(['a', 'b', 'c']):
        db.get(Clip, clip_id).clip_metadata = {'id': index + 1, 'original_id': index + 1}
    db.commit()
    data = [{'id': 'original', 'collection_title': 'Synced', 'clip_ids': [1, 2]}]
    for filename in ['collections_metadata.json', 'step5_collections.json']:
        (temp_project_dir / filename).write_text(json.dumps(data))
    sync = DataSyncService(db)
    assert getattr(sync, entry)('p', temp_project_dir) == 1
    cid = db.query(Collection).filter_by(name='Synced').one().id
    if edit in ['remove', 'empty']:
        removed = ['a'] if edit == 'remove' else ['a', 'b']
        response = client.request('DELETE', f'/api/v1/collections/{cid}/clips', json={'clip_ids': removed})
        expected = ['b'] if edit == 'remove' else []
    elif edit == 'update':
        response = client.put(f'/api/v1/collections/{cid}', json={'clip_ids': ['b']})
        expected = ['b']
    elif edit == 'rename':
        response = client.put(f'/api/v1/collections/{cid}', json={'name': 'User title'})
        expected = ['a', 'b']
    else:
        response = client.patch(f'/api/v1/collections/{cid}/reorder', json=['b', 'a'])
        expected = ['b', 'a']
    assert response.status_code == 200
    # Even a new pipeline member must not overwrite an explicitly edited membership.
    data[0]['clip_ids'] = [1, 2, 3]
    for filename in ['collections_metadata.json', 'step5_collections.json']:
        (temp_project_dir / filename).write_text(json.dumps(data))
    for _ in range(2):
        getattr(sync, entry)('p', temp_project_dir)
        invariant(db, cid, expected)
    assert db.query(Collection).count() == 1
    if edit == 'rename':
        assert db.get(Collection, cid).name == 'User title'
    if entry.endswith('filesystem'):
        assert db.get(Collection, cid).export_path


@pytest.mark.parametrize('entry', ['_sync_collections_from_filesystem', '_sync_collections'])
def test_deleted_collection_skipped_by_both_sync_entries(client, db, temp_project_dir, entry):
    from backend.services.data_sync_service import DataSyncService
    data = [{'id': 7, 'collection_title': 'Synced', 'clip_ids': ['a']}]
    for filename in ['collections_metadata.json', 'step5_collections.json']:
        (temp_project_dir / filename).write_text(json.dumps(data))
    sync = DataSyncService(db)
    assert getattr(sync, entry)('p', temp_project_dir) == 1
    cid = db.query(Collection).filter_by(name='Synced').one().id
    assert client.delete(f'/api/v1/collections/{cid}').status_code == 200
    deleted = json.loads((temp_project_dir / 'deleted_collections.json').read_text())['deleted_collection_ids']
    assert {cid, '7'} <= set(deleted)
    for other_entry in ['_sync_collections_from_filesystem', '_sync_collections']:
        assert getattr(sync, other_entry)('p', temp_project_dir) == 0
    assert db.query(Collection).count() == 0


@pytest.mark.parametrize('entry, filename', [('_sync_clips_from_filesystem', 'clips_metadata.json'),
                                            ('_sync_clips', 'step4_titles.json')])
def test_deleted_clip_skipped_by_both_sync_entries(client, db, temp_project_dir, entry, filename):
    from backend.services.data_sync_service import DataSyncService
    db.get(Clip, 'a').clip_metadata = {'id': 1, 'original_id': 1}
    db.commit()
    assert client.delete('/api/v1/clips/a').status_code == 200
    # Changed title must not bypass the original-ID deletion record.
    (temp_project_dir / filename).write_text(json.dumps([
        {'id': 1, 'generated_title': 'renamed deleted', 'start_time': '00:00:00', 'end_time': '00:00:10'},
        {'id': 9, 'generated_title': 'new clip', 'start_time': '00:00:10', 'end_time': '00:00:20'}]))
    assert getattr(DataSyncService(db), entry)('p', temp_project_dir) == 1
    assert db.query(Clip).filter_by(title='renamed deleted').count() == 0
    assert db.query(Clip).filter_by(title='new clip').count() == 1


def test_cleanup_duplicates_maintains_membership(client, db, temp_project_dir, monkeypatch):
    from backend.core import config
    monkeypatch.setattr(config, 'get_data_directory', lambda: temp_project_dir)
    source_dir = temp_project_dir / 'projects' / 'p' / 'metadata'
    source_dir.mkdir(parents=True)
    (source_dir / 'clips_metadata.json').write_text(json.dumps([{'id': 2}, {'id': 3}, {'id': 4}]))
    for index, clip_id in enumerate(['a', 'b', 'c', 'd']):
        db.get(Clip, clip_id).clip_metadata = {'id': index + 1}
    db.commit()
    cid = create(client, ['a', 'b', 'c'])
    response = client.post('/api/v1/clips/cleanup-duplicates', params={'project_id': 'p'})
    assert response.status_code == 200, response.text
    assert response.json()['deleted_count'] == 1
    assert response.json()['kept_count'] == 3
    invariant(db, cid, ['b', 'c'])
    assert not (temp_project_dir / 'deleted_clips.json').exists()  # Maintenance is not a user tombstone.


def test_sync_extends_only_unedited_imports(db, temp_project_dir, monkeypatch):
    from backend.core import path_utils
    from backend.services.data_sync_service import DataSyncService
    monkeypatch.setattr(path_utils, 'get_project_directory', lambda _: temp_project_dir)
    for index, clip_id in enumerate(['a', 'b', 'c']):
        db.get(Clip, clip_id).clip_metadata = {'id': index + 1}
    db.commit()
    source = temp_project_dir / 'collections_metadata.json'
    data = [{'id': 'original', 'collection_title': 'Synced', 'clip_ids': [1]}]
    source.write_text(json.dumps(data))
    sync = DataSyncService(db)
    assert sync._sync_collections_from_filesystem('p', temp_project_dir) == 1
    collection = db.query(Collection).one()
    service = CollectionService(db)
    service.change_members(collection.id, [], 'add')
    service.change_members(collection.id, ['missing'], 'remove')
    service.reconcile(collection.id)
    assert not collection.collection_metadata.get('membership_edited')
    data[0]['clip_ids'] = [1, 2]
    source.write_text(json.dumps(data))
    assert sync._sync_collections_from_filesystem('p', temp_project_dir) == 1
    invariant(db, collection.id, ['a', 'b'])
    assert not collection.collection_metadata.get('membership_edited')
    # Simulate a persisted removal made by the reviewed pre-marker commit.
    CollectionRepository(db).replace_members(collection, ['b'], user_edit=False)
    db.commit()
    data[0]['clip_ids'] = [1, 2, 3]
    source.write_text(json.dumps(data))
    assert sync._sync_collections_from_filesystem('p', temp_project_dir) == 1
    invariant(db, collection.id, ['b'])
    assert collection.collection_metadata['membership_edited'] is True


def test_resync_remaps_members_atomically_without_reviving_removals(client, db, temp_project_dir, monkeypatch):
    from backend.core import config
    from backend.services.data_sync_service import DataSyncService
    monkeypatch.setattr(config, 'get_data_directory', lambda: temp_project_dir)
    source_dir = temp_project_dir / 'projects' / 'p'
    source_dir.mkdir(parents=True)
    source = [{'id': index + 1, 'generated_title': clip_id, 'start_time': '00:00:00', 'end_time': '00:00:10'}
              for index, clip_id in enumerate(['a', 'b', 'c', 'd', 'new'])]
    for index, clip_id in enumerate(['a', 'b', 'c', 'd']):
        db.get(Clip, clip_id).clip_metadata = {'id': index + 1}
    db.commit()
    (source_dir / 'clips_metadata.json').write_text(json.dumps(source))
    cid = create(client, ['c', 'a', 'b'])
    assert client.request('DELETE', f'/api/v1/collections/{cid}/clips', json={'clip_ids': ['a']}).status_code == 200
    export = temp_project_dir / 'export.mp4'
    export.write_bytes(b'export')
    db.get(Collection, cid).export_path = str(export)
    db.commit()
    response = client.post('/api/v1/clips/resync-project', params={'project_id': 'p'})
    assert response.status_code == 200, response.text
    assert response.json()['deleted_count'] == 4
    assert response.json()['synced_count'] == 5
    new_ids = {clip.title: clip.id for clip in db.query(Clip).filter_by(project_id='p')}
    assert set(new_ids.values()).isdisjoint({'a', 'b', 'c', 'd'})
    invariant(db, cid, [new_ids['c'], new_ids['b']])
    assert client.get(f'/api/v1/files/collections/{cid}/download').content == b'export'
    assert not (temp_project_dir / 'deleted_clips.json').exists()
    data = [{'id': 'original', 'collection_title': 'Collection', 'clip_ids': [1, 2, 3, 4, 5]}]
    for filename in ['collections_metadata.json', 'step5_collections.json']:
        (temp_project_dir / filename).write_text(json.dumps(data))
    sync = DataSyncService(db)
    for entry in ['_sync_collections_from_filesystem', '_sync_collections']:
        getattr(sync, entry)('p', temp_project_dir)
        invariant(db, cid, [new_ids['c'], new_ids['b']])
    assert db.query(Collection).count() == 1


def test_resync_failure_rolls_back_clips_and_collections(client, db, monkeypatch):
    from backend.services.data_sync_service import DataSyncService
    cid = create(client, ['a', 'b'])
    def fail(*args, **kwargs):
        assert kwargs['auto_commit'] is False
        raise RuntimeError('forced sync failure')
    monkeypatch.setattr(DataSyncService, '_sync_clips_from_filesystem', fail)
    response = client.post('/api/v1/clips/resync-project', params={'project_id': 'p'})
    assert response.status_code == 500
    assert db.query(Clip).filter_by(project_id='p').count() == 4
    invariant(db, cid, ['a', 'b'])


@pytest.mark.parametrize('existing_record', [False, True])
def test_delete_commit_failure_restores_tombstones(client, db, temp_project_dir, monkeypatch, existing_record):
    cid = create(client, ['a', 'b'])
    record = temp_project_dir / 'deleted_clips.json'
    if existing_record:
        record.write_text(json.dumps({'deleted_clip_ids': ['older']}))
    previous = record.read_text() if existing_record else None
    def fail():
        raise RuntimeError('forced commit failure')
    monkeypatch.setattr(db, 'commit', fail)
    assert client.delete('/api/v1/clips/a').status_code == 400
    invariant(db, cid, ['a', 'b'])
    assert db.get(Clip, 'a') is not None
    assert (record.read_text() if record.exists() else None) == previous


def test_bulk_clip_delete_preserves_repository_transaction_contract(client, db):
    from backend.repositories.clip_repository import ClipRepository
    cid = create(client, ['c', 'a', 'b'])
    repo = ClipRepository(db)
    assert repo.bulk_delete(['a', 'c', 'a', 'missing'], auto_commit=False) == 2
    invariant(db, cid, ['b'])
    db.rollback()
    invariant(db, cid, ['c', 'a', 'b'])
    assert repo.bulk_delete(['a', 'c', 'a', 'missing']) == 2
    invariant(db, cid, ['b'])
    assert repo.delete('missing') is False


@pytest.mark.parametrize('bad_title', [None, 123])
def test_resync_real_import_error_rolls_back_everything(client, db, temp_project_dir, monkeypatch, bad_title):
    from backend.core import config
    monkeypatch.setattr(config, 'get_data_directory', lambda: temp_project_dir)
    source_dir = temp_project_dir / 'projects' / 'p'
    source_dir.mkdir(parents=True)
    source = [{'id': index + 1, 'generated_title': title,
               'start_time': '00:00:00', 'end_time': '00:00:10'}
              for index, title in enumerate(['valid before', bad_title, 'valid after'])]
    (source_dir / 'clips_metadata.json').write_text(json.dumps(source))
    cid = create(client, ['c', 'a', 'b'])
    export = temp_project_dir / 'export.mp4'
    export.write_bytes(b'unchanged export')
    db.get(Collection, cid).export_path = str(export)
    db.commit()
    response = client.post('/api/v1/clips/resync-project', params={'project_id': 'p'})
    assert response.status_code == 500, response.text
    assert {clip.id for clip in db.query(Clip).filter_by(project_id='p')} == {'a', 'b', 'c', 'd'}
    invariant(db, cid, ['c', 'a', 'b'])
    assert client.get(f'/api/v1/files/collections/{cid}/download').content == b'unchanged export'
    assert not (temp_project_dir / 'deleted_clips.json').exists()


@pytest.mark.parametrize('failure', ['write', 'commit'])
@pytest.mark.parametrize('existing_record', [False, True])
def test_collection_delete_failure_restores_database_and_record(
    client, db, temp_project_dir, monkeypatch, failure, existing_record
):
    import os
    cid = create(client, ['a', 'b'])
    db.get(Collection, cid).collection_metadata = {
        **db.get(Collection, cid).collection_metadata, 'original_id': 7}
    db.commit()
    record = temp_project_dir / 'deleted_collections.json'
    if existing_record:
        record.write_text(json.dumps({'deleted_collection_ids': ['older'], 'custom': 'keep'}))
    previous = record.read_text() if existing_record else None
    def fail(*args, **kwargs):
        raise OSError(f'forced {failure} failure')
    if failure == 'write':
        replace = os.replace
        def fail_record(source, destination):
            if str(destination) == str(record):
                fail()
            return replace(source, destination)
        monkeypatch.setattr(os, 'replace', fail_record)
    else:
        monkeypatch.setattr(db, 'commit', fail)
    response = client.delete(f'/api/v1/collections/{cid}')
    assert response.status_code == 400, response.text
    assert f'forced {failure} failure' in response.json()['detail']
    invariant(db, cid, ['a', 'b'])
    assert (record.read_text() if record.exists() else None) == previous


@pytest.mark.parametrize('failed_clip', [None, 'a', 'b'])
def test_concurrent_clip_deletions_preserve_records_and_failure_recovery(tmp_path, monkeypatch, failed_clip):
    import fcntl
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from backend.core import path_utils
    from backend.services.clip_service import ClipService
    from backend.services.data_sync_service import DataSyncService
    from backend.services import deletion_record_service as records
    monkeypatch.setattr(path_utils, 'get_project_directory', lambda _: tmp_path)
    replace = records._replace_record
    def checked_replace(record, contents):
        with (tmp_path / '.deletion_records.lock').open('a') as probe:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        replace(record, contents)
    monkeypatch.setattr(records, '_replace_record', checked_replace)
    engine = create_engine(f'sqlite:///{tmp_path / "deletions.db"}',
                           connect_args={'check_same_thread': False})
    Base.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Project(id='p', name='Concurrent deletion'))
        session.flush()
        session.add_all([Clip(id=cid, project_id='p', title=cid, start_time=0, end_time=10,
                              duration=10, clip_metadata={'id': f'source-{cid}'}) for cid in ['a', 'b']])
        session.commit()
        cid = CollectionService(session).create_collection(
            CollectionCreate(project_id='p', name='Members', clip_ids=['a', 'b'])).id
    barrier = Barrier(2)
    def delete(clip_id):
        with Session(engine, autoflush=False) as session:
            service = ClipService(session)
            get = service.get
            def together(id):
                clip = get(id)
                barrier.wait(timeout=10)
                return clip
            service.get = together
            commit = session.commit
            def checked_commit():
                # Separate opens also conflict within a process: prove the lock spans commit/restore.
                with (tmp_path / '.deletion_records.lock').open('a') as probe:
                    with pytest.raises(BlockingIOError):
                        fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                if clip_id == failed_clip:
                    raise RuntimeError('forced concurrent commit failure')
                commit()
            session.commit = checked_commit
            app = FastAPI()
            app.include_router(clips.router, prefix='/api/v1/clips')
            app.dependency_overrides[clips.get_clip_service] = lambda: service
            with TestClient(app) as api:
                return api.delete(f'/api/v1/clips/{clip_id}').status_code
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            statuses = dict(zip(['a', 'b'], executor.map(delete, ['a', 'b'])))
        assert statuses == {clip: 400 if clip == failed_clip else 200 for clip in ['a', 'b']}
        succeeded = {clip for clip in ['a', 'b'] if clip != failed_clip}
        deleted = json.loads((tmp_path / 'deleted_clips.json').read_text())['deleted_clip_ids']
        assert set(deleted) == succeeded | {f'source-{clip}' for clip in succeeded}
        assert list(tmp_path.glob('.deleted_clips.json.*')) == []
        with Session(engine, autoflush=False) as session:
            remaining = [failed_clip] if failed_clip else []
            invariant(session, cid, remaining)
            (tmp_path / 'clips_metadata.json').write_text(json.dumps([
                {'id': f'source-{clip}', 'generated_title': clip,
                 'start_time': '00:00:00', 'end_time': '00:00:10'} for clip in ['a', 'b']]))
            assert DataSyncService(session)._sync_clips_from_filesystem('p', tmp_path) == 0
            assert {clip.id for clip in session.query(Clip)} == set(remaining)
            invariant(session, cid, remaining)
    finally:
        engine.dispose()


@pytest.mark.parametrize('kind', ['clip', 'collection'])
@pytest.mark.parametrize('failure', ['temporary_write', 'publish', 'directory_sync'])
def test_deletion_record_io_failure_rolls_back(client, db, temp_project_dir, monkeypatch, kind, failure):
    from backend.services import deletion_record_service as records
    cid = create(client, ['a', 'b'])
    record = temp_project_dir / f'deleted_{kind}s.json'
    previous = json.dumps({f'deleted_{kind}_ids': ['older']})
    record.write_text(previous)
    if failure == 'temporary_write':
        def fail_file(descriptor):
            raise OSError('forced temporary write failure')
        monkeypatch.setattr(records.os, 'fsync', fail_file)
    elif failure == 'publish':
        def fail_publish(*args):
            raise OSError('forced publication failure')
        monkeypatch.setattr(records.os, 'replace', fail_publish)
    else:
        sync = records._sync_directory
        attempts = []
        def fail_once(directory):
            attempts.append(directory)
            if len(attempts) == 1:
                raise OSError('forced directory sync failure')
            sync(directory)
        monkeypatch.setattr(records, '_sync_directory', fail_once)
    path = '/api/v1/clips/a' if kind == 'clip' else f'/api/v1/collections/{cid}'
    response = client.delete(path)
    assert response.status_code == 400, response.text
    invariant(db, cid, ['a', 'b'])
    assert db.get(Clip, 'a') is not None
    assert record.read_text() == previous
    assert list(temp_project_dir.glob(f'.{record.name}.*')) == []


def test_ordinary_sync_still_skips_invalid_individual_import(db, temp_project_dir, monkeypatch):
    from backend.core import path_utils
    from backend.services.data_sync_service import DataSyncService
    monkeypatch.setattr(path_utils, 'get_project_directory', lambda _: temp_project_dir)
    (temp_project_dir / 'clips_metadata.json').write_text(json.dumps([
        {'id': 1, 'generated_title': None}, {'id': 2, 'generated_title': 'new valid'}]))
    assert DataSyncService(db)._sync_clips_from_filesystem('p', temp_project_dir) == 1
    assert db.query(Clip).filter_by(title='new valid').count() == 1


@pytest.mark.parametrize('contents', ['{invalid JSON', '{"unexpected": "format"}',
                                       'null', '{}', '{"clips": {}}', '{"clips": null}'])
def test_resync_invalid_source_rolls_back(client, db, temp_project_dir, monkeypatch, contents):
    from backend.core import config
    monkeypatch.setattr(config, 'get_data_directory', lambda: temp_project_dir)
    source_dir = temp_project_dir / 'projects' / 'p'
    source_dir.mkdir(parents=True)
    (source_dir / 'clips_metadata.json').write_text(contents)
    cid = create(client, ['a', 'b'])
    export = temp_project_dir / 'export.mp4'
    export.write_bytes(b'unchanged export')
    db.get(Collection, cid).export_path = str(export)
    db.commit()
    response = client.post('/api/v1/clips/resync-project', params={'project_id': 'p'})
    assert response.status_code == 500, response.text
    invariant(db, cid, ['a', 'b'])
    assert {clip.id for clip in db.query(Clip).filter_by(project_id='p')} == {'a', 'b', 'c', 'd'}
    assert db.get(Clip, 'foreign') is not None
    assert client.get(f'/api/v1/files/collections/{cid}/download').content == b'unchanged export'


@pytest.mark.parametrize('source', [[], {'clips': []}])
def test_resync_valid_empty_list_replaces_project_with_empty_data(client, db, temp_project_dir, monkeypatch, source):
    from backend.core import config
    monkeypatch.setattr(config, 'get_data_directory', lambda: temp_project_dir)
    source_dir = temp_project_dir / 'projects' / 'p'
    source_dir.mkdir(parents=True)
    (source_dir / 'clips_metadata.json').write_text(json.dumps(source))
    cid = create(client, ['b', 'a'])
    export = temp_project_dir / 'export.mp4'
    export.write_bytes(b'unchanged export')
    db.get(Collection, cid).export_path = str(export)
    db.commit()
    response = client.post('/api/v1/clips/resync-project', params={'project_id': 'p'})
    assert response.status_code == 200, response.text
    assert response.json()['deleted_count'] == 4
    assert response.json()['synced_count'] == 0
    assert db.query(Clip).filter_by(project_id='p').count() == 0
    assert db.get(Clip, 'foreign') is not None
    invariant(db, cid, [])
    assert client.get(f'/api/v1/files/collections/{cid}/download').content == b'unchanged export'
    assert not (temp_project_dir / 'deleted_clips.json').exists()


@pytest.mark.parametrize('source', [None, {}, {'clips': {}}, {'clips': None}, [], {'clips': []}])
def test_ordinary_sync_invalid_structure_or_empty_list_leaves_existing_data(
    client, db, temp_project_dir, source
):
    from backend.services.data_sync_service import DataSyncService
    cid = create(client, ['a', 'b'])
    (temp_project_dir / 'clips_metadata.json').write_text(json.dumps(source))
    assert DataSyncService(db)._sync_clips_from_filesystem('p', temp_project_dir) == 0
    assert {clip.id for clip in db.query(Clip).filter_by(project_id='p')} == {'a', 'b', 'c', 'd'}
    invariant(db, cid, ['a', 'b'])
