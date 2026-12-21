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


def test_reconcile_invalid_history_never_drops_silently(client, db):
    cid = create(client, ['a'])
    db.get(Collection, cid).collection_metadata = {'clip_ids': ['missing', 'b']}
    db.commit()
    response = client.post(f'/api/v1/collections/{cid}/reconcile')
    assert response.status_code == 400
    assert db.get(Collection, cid).collection_metadata['clip_ids'] == ['missing', 'b']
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
