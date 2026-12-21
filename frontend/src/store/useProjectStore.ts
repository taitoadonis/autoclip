import { create } from 'zustand'
import { projectApi } from '../services/api'

export interface Clip {
  id: string
  title?: string  // 可能没有原始title
  start_time: string
  end_time: string
  final_score: number  // 匹配后端字段名
  recommend_reason: string  // 匹配后端字段名
  generated_title?: string
  outline: string
  content: string[]
  chunk_index?: number  // 添加缺失字段
}

export interface Collection {
  id: string
  collection_title: string
  collection_summary: string
  clip_ids: string[]
  collection_type?: string // "ai_recommended" or "manual"
  created_at?: string
  project_id?: string
  thumbnail_path?: string
  total_clips?: number
  total_duration_seconds?: number
  avg_score?: number | null
  scored_clips?: number
}

// 项目状态类型定义，与后端保持一致
type ProjectStatus = 'pending' | 'processing' | 'completed' | 'failed' | 'error'

export interface Project {
  id: string
  name: string
  description?: string
  project_type?: string
  status: ProjectStatus
  source_url?: string
  source_file?: string
  settings?: any
  processing_config?: {
    download_status?: string
    download_progress?: number
    download_message?: string
    [key: string]: any
  }
  created_at: string
  updated_at: string
  completed_at?: string
  total_clips?: number
  total_collections?: number
  total_tasks?: number
  // 前端特有字段
  video_path?: string
  video_category?: string
  thumbnail?: string
  clips?: Clip[]
  collections?: Collection[]
  current_step?: number
  total_steps?: number
  error_message?: string
}

interface ProjectStore {
  projects: Project[]
  currentProject: Project | null
  loading: boolean
  error: string | null
  lastEditTimestamp: number
  isDragging: boolean

  // Actions
  setProjects: (projects: Project[]) => void
  setCurrentProject: (project: Project | null) => void
  upsertProject: (project: Project) => void
  addProject: (project: Project) => void
  updateProject: (id: string, updates: Partial<Project>) => void
  deleteProject: (id: string) => void
  setLoading: (loading: boolean) => void
  setError: (error: string | null) => void
  updateClip: (projectId: string, clipId: string, updates: Partial<Clip>) => void
  updateCollection: (projectId: string, collectionId: string, updates: Partial<Collection>) => void
  addCollection: (projectId: string, collection: Collection) => void
  deleteCollection: (projectId: string, collectionId: string) => Promise<void>
  removeClipFromCollection: (projectId: string, collectionId: string, clipId: string) => Promise<void>
  reorderCollectionClips: (projectId: string, collectionId: string, newClipIds: string[]) => Promise<void>
  addClipToCollection: (projectId: string, collectionId: string, clipIds: string[]) => Promise<void>
  setDragging: (isDragging: boolean) => void
}

const collectionMutations = new Map<string, Promise<void>>()

const queueCollectionMutation = (projectId: string, collectionId: string, mutate: () => Promise<void>) => {
  const key = `${projectId}/${collectionId}`
  const previous = collectionMutations.get(key)
  const pending = previous ? previous.catch(() => {}).then(mutate) : mutate()
  collectionMutations.set(key, pending)
  const clear = () => {
    if (collectionMutations.get(key) === pending) collectionMutations.delete(key)
  }
  void pending.then(clear, clear)
  return pending
}

const findCollection = (state: ProjectStore, projectId: string, collectionId: string) => {
  const collection = (state.currentProject?.id === projectId
    ? state.currentProject.collections?.find(c => c.id === collectionId) : undefined)
    || state.projects.find(p => p.id === projectId)?.collections?.find(c => c.id === collectionId)
  if (!collection) throw new Error('Collection not found')
  return collection
}

const persistMembers = async (
  projectId: string, collectionId: string, clipIds: string[],
  request: () => Promise<Collection>
) => {
  const original = findCollection(useProjectStore.getState(), projectId, collectionId)
  const update = (updates: Partial<Collection>) => {
    useProjectStore.getState().updateCollection(projectId, collectionId, updates)
    useProjectStore.setState({ lastEditTimestamp: Date.now() })
  }
  const snapshot = {
    clip_ids: original.clip_ids, total_clips: original.total_clips,
    total_duration_seconds: original.total_duration_seconds,
    avg_score: original.avg_score, scored_clips: original.scored_clips
  }
  update({ clip_ids: clipIds, total_clips: clipIds.length,
    total_duration_seconds: undefined, avg_score: undefined, scored_clips: undefined })
  try {
    const collection = await request()
    if (collection.id !== collectionId || !Array.isArray(collection.clip_ids)) {
      throw new Error('Invalid collection response')
    }
    update(collection)
  } catch (error) {
    update(snapshot)
    throw error
  }
}

