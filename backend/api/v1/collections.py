"""合集API路由"""

import logging
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session
from ...core.database import get_db
from ...services.collection_service import CollectionService
from ...schemas.collection import (
    CollectionCreate, CollectionUpdate, CollectionResponse, CollectionListResponse,
    CollectionMembers, CollectionStats, CollectionFilter,
)
from ...schemas.base import PaginationParams

logger = logging.getLogger(__name__)
router = APIRouter()


def get_collection_service(db: Session = Depends(get_db)) -> CollectionService:
    return CollectionService(db)


@router.post("/", response_model=CollectionResponse)
async def create_collection(
    collection_data: CollectionCreate,
    collection_service: CollectionService = Depends(get_collection_service)
):
    try:
        collection = collection_service.create_collection(collection_data)
        # Thumbnail generation is best-effort and must not affect persistence.
        try:
            clip_ids = collection.clip_ids
            if not collection.thumbnail_path and clip_ids:
                from ...models.clip import Clip
                from ...utils.video_processor import VideoProcessor
                from ...core.path_utils import get_project_directory
                from pathlib import Path

                project_dir = get_project_directory(collection.project_id)
                clips_dir = project_dir / "output" / "clips"
                video_path = None
                for cid in clip_ids:
                    clip = collection_service.db.query(Clip).filter(Clip.id == cid).first()
                    if clip and clip.video_path and Path(clip.video_path).exists():
                        video_path = Path(clip.video_path)
                        break
                    for pattern in [f"{cid}_*.mp4", f"clip_{cid}.mp4", f"{cid}.mp4"]:
                        matches = list(clips_dir.glob(pattern))
                        if matches:
                            video_path = matches[0]
                            break
                    if video_path:
                        break
                if video_path:
                    collections_dir = project_dir / "output" / "collections"
                    collections_dir.mkdir(parents=True, exist_ok=True)
                    safe_name = VideoProcessor.sanitize_filename(collection.name or f"collection_{collection.id}")
                    thumbnail_path = collections_dir / f"{collection.id}_{safe_name}_thumbnail.jpg"
                    if VideoProcessor.extract_thumbnail(video_path, thumbnail_path, time_offset=2) and thumbnail_path.exists():
                        collection.thumbnail_path = str(thumbnail_path)
                        collection_service.db.commit()
        except Exception as error:
            collection_service.db.rollback()
            logger.warning(f"创建合集后自动生成缩略图失败: {error}")
        return collection_service.to_response(collection)
    except Exception as error:
        raise HTTPException(status_code=400, detail=str(error))


@router.get("/", response_model=CollectionListResponse)
async def get_collections(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
    project_id: Optional[str] = Query(None),
    collection_service: CollectionService = Depends(get_collection_service)
):
    try:
        filters = CollectionFilter(project_id=project_id) if project_id else None
        return collection_service.get_collections_paginated(PaginationParams(page=page, size=size), filters)
    except Exception as error:
        raise HTTPException(status_code=400, detail=str(error))


@router.get("/{collection_id}", response_model=CollectionResponse)
async def get_collection(
    collection_id: str,
    include_content: bool = Query(False, description="是否包含完整内容"),
    collection_service: CollectionService = Depends(get_collection_service)
):
    try:
        collection = collection_service.get(collection_id)
        if not collection:
            raise HTTPException(status_code=404, detail="Collection not found")
        if include_content:
            collection_service.repository.get_collection_content(collection_id)
        return collection_service.to_response(collection)
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=400, detail=str(error))


@router.put("/{collection_id}", response_model=CollectionResponse)
async def update_collection(
    collection_id: str,
    collection_data: CollectionUpdate,
    collection_service: CollectionService = Depends(get_collection_service)
):
    try:
        collection = collection_service.update_collection(collection_id, collection_data)
        if not collection:
            raise HTTPException(status_code=404, detail="Collection not found")
        return collection_service.to_response(collection)
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=400, detail=str(error))


@router.delete("/{collection_id}")
async def delete_collection(
    collection_id: str,
    collection_service: CollectionService = Depends(get_collection_service)
):
    try:
        if not collection_service.delete_collection_with_filesystem_update(collection_id):
            raise HTTPException(status_code=404, detail="Collection not found")
        return {"message": "Collection deleted successfully"}
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=400, detail=str(error))


def change_members(collection_id: str, clip_ids: List[str], operation: str, service: CollectionService):
    try:
        collection = service.change_members(collection_id, clip_ids, operation)
        if not collection:
            raise HTTPException(status_code=404, detail="Collection not found")
        return service.to_response(collection)
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(status_code=400, detail=str(error))


@router.post("/{collection_id}/clips", response_model=CollectionResponse)
async def add_collection_clips(
    collection_id: str, members: CollectionMembers,
    collection_service: CollectionService = Depends(get_collection_service)
):
    """Append unique IDs in request order. Empty lists succeed; invalid IDs fail atomically with 400."""
    return change_members(collection_id, members.clip_ids, 'add', collection_service)


