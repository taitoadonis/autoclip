import React, { useState, useEffect } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { 
  Layout, 
  Card, 
  Typography, 
  Button, 
  Space, 
  Alert, 
  Spin, 
  Empty,
  message
} from 'antd'
import { 
  ArrowLeftOutlined, 
  PlayCircleOutlined,
  PlusOutlined
} from '@ant-design/icons'
import { useProjectStore, Clip, Collection } from '../store/useProjectStore'
import { projectApi, ClipQueryParams } from '../services/api'
import ClipCard from '../components/ClipCard'
import CollectionCard from '../components/CollectionCard'
import CollectionPreviewModal from '../components/CollectionPreviewModal'
import CreateCollectionModal from '../components/CreateCollectionModal'
import { useCollectionVideoDownload } from '../hooks/useCollectionVideoDownload'
import { ProjectTaskManager } from '../components/ProjectTaskManager'

const { Content } = Layout
const { Title, Text } = Typography

const ProjectDetailPage: React.FC = () => {
  const { id } = useParams<{ id: string }>()
  const navigate = useNavigate()
  const { 
    currentProject, 
    loading, 
    error,
    setCurrentProject,
    upsertProject,
    updateCollection,
    addCollection,
    deleteCollection,
    removeClipFromCollection,
    reorderCollectionClips,
    addClipToCollection
  } = useProjectStore()
  
  const [statusLoading, setStatusLoading] = useState(false)
  const [showCreateCollection, setShowCreateCollection] = useState(false)
  const [sortBy, setSortBy] = useState<NonNullable<ClipQueryParams['sort_by']>>('score')
  const [sortOrder, setSortOrder] = useState<NonNullable<ClipQueryParams['sort_order']>>('desc')
  const [search, setSearch] = useState('')
  const [debouncedSearch, setDebouncedSearch] = useState('')
  const [clipStatus, setClipStatus] = useState<ClipQueryParams['status']>()
  const [minScore, setMinScore] = useState<number>()
  const [filteredClips, setFilteredClips] = useState<Clip[]>([])
  const [clipsLoading, setClipsLoading] = useState(false)
  const [clipsError, setClipsError] = useState(false)
  const [clipsReload, setClipsReload] = useState(0)
  const [showCollectionDetail, setShowCollectionDetail] = useState(false)
  const [selectedCollection, setSelectedCollection] = useState<Collection | null>(null)
  const { generateAndDownloadCollectionVideo } = useCollectionVideoDownload()

  useEffect(() => {
    const timer = window.setTimeout(() => setDebouncedSearch(search.trim()), 300)
    return () => window.clearTimeout(timer)
  }, [search])

  useEffect(() => {
    if (!id || currentProject?.id !== id || currentProject.status !== 'completed') return
    let active = true
    setClipsLoading(true)
    setClipsError(false)
    setFilteredClips([])
    projectApi.getClips(id, {
      search: debouncedSearch || undefined,
      status: clipStatus,
      min_score: minScore,
      sort_by: sortBy,
      sort_order: sortOrder
    }).then((clips) => {
      if (active) setFilteredClips(clips)
    }).catch(() => {
      if (active) setClipsError(true)
    }).finally(() => {
      if (active) setClipsLoading(false)
    })
    return () => { active = false }
  }, [id, currentProject?.id, currentProject?.status, debouncedSearch, clipStatus, minScore, sortBy, sortOrder, clipsReload])

  useEffect(() => {
    if (!id) return
    loadProject()
    loadProcessingStatus()
  }, [id])

  const loadProject = async () => {
    if (!id) return
    try {
      const project = await projectApi.getProject(id)
      
      // 如果项目已完成，加载clips和collections
      if (project.status === 'completed') {
        try {
          const [clips, collections] = await Promise.all([
            projectApi.getClips(id),
            projectApi.getCollections(id)
          ])
          
          console.log('🎬 Loaded clips in ProjectDetailPage:', clips)
          console.log('📚 Loaded collections in ProjectDetailPage:', collections)
          
          const projectWithData = {
            ...project,
            clips: clips || [],
            collections: collections || []
          }
          
          console.log('🎯 Final project with data:', projectWithData)
          setCurrentProject(projectWithData)
          
          // 同步更新项目列表，避免页面与列表状态漂移
          upsertProject(projectWithData)
        } catch (error) {
          console.error('Failed to load clips/collections:', error)
          message.error('加载完整切片或合集失败，请刷新页面后重试')
          // 即使clips/collections加载失败，也设置项目基本信息
          setCurrentProject(project)
        }
      } else {
        setCurrentProject(project)
      }
    } catch (error) {
      console.error('Failed to load project:', error)
      message.error('加载项目失败')
    }
  }

  const loadProcessingStatus = async () => {
    if (!id) return
    setStatusLoading(true)
    try {
      await projectApi.getProcessingStatus(id)
    } catch (error) {
      console.error('Failed to load processing status:', error)
    } finally {
      setStatusLoading(false)
    }
  }

  const handleStartProcessing = async () => {
    if (!id) return
    try {
      await projectApi.startProcessing(id)
      message.success('开始处理')
      loadProcessingStatus()
    } catch (error) {
      console.error('Failed to start processing:', error)
      message.error('启动处理失败')
    }
  }

  const handleCreateCollection = async (title: string, summary: string, clipIds: string[]) => {
    if (!id) return
    try {
      await addCollection(id, {
        id: `collection_${Date.now()}`,
        collection_title: title,
        collection_summary: summary,
        clip_ids: clipIds,
        collection_type: 'manual',
        created_at: new Date().toISOString()
      })
      setShowCreateCollection(false)
      message.success('合集创建成功')
    } catch (error) {
      console.error('Failed to create collection:', error)
      message.error('创建合集失败')
    }
  }

  const handleViewCollection = (collection: Collection) => {
    setSelectedCollection(collection)
    setShowCollectionDetail(true)
  }

  const handleRemoveClipFromCollection = async (collectionId: string, clipId: string): Promise<void> => {
    if (!id) return
    try {
      await removeClipFromCollection(id, collectionId, clipId)
      message.success('切片已从合集中移除')
    } catch (error) {
      console.error('Failed to remove clip from collection:', error)
      message.error('移除切片失败')
    }
  }

  const handleDeleteCollection = async (collectionId: string) => {
    if (!id) return
    try {
      await deleteCollection(id, collectionId)
      setShowCollectionDetail(false)
      setSelectedCollection(null)
      message.success('合集已删除')
    } catch (error) {
      console.error('Failed to delete collection:', error)
      message.error('删除合集失败')
    }
  }

  const handleReorderCollectionClips = async (collectionId: string, newClipIds: string[]): Promise<void> => {
    if (!id) return
    try {
      await reorderCollectionClips(id, collectionId, newClipIds)
      message.success('合集顺序已更新')
    } catch (error) {
      console.error('Failed to reorder collection clips:', error)
      message.error('更新合集顺序失败')
    }
  }

  const handleAddClipToCollection = async (collectionId: string, clipIds: string[]): Promise<void> => {
    if (!id) return
    try {
      await addClipToCollection(id, collectionId, clipIds)
      message.success('切片已添加到合集')
    } catch (error) {
      console.error('Failed to add clip to collection:', error)
      message.error('添加切片失败')
    }
  }

  if (loading) {
    return (
      <Content style={{ padding: '24px', display: 'flex', justifyContent: 'center', alignItems: 'center' }}>
        <Spin size="large" />
      </Content>
    )
  }

  if (error || !currentProject) {
    return (
      <Content style={{ padding: '24px' }}>
        <Alert
          message="加载失败"
          description={error || '项目不存在'}
          type="error"
          action={
            <Button size="small" onClick={() => navigate('/')}>
              返回首页
            </Button>
          }
        />
      </Content>
    )
  }

  return (
    <Content style={{ padding: '24px' }}>
      {/* 简化的项目头部 */}
      <div style={{ marginBottom: '24px', display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
        <div>
          <Button 
            type="link" 
            icon={<ArrowLeftOutlined />} 
            onClick={() => navigate('/')}
            style={{ padding: 0, marginBottom: '8px' }}
          >
            返回项目列表
          </Button>
          <Title level={2} style={{ margin: 0 }}>
            {currentProject.name}
          </Title>
        </div>
        
        <Space>
          {currentProject.status === 'pending' && (
            <Button 
              type="primary" 
              onClick={handleStartProcessing}
              loading={statusLoading}
            >
              开始处理
            </Button>
          )}
        </Space>
      </div>

      {/* 主要内容 */}
      {currentProject.status === 'completed' ? (
        <div>
          {/* AI合集横向滚动区域 */}
          {currentProject.collections && currentProject.collections.length > 0 && (
            <Card style={{ marginBottom: '24px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '16px' }}>
                <div>
                  <Title level={4} style={{ margin: 0 }}>AI推荐合集</Title>
                  <Text type="secondary">
                    AI 已为您推荐了 {currentProject.collections.length} 个主题合集
                  </Text>
                </div>
                <Button 
                  type="primary" 
                  icon={<PlusOutlined />}
                  onClick={() => setShowCreateCollection(true)}
                  style={{
                    borderRadius: '8px',
                    background: 'var(--ac-accent)',
                    border: 'none',
                    fontWeight: 500,
                    height: '40px',
                    padding: '0 20px',
                    fontSize: '14px'
                  }}
                >
                  创建合集
                </Button>
              </div>
              
              <div 
                className="collections-scroll-container"
                style={{ 
                  display: 'flex',
                  gap: '16px',
                  overflowX: 'auto',
                  paddingBottom: '8px'
                }}
              >
                {currentProject.collections
                  .sort((a, b) => {
                    // 按创建时间倒序排列，最新的在前面
                    const timeA = a.created_at ? new Date(a.created_at).getTime() : 0
                    const timeB = b.created_at ? new Date(b.created_at).getTime() : 0
                    return timeB - timeA
                  })
                  .map((collection) => (
                  <CollectionCard
                    key={collection.id}
                    collection={collection}
                    clips={currentProject.clips || []}
                    onView={handleViewCollection}
                    onUpdate={(collectionId, updates) => 
                      updateCollection(currentProject.id, collectionId, updates)
                    }
                    onGenerateVideo={async (collectionId) => {
                      const collection = currentProject.collections?.find(c => c.id === collectionId)
                      if (collection) {
                        await generateAndDownloadCollectionVideo(
                          currentProject.id, 
                          collectionId, 
                          collection.collection_title
                        )
                      }
                    }}
                    onDelete={handleDeleteCollection}
                  />
                ))}
              </div>
            </Card>
          )}
          
          {/* 视频片段区域 */}
          <Card
            style={{
              borderRadius: '16px',
              border: '1px solid var(--ac-line)',
              background: 'var(--ac-card)'
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: '24px', marginBottom: '24px' }}>
              <div>
                <Title level={4} style={{ margin: 0, color: 'var(--ac-ink)', fontWeight: 600 }}>视频片段</Title>
                <Text type="secondary" style={{ fontSize: '13px', fontFamily: 'var(--ac-font-mono)' }}>
                  {clipsLoading ? '加载中' : `显示 ${filteredClips.length} / ${currentProject.clips?.length || 0} 个片段`}
                </Text>
              </div>
              {(!currentProject.collections || currentProject.collections.length === 0) && (
                <Button
                  type="primary"
                  icon={<PlusOutlined />}
                  onClick={() => setShowCreateCollection(true)}
                  style={{ borderRadius: '999px', height: '40px', padding: '0 24px' }}
                >
                  创建合集
                </Button>
              )}
            </div>

            <div className="clip-query-toolbar">
              <label className="clip-query-control clip-query-search">
                <span>搜索</span>
                <input
                  type="search"
                  placeholder="搜索标题或描述"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
              </label>
              <label className="clip-query-control">
                <span>状态</span>
                <select value={clipStatus || ''} onChange={(event) => setClipStatus(event.target.value as ClipQueryParams['status'] || undefined)}>
                  <option value="">全部状态</option>
                  <option value="pending">待处理</option>
                  <option value="processing">处理中</option>
                  <option value="completed">已完成</option>
                  <option value="failed">失败</option>
                </select>
              </label>
              <label className="clip-query-control">
                <span>最低评分</span>
                <select value={minScore ?? ''} onChange={(event) => setMinScore(event.target.value === '' ? undefined : Number(event.target.value))}>
                  <option value="">不限评分</option>
                  {Array.from({ length: 11 }, (_, score) => <option key={score} value={score}>{score} 分及以上</option>)}
                </select>
              </label>
              <label className="clip-query-control">
                <span>排序</span>
                <select value={sortBy} onChange={(event) => setSortBy(event.target.value as NonNullable<ClipQueryParams['sort_by']>)}>
                  <option value="score">评分</option>
                  <option value="start_time">开始时间</option>
                  <option value="duration">时长</option>
                  <option value="created_at">创建时间</option>
                </select>
              </label>
              <label className="clip-query-control">
                <span>顺序</span>
                <select value={sortOrder} onChange={(event) => setSortOrder(event.target.value as NonNullable<ClipQueryParams['sort_order']>)}>
                  <option value="desc">降序</option>
                  <option value="asc">升序</option>
                </select>
              </label>
            </div>

            {clipsLoading ? (
              <div style={{ padding: '56px', textAlign: 'center' }}><Spin /></div>
            ) : clipsError ? (
              <Alert
                type="error"
                message="加载切片失败"
                description="未显示部分结果，请重试。"
                action={<Button onClick={() => setClipsReload((value) => value + 1)}>重试</Button>}
              />
            ) : filteredClips.length > 0 ? (
              <div 
                style={{
                  display: 'grid',
                  gridTemplateColumns: 'repeat(auto-fill, minmax(320px, 1fr))',
                  gap: '24px',
                  padding: '8px 0'
                }}
              >
                {filteredClips.map((clip) => (
                  <ClipCard
                    key={clip.id}
                    clip={clip}
                    projectId={currentProject.id}
                    videoUrl={projectApi.getClipVideoUrl(currentProject.id, clip.id, clip.title || clip.generated_title)}
                    onDownload={(clipId) => projectApi.downloadVideo(currentProject.id, clipId)}
                    onClipUpdate={(clipId: string, updates: Partial<Clip>) => {
                      setFilteredClips((clips) => clips.map((clip) => clip.id === clipId ? { ...clip, ...updates } : clip))
                      // 更新本地状态
                      if (currentProject) {
                        const updatedProject = {
                          ...currentProject,
                          clips: currentProject.clips?.map((c: Clip) => 
                            c.id === clipId ? { ...c, ...updates } : c
                          ) || []
                        }
                        setCurrentProject(updatedProject)
                      }
                      setClipsReload((value) => value + 1)
                    }}
                  />
                ))}
              </div>
            ) : (
              <div style={{
                padding: '56px 0',
                textAlign: 'center',
                background: 'var(--ac-line-2)',
                borderRadius: '16px',
                border: '1px dashed var(--ac-line)'
              }}>
                <Empty
                  description={
                    <Text type="secondary">没有符合条件的视频片段</Text>
                  }
                  image={<PlayCircleOutlined style={{ fontSize: '48px', color: 'var(--ac-muted)' }} />}
                />
              </div>
            )}
          </Card>
        </div>
      ) : (
        <div>
          {/* 任务管理组件 */}
          <ProjectTaskManager 
            projectId={currentProject.id} 
            projectName={currentProject.name}
          />
          
          {/* 项目状态提示 */}
          <Card style={{ marginTop: '16px' }}>
            <Empty 
              image={<PlayCircleOutlined style={{ fontSize: '64px', color: '#d9d9d9' }} />}
              description={
                <div>
                  <Text>项目还未完成处理</Text>
                  <br />
                  <Text type="secondary">处理完成后可查看视频片段和AI合集</Text>
                </div>
              }
            />
          </Card>
        </div>
      )}

      {/* 创建合集模态框 */}
      <CreateCollectionModal
        visible={showCreateCollection}
        clips={currentProject.clips || []}
        onCancel={() => setShowCreateCollection(false)}
        onCreate={handleCreateCollection}
      />
      
      {/* 合集预览模态框 */}
      <CollectionPreviewModal
        visible={showCollectionDetail}
        collection={selectedCollection}
        clips={currentProject.clips || []}
        projectId={currentProject.id}
        onClose={() => {
          setShowCollectionDetail(false)
          setSelectedCollection(null)
        }}
        onUpdateCollection={(collectionId, updates) => 
          updateCollection(currentProject.id, collectionId, updates)
        }
        onRemoveClip={handleRemoveClipFromCollection}
        onReorderClips={handleReorderCollectionClips}
        onDelete={handleDeleteCollection}
        onAddClip={handleAddClipToCollection}
      />

    </Content>
  )
}

export default ProjectDetailPage