export const useProjectStore = create<ProjectStore>((set, get) => ({
  projects: [],
  currentProject: null,
  loading: false,
  error: null,
  lastEditTimestamp: 0,
  isDragging: false,

  setProjects: (projects) => {
    const state = get()
    
    // 确保projects始终是数组
    const safeProjects = Array.isArray(projects) ? projects : []
    
    console.log('setProjects called:', {
      isDragging: state.isDragging,
      projectsCount: safeProjects.length,
      projects: safeProjects
    })
    
    // 如果正在拖拽，则跳过更新以避免冲突
    if (state.isDragging) {
      console.log('Skipping update: dragging in progress')
      return
    }
    
    console.log('Applying update with new data')
    set({ projects: safeProjects })
  },
  
  setCurrentProject: (project) => set({ currentProject: project }),

  upsertProject: (project) => set((state) => {
    const exists = state.projects.some((p) => p.id === project.id)
    const nextProjects = exists
      ? state.projects.map((p) => (p.id === project.id ? { ...p, ...project } : p))
      : [project, ...state.projects]

    const nextCurrentProject =
      state.currentProject?.id === project.id
        ? { ...state.currentProject, ...project }
        : state.currentProject

    return {
      projects: nextProjects,
      currentProject: nextCurrentProject,
    }
  }),
  
  addProject: (project) => set((state) => ({ 
    projects: [project, ...state.projects] 
  })),
  
  updateProject: (id, updates) => set((state) => ({
    projects: state.projects.map(p => p.id === id ? { ...p, ...updates } : p),
    currentProject: state.currentProject?.id === id 
      ? { ...state.currentProject, ...updates } 
      : state.currentProject
  })),
  
  deleteProject: (id) => {
    // 清理缩略图缓存
    const thumbnailCacheKey = `thumbnail_${id}`
    localStorage.removeItem(thumbnailCacheKey)
    
    set((state) => ({
      projects: state.projects.filter(p => p.id !== id),
      currentProject: state.currentProject?.id === id ? null : state.currentProject
    }))
  },
  
  setLoading: (loading) => set({ loading }),
  
  setError: (error) => set({ error }),
  
  updateClip: (projectId, clipId, updates) => set((state) => ({
    projects: state.projects.map(p => 
      p.id === projectId 
        ? { ...p, clips: (p.clips || []).map(c => c.id === clipId ? { ...c, ...updates } : c) }
        : p
    ),
    currentProject: state.currentProject?.id === projectId
      ? { 
          ...state.currentProject, 
          clips: (state.currentProject.clips || []).map(c => c.id === clipId ? { ...c, ...updates } : c)
        }
      : state.currentProject
  })),
  
  updateCollection: (projectId, collectionId, updates) => set((state) => ({
    projects: state.projects.map(p => 
      p.id === projectId 
        ? { ...p, collections: (p.collections || []).map(c => c.id === collectionId ? { ...c, ...updates } : c) }
        : p
    ),
    currentProject: state.currentProject?.id === projectId
      ? { 
          ...state.currentProject, 
          collections: (state.currentProject.collections || []).map(c => c.id === collectionId ? { ...c, ...updates } : c)
        }
      : state.currentProject
  })),

  addCollection: (projectId: string, collection: Collection) => {
    set((state) => ({
      projects: state.projects.map(project => 
        project.id === projectId 
          ? {
              ...project,
              collections: [...(project.collections || []), collection]
            }
          : project
      ),
      currentProject: state.currentProject?.id === projectId
        ? {
            ...state.currentProject,
            collections: [...(state.currentProject.collections || []), collection]
          }
        : state.currentProject
    }))
  },

  deleteCollection: (projectId, collectionId) => queueCollectionMutation(projectId, collectionId, async () => {
    const snapshot = get()
    const original = findCollection(snapshot, projectId, collectionId)
    const remove = (project: Project) => ({ ...project,
      collections: project.collections?.filter(c => c.id !== collectionId) || [] })
    set(state => ({
      projects: state.projects.map(p => p.id === projectId ? remove(p) : p),
      currentProject: state.currentProject?.id === projectId ? remove(state.currentProject) : state.currentProject,
      lastEditTimestamp: Date.now()
    }))
    try {
      await projectApi.deleteCollection(projectId, collectionId)
    } catch (error) {
      const restore = (project: Project, previous?: Project | null) => {
        const collections = [...(project.collections || [])]
        if (!collections.some(c => c.id === collectionId)) {
          const index = previous?.collections?.findIndex(c => c.id === collectionId) ?? -1
          collections.splice(index < 0 ? collections.length : index, 0, original)
        }
        return { ...project, collections }
      }
      set(state => ({
        projects: state.projects.map(p => p.id === projectId
          ? restore(p, snapshot.projects.find(previous => previous.id === projectId)) : p),
        currentProject: state.currentProject?.id === projectId
          ? restore(state.currentProject, snapshot.currentProject) : state.currentProject,
        lastEditTimestamp: Date.now()
      }))
      throw error
    }
  }),

  removeClipFromCollection: (projectId, collectionId, clipId) => queueCollectionMutation(projectId, collectionId, async () => {
    const original = findCollection(get(), projectId, collectionId)
    await persistMembers(projectId, collectionId, original.clip_ids.filter(id => id !== clipId),
      () => projectApi.removeCollectionClips(projectId, collectionId, [clipId]))
  }),

  setDragging: (isDragging) => set({ isDragging }),

  reorderCollectionClips: (projectId, collectionId, newClipIds) => queueCollectionMutation(projectId, collectionId, async () => {
    const original = findCollection(get(), projectId, collectionId)
    if (new Set(newClipIds).size !== original.clip_ids.length || newClipIds.length !== original.clip_ids.length
      || newClipIds.some(id => !original.clip_ids.includes(id))) {
      throw new Error('Order must be a full permutation of collection members')
    }
    await persistMembers(projectId, collectionId, newClipIds,
      () => projectApi.reorderCollectionClips(projectId, collectionId, newClipIds))
  }),

  addClipToCollection: (projectId, collectionId, clipIds) => queueCollectionMutation(projectId, collectionId, async () => {
    const original = findCollection(get(), projectId, collectionId)
    const ids = [...new Set([...original.clip_ids, ...clipIds])]
    await persistMembers(projectId, collectionId, ids,
      () => projectApi.addCollectionClips(projectId, collectionId, clipIds))
  })
}))
