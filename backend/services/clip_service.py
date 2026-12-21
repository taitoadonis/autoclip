"""
切片服务
提供切片相关的业务逻辑操作
"""

from typing import Optional, List, Dict, Any
from sqlalchemy.orm import Session

from ..services.base import BaseService
from ..repositories.clip_repository import ClipRepository
from ..models.clip import Clip
from ..schemas.clip import ClipCreate, ClipUpdate, ClipResponse, ClipListResponse, ClipFilter
from ..schemas.base import PaginationParams, PaginationResponse


class ClipService(BaseService[Clip, ClipCreate, ClipUpdate, ClipResponse]):
    """Clip service with business logic."""
    
    def __init__(self, db: Session):
        repository = ClipRepository(db)
        super().__init__(repository)
        self.db = db

    def delete(self, id: str) -> bool:
        import json
        from datetime import datetime
        from ..core.path_utils import get_project_directory
        clip = self.get(id)
        if clip is None:
            return False
        metadata = clip.clip_metadata or {}
        ids = [id] + [str(metadata[key]) for key in ['id', 'original_id', 'clip_id']
                      if metadata.get(key) is not None]
        record = get_project_directory(clip.project_id) / 'deleted_clips.json'
        previous = record.read_text(encoding='utf-8') if record.exists() else None
        deleted = json.loads(previous).get('deleted_clip_ids', []) if previous is not None else []
        written = False
        try:
            self.repository.delete(id, auto_commit=False)
            # Record both database and source IDs; maintenance/resync must not create user tombstones.
            record.write_text(json.dumps({
                'deleted_clip_ids': list(dict.fromkeys([str(cid) for cid in deleted] + ids)),
                'last_updated': datetime.now().isoformat()
            }, ensure_ascii=False, indent=2), encoding='utf-8')
            written = True
            self.db.commit()
            return True
        except Exception:
            self.db.rollback()
            if written:
                if previous is None:
                    record.unlink()
                else:
                    record.write_text(previous, encoding='utf-8')
            raise

    def resync_project(self, project_id: str, project_dir) -> tuple[int, int]:
        from ..repositories.collection_repository import CollectionRepository
        from .data_sync_service import DataSyncService
        collections = CollectionRepository(self.db)
        try:
            saved = []
            for item in sorted(collections.get_by_project(project_id), key=lambda item: item.id):
                collection = collections.get_for_update(item.id)
                saved.append((collection, collections.get_memberships([item.id])[item.id]))
            old_clips = self.db.query(Clip).filter(Clip.project_id == project_id).all()
            identities = {clip.id: (clip.title, [str((clip.clip_metadata or {})[key])
                          for key in ['id', 'original_id', 'clip_id']
                          if (clip.clip_metadata or {}).get(key) is not None]) for clip in old_clips}
            deleted_count = self.repository.bulk_delete(list(identities), auto_commit=False)
            synced_count = DataSyncService(self.db)._sync_clips_from_filesystem(project_id, project_dir, auto_commit=False)
            new_clips = self.db.query(Clip).filter(Clip.project_id == project_id).all()
            by_title = {clip.title: clip.id for clip in new_clips}
            by_source = {str((clip.clip_metadata or {})[key]): clip.id for clip in new_clips
                         for key in ['id', 'original_id', 'clip_id'] if (clip.clip_metadata or {}).get(key) is not None}
            # Resync replaces clip rows, not user membership: remap surviving source identities in table order.
            for collection, members in saved:
                ids = []
                for cid in members:
                    title, sources = identities[cid]
                    replacement = next((by_source[source] for source in sources if source in by_source), by_title.get(title))
                    if replacement is not None:
                        ids.append(replacement)
                collections.replace_members(collection, ids, user_edit=False)
            self.db.commit()
            return deleted_count, synced_count
        except Exception:
            self.db.rollback()
            raise
    
    def create_clip(self, clip_data: ClipCreate) -> Clip:
        """Create a new clip with business logic."""
        data = clip_data.model_dump()
        orm_data = {
            "project_id": data["project_id"],
            "title": data["title"],
            "description": data["description"],
            "start_time": int(data["start_time"]) if data["start_time"] is not None else 0,
            "end_time": int(data["end_time"]) if data["end_time"] is not None else 0,
            "duration": int(data["duration"]) if data["duration"] is not None else 0,
            "score": data.get("score"),
            "clip_metadata": data.get("clip_metadata", {}),
            "tags": data.get("tags", [])
        }
        return self.create(**orm_data)
    
    def update_clip(self, clip_id: str, clip_data: ClipUpdate) -> Optional[Clip]:
        """Update a clip with business logic."""
        update_data = {k: v for k, v in clip_data.model_dump().items() if v is not None}
        if not update_data:
            return self.get(clip_id)
        
        return self.update(clip_id, **update_data)
    
    def get_clips_by_project(self, project_id: str, skip: int = 0, limit: int = 100) -> List[Clip]:
        """Get clips by project ID."""
        return self.repository.find_by(project_id=project_id)
    
    def get_clips_paginated(
        self, 
        pagination: PaginationParams,
        filters: Optional[ClipFilter] = None
    ) -> ClipListResponse:
        """Get paginated clips with filtering."""
        filter_dict = {}
        if filters:
            filter_data = filters.model_dump()
            filter_dict = {k: v for k, v in filter_data.items() if v is not None}
        
        items, pagination_response = self.get_paginated(pagination, filter_dict)
        
        # Convert to response schemas (simplified)
        clip_responses = []
        from ..repositories.collection_repository import CollectionRepository
        memberships = CollectionRepository(self.db).get_clip_collections([clip.id for clip in items])
        for clip in items:
            status_obj = getattr(clip, 'status', None)
            status_value = status_obj.value if hasattr(status_obj, 'value') else 'pending'
            
            clip_responses.append(ClipResponse(
                id=str(clip.id),
                project_id=str(clip.project_id),
                title=str(clip.title),
                description=str(clip.description) if clip.description else None,
                start_time=getattr(clip, 'start_time', 0),
                end_time=getattr(clip, 'end_time', 0),
                duration=int(getattr(clip, 'duration', 0)),
                score=getattr(clip, 'score', None),
                status=status_value,
                video_path=getattr(clip, 'video_path', None),
                tags=getattr(clip, 'tags', []) or [],
                clip_metadata=getattr(clip, 'clip_metadata', {}) or {},
                created_at=getattr(clip, 'created_at', None) if isinstance(getattr(clip, 'created_at', None), (type(None), __import__('datetime').datetime)) else None,
                updated_at=getattr(clip, 'updated_at', None) if isinstance(getattr(clip, 'updated_at', None), (type(None), __import__('datetime').datetime)) else None,
                collection_ids=memberships[clip.id]
            ))
        
        return ClipListResponse(
            items=clip_responses,
            pagination=pagination_response
        ) 