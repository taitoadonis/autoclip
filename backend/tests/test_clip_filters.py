"""Clip listing queries and API contracts, using isolated SQLite fixtures."""

from datetime import datetime, timedelta
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, null
from sqlalchemy.orm import Session

from backend.api.v1.clips import get_clip_service, router
from backend.core.database import get_db
from backend.models import Base, Clip, Project
from backend.models.clip import ClipStatus
from backend.repositories.clip_repository import ClipRepository
from backend.schemas.base import PaginationParams
from backend.schemas.clip import ClipFilter, ClipListResponse
from backend.services.clip_service import ClipService


@pytest.fixture
def clips_db(tmp_path):
    engine = create_engine(
        f"sqlite:///{tmp_path / 'clips.db'}",
        connect_args={"check_same_thread": False}
    )
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add_all([Project(id="project", name="Main"), Project(id="other", name="Other")])
        db.commit()
        yield db
    engine.dispose()


@pytest.fixture
def clip_factory(clips_db):
    def create(clip_id, **overrides):
        data = {
            "id": clip_id,
            "project_id": "project",
            "title": "Quiet clip",
            "description": None,
            "start_time": 0,
            "end_time": 60,
            "duration": 60,
            "score": None,
            "status": ClipStatus.PENDING,
            "tags": [],
            "created_at": datetime(2026, 1, 1),
            "updated_at": datetime(2026, 1, 1)
        }
        data.update(overrides)
        clip = Clip(**data)
        clips_db.add(clip)
        clips_db.commit()
        return clip

    return create


@pytest.fixture
def seeded_clips(clip_factory):
    base = datetime(2026, 1, 1)
    records = [
        clip_factory("a", title="Alpha Launch", description="Introduction", tags=["news", "tech", "tech"], score=8, status=ClipStatus.COMPLETED, start_time=30, duration=40, created_at=base + timedelta(days=3)),
        clip_factory("b", title="Tutorial", description="ALPHA inside the description", tags=["tech"], score=6, status=ClipStatus.COMPLETED, start_time=10, duration=30, created_at=base + timedelta(days=1)),
        clip_factory("c", title="alpha recap", tags=["sports"], score=10, start_time=20, duration=20, created_at=base + timedelta(days=2)),
        clip_factory("d", score=0, status=ClipStatus.FAILED, duration=50),
        clip_factory("e", tags=None, start_time=40, duration=10, created_at=base + timedelta(days=4)),
        clip_factory("f", title="100%_Ready", tags=["科技", 'a"b', "newsroom"], score=8, status=ClipStatus.COMPLETED, start_time=30, duration=40, created_at=base + timedelta(days=3)),
        clip_factory("g", tags=null(), start_time=5, duration=15, created_at=base + timedelta(days=1), recommendation_reason="Alpha only in reason")
    ]
    clip_factory("other-clip", project_id="other", title="Alpha Launch", tags=["tech"], score=8, status=ClipStatus.COMPLETED)
    return records


@pytest.fixture
def clips_client(clips_db):
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/clips")
    app.dependency_overrides[get_db] = lambda: clips_db
    with TestClient(app) as client:
        yield client


@pytest.mark.parametrize("search,expected", [
    ("aLpHa", {"a", "b", "c"}),
    ("LAUNCH", {"a"}),
    ("inside THE description", {"b"}),
    ("missing", set()),
    ("100%_", {"f"}),
    ("", {"a", "b", "c", "d", "e", "f", "g"})
])
def test_search(clips_db, seeded_clips, search, expected):
    clips, total = ClipRepository(clips_db).query_clips_paginated(
        ClipFilter(project_id="project", search=search)
    )
    assert {clip.id for clip in clips} == expected
    assert total == len(expected)


@pytest.mark.parametrize("tags,expected", [
    (["news", "tech"], {"a", "b"}),
    (["sports", "tech"], {"a", "b", "c"}),
    (["news"], {"a"}),
    (["new"], set()),
    (["科技"], {"f"}),
    (['a"b'], {"f"}),
    (["missing"], set()),
    ([], {"a", "b", "c", "d", "e", "f", "g"}),
    (None, {"a", "b", "c", "d", "e", "f", "g"})
])
def test_tags_exact_any_match_and_nulls(clips_db, seeded_clips, tags, expected):
    clips, total = ClipRepository(clips_db).query_clips_paginated(
        ClipFilter(project_id="project", tags=tags)
    )
    assert {clip.id for clip in clips} == expected
    assert total == len(expected)


@pytest.mark.parametrize("minimum,maximum,expected", [
    (6, 8, {"a", "b", "f"}),
    (0, 0, {"d"}),
    (10, 10, {"c"}),
    (8, None, {"a", "c", "f"}),
    (None, 6, {"b", "d"}),
    (9, 3, set())
])
def test_score_ranges_are_inclusive(clips_db, seeded_clips, minimum, maximum, expected):
    result = ClipService(clips_db).get_clips_paginated(
        PaginationParams(), ClipFilter(project_id="project", min_score=minimum, max_score=maximum)
    )
    assert {clip.id for clip in result.items} == expected
    assert result.pagination.total == len(expected)


@pytest.mark.parametrize("field,value", [
    ("min_score", -1), ("min_score", 11), ("max_score", -1), ("max_score", 11),
    ("sort_by", "title"), ("sort_order", "invalid")
])
def test_schema_rejects_invalid_values(field, value):
    with pytest.raises(ValidationError):
        ClipFilter(**{field: value})


def test_combined_filters_are_and(clips_db, seeded_clips):
    result = ClipService(clips_db).get_clips_paginated(
        PaginationParams(size=1),
        ClipFilter(project_id="project", status="completed", search="ALPHA", tags=["tech", "news"], min_score=7, max_score=8)
    )
    assert [clip.id for clip in result.items] == ["a"]
    assert result.pagination.total == 1
    assert not result.pagination.has_next