@router.delete("/{collection_id}/clips", response_model=CollectionResponse)
async def remove_collection_clips(
    collection_id: str, members: CollectionMembers,
    collection_service: CollectionService = Depends(get_collection_service)
):
    """JSON body {clip_ids: [...]}. Empty lists and non-members succeed; remaining order is compacted."""
    return change_members(collection_id, members.clip_ids, 'remove', collection_service)


@router.patch("/{collection_id}/reorder", response_model=CollectionResponse)
async def reorder_collection_clips(
    collection_id: str, clip_ids: List[str],
    collection_service: CollectionService = Depends(get_collection_service)
):
    """Body is an array containing a full permutation of current members; otherwise 400."""
    return change_members(collection_id, clip_ids, 'reorder', collection_service)


@router.get("/{collection_id}/stats", response_model=CollectionStats)
async def get_collection_stats(
    collection_id: str,
    collection_service: CollectionService = Depends(get_collection_service)
):
    """Empty: counts/duration 0, average null. SQL AVG excludes null scores."""
    if not collection_service.get(collection_id):
        raise HTTPException(status_code=404, detail="Collection not found")
    return collection_service.repository.get_stats([collection_id])[collection_id]


@router.post("/{collection_id}/reconcile", response_model=CollectionResponse)
async def reconcile_collection(
    collection_id: str,
    collection_service: CollectionService = Depends(get_collection_service)
):
    """Administrative repair: ordered union of table and mirror. Invalid legacy IDs abort, never disappear silently."""
    return change_members(collection_id, [], 'reconcile', collection_service)


@router.post("/{collection_id}/generate-title", response_model=dict)
async def generate_collection_title(
    collection_id: str,
    collection_service: CollectionService = Depends(get_collection_service)
):
    try:
        collection = collection_service.get(collection_id)
        if not collection:
            raise HTTPException(status_code=404, detail="合集不存在")
        collection_metadata = collection.collection_metadata or {}
        if not collection_metadata:
            raise HTTPException(status_code=404, detail="合集元数据不存在")
        clip_ids = collection.clip_ids
        if not clip_ids:
            raise HTTPException(status_code=404, detail="合集中没有切片")
        from ...repositories.clip_repository import ClipRepository
        clip_repo = ClipRepository(collection_service.db)
        clips_data = []
        for clip_id in clip_ids:
            clip = clip_repo.get_by_id(clip_id)
            if clip:
                clip_metadata = clip.clip_metadata or {}
                clips_data.append({
                    "id": clip_id,
                    "title": clip_metadata.get('outline', '') or clip.title,
                    "content": clip_metadata.get('content', []),
                    "recommend_reason": clip_metadata.get('recommend_reason', '')
                })
        if not clips_data:
            raise HTTPException(status_code=404, detail="无法获取切片内容")
        llm_input = {
            "collection_id": collection_id,
            "collection_title": collection.name,
            "collection_description": collection.description or "",
            "clips": clips_data,
            "total_duration_minutes": collection_metadata.get('total_duration_minutes', 0),
            "target_audience": collection_metadata.get('target_audience', ''),
            "key_themes": collection_metadata.get('key_themes', [])
        }
        from ...utils.llm_client import LLMClient
        from ...core.shared_config import PROMPT_FILES
        llm_client = LLMClient()
        with open(PROMPT_FILES['collection_title'], 'r', encoding='utf-8') as file:
            title_prompt = file.read()
        raw_response = llm_client.call_with_retry(title_prompt, llm_input)
        if not raw_response:
            raise HTTPException(status_code=500, detail="LLM调用失败")
        title_result = llm_client.parse_json_response(raw_response)
        if not isinstance(title_result, dict) or 'generated_title' not in title_result:
            raise HTTPException(status_code=500, detail="LLM返回格式错误")
        return {"collection_id": collection_id, "generated_title": title_result['generated_title'], "success": True}
    except HTTPException:
        raise
    except Exception as error:
        logger.error(f"生成合集标题失败: {error}")
        raise HTTPException(status_code=500, detail=f"生成合集标题失败: {error}")


@router.put("/{collection_id}/title", response_model=dict)
async def update_collection_title(
    collection_id: str, title_data: dict,
    collection_service: CollectionService = Depends(get_collection_service)
):
    try:
        new_title = title_data.get('title')
        if not new_title:
            raise HTTPException(status_code=400, detail="标题不能为空")
        collection = collection_service.update(collection_id, name=new_title)
        if not collection:
            raise HTTPException(status_code=404, detail="合集不存在")
        return {"collection_id": collection_id, "title": new_title, "success": True}
    except HTTPException:
        raise
    except Exception as error:
        logger.error(f"更新合集标题失败: {error}")
        raise HTTPException(status_code=500, detail=f"更新合集标题失败: {error}")
