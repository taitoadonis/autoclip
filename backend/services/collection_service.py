"""
合集服务
提供合集相关的业务逻辑操作
"""

from typing import List, Optional, Dict, Any
from sqlalchemy.orm import Session
from backend.services.base import BaseService
from backend.repositories.collection_repository import CollectionRepository
from backend.models.collection import Collection
from backend.schemas.collection import CollectionCreate, CollectionUpdate, CollectionResponse, CollectionListResponse, CollectionFilter
from backend.schemas.base import PaginationParams, PaginationResponse


class CollectionService(BaseService[Collection, CollectionCreate, CollectionUpdate, CollectionResponse]):
    """Collection service with business logic."""
    
    def __init__(self, db: Session):
        repository = CollectionRepository(db)
        super().__init__(repository)
        self.db = db
    
    def create_collection(self, collection_data: CollectionCreate) -> Collection:
        data = collection_data.model_dump(exclude={'clip_ids', 'metadata'})
        metadata = dict(collection_data.metadata or {})
        ids = collection_data.clip_ids
        if ids is None:
            ids = metadata.get('clip_ids', [])
        try:
            ids = self.repository.validate_clip_ids(collection_data.project_id, ids)
            collection = Collection(**data, collection_metadata=metadata)
            self.db.add(collection)
            self.db.flush()
            self.repository.replace_members(collection, ids)
            self.db.commit()
            return collection
        except Exception:
            self.db.rollback()
            raise

    def update_collection(self, collection_id: str, collection_data: CollectionUpdate) -> Optional[Collection]:
        try:
            collection = self.repository.get_for_update(collection_id)
            if not collection:
                return None
            data = collection_data.model_dump(exclude_unset=True)
            metadata = data.pop('metadata', None)
            ids = data.pop('clip_ids', None)
            if metadata is not None:
                if ids is None:
                    ids = metadata.get('clip_ids')
                collection.collection_metadata = {**(collection.collection_metadata or {}), **metadata}
            for key, value in data.items():
                if value is not None:
                    setattr(collection, key, value)
            if ids is None:
                ids = self.repository.get_memberships([collection_id])[collection_id]
            self.repository.replace_members(collection, ids)
            self.db.commit()
            return collection
        except Exception:
            self.db.rollback()
            raise

    def change_members(self, collection_id: str, clip_ids: List[str], operation: str) -> Optional[Collection]:
        try:
            collection = self.repository.get_for_update(collection_id)
            if not collection:
                return None
            current = self.repository.get_memberships([collection_id])[collection_id]
            if operation == 'add':
                ids = list(dict.fromkeys(current + clip_ids))
            elif operation == 'remove':
                removed = set(clip_ids)
                ids = [cid for cid in current if cid not in removed]
            elif operation == 'reorder':
                if len(clip_ids) != len(current) or set(clip_ids) != set(current):
                    raise ValueError('clip_ids must be a full permutation of existing members (no missing, extra or duplicate IDs)')
                ids = clip_ids
            elif operation == 'reconcile':
                # Preserve surviving members; legacy cascade deletions may leave missing IDs in the mirror.
                from backend.models.clip import Clip
                ids = list(dict.fromkeys(current + (collection.collection_metadata or {}).get('clip_ids', [])))
                existing = {cid for cid, in self.db.query(Clip.id).filter(Clip.id.in_(ids)).all()}
                ids = [cid for cid in ids if cid in existing]
            else:
                raise ValueError('Unknown membership operation')
            self.repository.replace_members(collection, ids, user_edit=operation != 'reconcile' and ids != current)
            self.db.commit()
            return collection
        except Exception:
            self.db.rollback()
            raise

    def reconcile(self, collection_id: str) -> Optional[Collection]:
        return self.change_members(collection_id, [], 'reconcile')

    def to_response(self, collection: Collection, clip_ids=None, stats=None) -> CollectionResponse:
        if clip_ids is None:
            clip_ids = self.repository.get_memberships([collection.id])[collection.id]
        if stats is None:
            stats = self.repository.get_stats([collection.id])[collection.id]
        return CollectionResponse(
            id=collection.id, project_id=collection.project_id, name=collection.name,
            description=collection.description, theme=collection.theme, status=collection.status,
            tags=collection.tags or [], metadata={**(collection.collection_metadata or {}), 'clip_ids': clip_ids},
            video_path=collection.export_path, thumbnail_path=collection.thumbnail_path,
            created_at=collection.created_at, updated_at=collection.updated_at,
            clip_ids=clip_ids, **stats
        )
    
    def delete_collection_with_filesystem_update(self, collection_id: str) -> bool:
        """删除合集并更新文件系统的删除记录"""
        import logging
        import json
        from pathlib import Path
        from datetime import datetime
        from ..core.path_utils import get_project_directory
        
        logger = logging.getLogger(__name__)
        
        # 获取合集信息
        collection = self.get(collection_id)
        if not collection:
            return False
        
        project_id = collection.project_id
        deleted_ids = [collection_id]
        original_id = (collection.collection_metadata or {}).get('original_id')
        if original_id is not None:
            deleted_ids.append(str(original_id))
        
        # 删除数据库记录
        success = self.delete(collection_id)
        if not success:
            return False
        
        # 更新文件系统的删除记录
        try:
            project_dir = get_project_directory(project_id)
            deleted_collections_file = project_dir / "deleted_collections.json"
            
            # 读取现有的删除记录
            deleted_collections = []
            if deleted_collections_file.exists():
                try:
                    with open(deleted_collections_file, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                        deleted_collections = data.get('deleted_collection_ids', [])
                except Exception as e:
                    logger.warning(f"读取删除记录文件失败: {e}")
            
            # Record both the database ID and filesystem ID to prevent sync resurrection.
            if any(cid not in deleted_collections for cid in deleted_ids):
                deleted_collections = list(dict.fromkeys(deleted_collections + deleted_ids))
                
                # 保存更新后的删除记录
                deleted_data = {
                    'deleted_collection_ids': deleted_collections,
                    'last_updated': datetime.now().isoformat()
                }
                
                with open(deleted_collections_file, 'w', encoding='utf-8') as f:
                    json.dump(deleted_data, f, ensure_ascii=False, indent=2)
                
                logger.info(f"已更新删除记录文件: {deleted_collections_file}")
            
        except Exception as e:
            logger.error(f"更新删除记录文件失败: {e}")
            # 即使文件更新失败，数据库删除已经成功，所以返回True
        
        return True
    
    def get_collections_by_project(self, project_id: str, skip: int = 0, limit: int = 100) -> List[Collection]:
        """Get collections by project ID."""
        return self.repository.find_by(project_id=project_id)
    
    def get_collections_paginated(
        self, 
        pagination: PaginationParams,
        filters: Optional[CollectionFilter] = None
    ) -> CollectionListResponse:
        """Get paginated collections with filtering."""
        # Convert filters to dict
        filter_dict = {}
        if filters:
            filter_data = filters.model_dump()
            filter_dict = {k: v for k, v in filter_data.items() if v is not None}
        
        items, pagination_response = self.get_paginated(pagination, filter_dict)
        
        ids = [collection.id for collection in items]
        memberships = self.repository.get_memberships(ids)
        stats = self.repository.get_stats(ids)
        collection_responses = [self.to_response(collection, memberships[collection.id], stats[collection.id])
                                for collection in items]
        
        return CollectionListResponse(
            items=collection_responses,
            pagination=pagination_response
        ) 