@pytest.mark.parametrize("sort_by", ["score", "start_time", "duration", "created_at"])
@pytest.mark.parametrize("sort_order", ["asc", "desc"])
def test_sorting_and_cross_page_total(clips_db, seeded_clips, sort_by, sort_order):
    non_null = [clip for clip in seeded_clips if getattr(clip, sort_by) is not None]
    nulls = sorted([clip.id for clip in seeded_clips if getattr(clip, sort_by) is None])
    # Stable ID ascending tie-breaker is independent of sort direction.
    non_null.sort(key=lambda clip: clip.id)
    non_null.sort(key=lambda clip: getattr(clip, sort_by), reverse=sort_order == "desc")
    expected = [clip.id for clip in non_null] + nulls
    service = ClipService(clips_db)
    actual = []
    for page in range(1, 5):
        result = service.get_clips_paginated(
            PaginationParams(page=page, size=2),
            ClipFilter(project_id="project", sort_by=sort_by, sort_order=sort_order)
        )
        assert result.pagination.total == 7
        assert result.pagination.pages == 4
        assert result.pagination.has_next == (page < 4)
        assert result.pagination.has_prev == (page > 1)
        assert len(result.items) == (1 if page == 4 else 2)
        actual.extend(clip.id for clip in result.items)
    assert actual == expected
    assert len(set(actual)) == 7


def test_filtered_pagination_counts_before_limit(clips_client, seeded_clips):
    pages = [clips_client.get("/api/v1/clips/", params={
        "project_id": "project", "tags": "tech,news", "search": "Alpha",
        "page": page, "size": 1, "sort_by": "score", "sort_order": "asc"
    }).json() for page in (1, 2, 3)]
    assert [[clip["id"] for clip in result["items"]] for result in pages] == [["b"], ["a"], []]
    assert all(result["pagination"]["total"] == 2 for result in pages)
    assert all(result["pagination"]["pages"] == 2 for result in pages)
    assert pages[0]["pagination"]["has_next"]
    assert not pages[1]["pagination"]["has_next"]


def test_api_old_parameters_and_default_sort(clips_client, seeded_clips):
    response = clips_client.get("/api/v1/clips/", params={"project_id": "project", "status": "completed"})
    assert response.status_code == 200
    result = response.json()
    assert set(result) == {"items", "pagination"}
    assert [clip["id"] for clip in result["items"]] == ["a", "f", "b"]
    assert result["pagination"] == {"page": 1, "size": 20, "total": 3, "pages": 1, "has_next": False, "has_prev": False}


@pytest.mark.parametrize("params", [
    {"min_score": -1}, {"min_score": 11}, {"max_score": -1}, {"max_score": 11},
    {"min_score": "nan"}, {"sort_by": "title"}, {"sort_order": "up"},
    {"page": 0}, {"size": 101}, {"status": "unknown"}
])
def test_api_validation(clips_client, params):
    assert clips_client.get("/api/v1/clips/", params=params).status_code == 422


def test_api_inverted_score_range_returns_empty(clips_client, seeded_clips):
    response = clips_client.get("/api/v1/clips/", params={"min_score": 9, "max_score": 1})
    assert response.status_code == 200
    assert response.json()["items"] == []
    assert response.json()["pagination"]["total"] == 0


@pytest.mark.parametrize("tags", ["", " , , "])
def test_api_empty_tag_list_is_no_filter(clips_client, seeded_clips, tags):
    result = clips_client.get("/api/v1/clips/", params={"project_id": "project", "tags": tags}).json()
    assert result["pagination"]["total"] == 7


def test_api_forwards_all_parameters(mock_db_session):
    service = Mock(spec=ClipService)
    service.get_clips_paginated.return_value = ClipListResponse(
        items=[], pagination={"page": 3, "size": 5, "total": 0, "pages": 0, "has_next": False, "has_prev": True}
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/v1/clips")
    app.dependency_overrides[get_clip_service] = lambda: service
    app.dependency_overrides[get_db] = lambda: mock_db_session
    with TestClient(app) as client:
        response = client.get("/api/v1/clips/", params={
            "project_id": "project", "status": "completed", "search": "Alpha",
            "tags": " news, tech, ,", "min_score": 6, "max_score": 9,
            "sort_by": "duration", "sort_order": "asc", "page": 3, "size": 5
        })
    assert response.status_code == 200
    pagination, filters = service.get_clips_paginated.call_args.args
    assert pagination == PaginationParams(page=3, size=5)
    assert filters == ClipFilter(
        project_id="project", status="completed", search="Alpha", tags=["news", "tech"],
        min_score=6, max_score=9, sort_by="duration", sort_order="asc"
    )


def test_api_more_than_twenty_and_one_hundred(clips_client, clip_factory):
    for index in range(125):
        clip_factory(f"clip-{index:03}", title="Matching", score=index % 11)
    all_ids = []
    for page in range(1, 8):
        response = clips_client.get("/api/v1/clips/", params={"project_id": "project", "search": "MATCH", "page": page})
        assert response.status_code == 200
        result = response.json()
        assert result["pagination"]["total"] == 125
        assert len(result["items"]) == (5 if page == 7 else 20)
        all_ids.extend(clip["id"] for clip in result["items"])
    assert len(set(all_ids)) == len(all_ids) == 125


@pytest.mark.parametrize("endpoint", ["cleanup-duplicates", "resync-project"])
def test_maintenance_endpoints_still_route(clips_client, endpoint):
    response = clips_client.post(f"/api/v1/clips/{endpoint}", params={"project_id": "missing"})
    assert response.status_code == 404
    assert response.json()["detail"] == "项目不存在"
