import { Collection } from '../store/useProjectStore'

export default function CollectionStats({ collection }: { collection: Collection }) {
  const seconds = collection.total_duration_seconds
  const duration = seconds == null ? '—'
    : `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`
  return (
    <span className="ac-mono" style={{ color: 'var(--ac-sub)', fontSize: '12px' }}>
      {collection.total_clips ?? collection.clip_ids.length} 个切片 · 总时长 {duration} · 平均评分 {collection.avg_score == null ? '—' : collection.avg_score.toFixed(1)}
    </span>
  )
}
