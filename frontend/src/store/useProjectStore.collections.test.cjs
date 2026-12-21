const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const vm = require('node:vm')
const ts = require('typescript')
const React = require('react')
const { renderToStaticMarkup } = require('react-dom/server')

// Same TypeScript + VM convention as test:clips; no additional dependencies or DOM.
function load(relative, dependencies) {
  const file = path.join(__dirname, '..', relative)
  const source = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
    compilerOptions: {
      module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020,
      jsx: ts.JsxEmit.React, esModuleInterop: true
    }
  }).outputText
  const exports = {}
  vm.runInNewContext(source, {
    exports, React, console: { log() {}, error() {}, warn() {} },
    require(name) {
      if (Object.hasOwn(dependencies, name)) return dependencies[name]
      if (name.endsWith('.css')) return {}
      if (name === 'react') return React
      if (name === 'zustand') return require('zustand')
      throw new Error(`Unexpected dependency in ${relative}: ${name}`)
    }
  })
  return exports
}
const plain = value => JSON.parse(JSON.stringify(value))
const project = { id: 'p', name: 'Project', status: 'completed', created_at: '', updated_at: '', clips: [], collections: [] }
const collection = {
  id: 'real-id', project_id: 'p', name: 'Persisted', description: 'Summary', clip_ids: ['a'],
  total_clips: 1, total_duration_seconds: 10, avg_score: 8, scored_clips: 1, metadata: { collection_type: 'manual' }
}

function setup() {
  const calls = []
  const records = new Map()
  let fail = false
  let gate
  const transport = {
    defaults: {}, interceptors: { request: { use() {} }, response: { use() {} } }
  }
  async function request(method, url, body) {
    calls.push({ method, url, body: plain(body ?? null) })
    if (gate) await gate
    if (fail) throw new Error('server rejected mutation')
    if (method === 'get') return { items: [...records.values()] }
    if (method === 'post' && url === '/collections/') {
      const saved = { ...collection, name: body.name, description: body.description,
        clip_ids: [...new Set(body.clip_ids)], metadata: body.metadata }
      records.set(saved.id, saved)
      return saved
    }
    const id = url.split('/')[2]
    const saved = records.get(id)
    if (!saved) throw new Error('Collection not found')
    if (method === 'delete' && !url.endsWith('/clips')) {
      records.delete(id)
      return { message: 'Collection deleted successfully' }
    }
    let ids
    if (method === 'post') ids = [...new Set([...saved.clip_ids, ...body.clip_ids])]
    if (method === 'delete') ids = saved.clip_ids.filter(id => !body.clip_ids.includes(id))
    if (method === 'patch') ids = body
    if (method === 'put') ids = body.clip_ids ?? saved.clip_ids
    const next = { ...saved, clip_ids: ids, total_clips: ids.length,
      total_duration_seconds: ids.length * 10, avg_score: ids.length ? 7 : null, scored_clips: ids.length }
    records.set(id, next)
    return next
  }
  transport.get = url => request('get', url)
  transport.post = (url, body) => request('post', url, body)
  transport.put = (url, body) => request('put', url, body)
  transport.patch = (url, body) => request('patch', url, body)
  transport.delete = (url, config) => request('delete', url, config?.data)
  const api = load('services/api.ts', {
    axios: { create: () => transport },
    '../utils/errorHandler': { errorHandler: { handleError() {} } },
    '../utils/apiConfig': { apiConfigManager: { getBaseUrl: () => '/api/v1', addListener() {} } }
  })
  const store = load('store/useProjectStore.ts', { '../services/api': api }).useProjectStore
  store.setState({ projects: [{ ...project }], currentProject: { ...project } })
  return {
    api, store, calls, records, transport,
    reject(value) { fail = value }, wait(promise) { gate = promise },
    seed() {
      records.set(collection.id, { ...collection })
      store.getState().addCollection('p', api.mapCollection(collection))
    }
  }
}

const icons = new Proxy({}, { get: (_, name) => String(name).toLowerCase() })
const ui = {
  Layout: { Content: 'main' }, Typography: { Title: 'h2', Text: 'span' },
  Card: 'section', Button: 'button', Space: 'div', Alert: 'aside', Spin: 'div', Empty: 'div',
  Radio: { Group: 'div', Button: 'button' }, message: { success() {}, error() {}, loading: () => () => {} }
}
function mountPage(env) {
  const hooks = []
  let cursor = 0
  const react = { ...React,
    useState(initial) {
      const index = cursor++
      if (!(index in hooks)) hooks[index] = initial
      return [hooks[index], value => { hooks[index] = value }]
    },
    useEffect() {}
  }
  const exports = load('pages/ProjectDetailPage.tsx', {
    react, 'react-router-dom': { useParams: () => ({ id: 'p' }), useNavigate: () => () => {} },
    antd: ui, '@ant-design/icons': icons, '../store/useProjectStore': { useProjectStore: () => env.store.getState() },
    '../services/api': env.api,
    '../components/ClipCard': { __esModule: true, default: 'ClipCard' },
    '../components/CollectionCard': { __esModule: true, default: 'CollectionCard' },
    '../components/CollectionPreviewModal': { __esModule: true, default: 'CollectionPreviewModal' },
    '../components/CreateCollectionModal': { __esModule: true, default: 'CreateCollectionModal' },
    '../hooks/useCollectionVideoDownload': { useCollectionVideoDownload: () => ({}) },
    '../components/ProjectTaskManager': { ProjectTaskManager: 'ProjectTaskManager' }
  })
  return function find(type) {
    cursor = 0
    const tree = exports.default()
    let found
    function visit(node) {
      if (Array.isArray(node)) return node.forEach(visit)
      if (!node || typeof node !== 'object') return
      if (node.type === type) found = node
      visit(node.props?.children)
    }
    visit(tree)
    assert.ok(found, `Missing ${type}`)
    return found.props
  }
}

test('page creation sends API payload, stores real ID, and survives reload', async () => {
  const env = setup()
  const find = mountPage(env)
  await find('CreateCollectionModal').onCreate('Created', 'Description', ['a', 'a'])
  assert.deepEqual(env.calls[0], { method: 'post', url: '/collections/', body: {
    project_id: 'p', name: 'Created', description: 'Description', clip_ids: ['a', 'a'], metadata: { collection_type: 'manual' }
  } })
  const saved = env.store.getState().currentProject.collections[0]
  assert.equal(saved.id, 'real-id')
  assert.equal(saved.collection_title, 'Created')
  assert.equal(saved.collection_summary, 'Description')
  const refreshed = await env.api.projectApi.getCollections('p')
  assert.deepEqual(plain(refreshed), plain([saved]))
  env.store.getState().updateProject('p', { collections: refreshed })
  assert.equal(env.store.getState().projects[0].collections[0].id, 'real-id')
})

test('failed creation never inserts a fake collection', async () => {
  const env = setup()
  env.reject(true)
  await mountPage(env)('CreateCollectionModal').onCreate('Created', '', [])
  assert.equal(env.store.getState().currentProject.collections.length, 0)
})

test('delete persists; failure rolls back both store views without losing other collections', async () => {
  const env = setup()
  env.seed()
  env.reject(true)
  const deleting = env.store.getState().deleteCollection('p', 'real-id')
  assert.equal(env.store.getState().currentProject.collections.length, 0)
  env.store.getState().addCollection('p', { id: 'other', collection_title: 'Other', collection_summary: '', clip_ids: [] })
  await assert.rejects(deleting, /server rejected/)
  for (const p of [env.store.getState().currentProject, env.store.getState().projects[0]]) {
    assert.equal(p.collections.length, 2)
    assert.ok(p.collections.some(c => c.id === 'real-id'))
  }
  env.reject(false)
  await env.store.getState().deleteCollection('p', 'real-id')
  assert.equal((await env.api.projectApi.getCollections('p')).length, 0)
  assert.equal(env.calls.filter(c => c.method === 'delete').length, 2)
})

for (const operation of ['add', 'remove', 'reorder']) {
  test(`${operation} failure restores membership and all statistics in both store views`, async () => {
    const env = setup()
    env.seed()
    if (operation === 'reorder') await env.store.getState().addClipToCollection('p', 'real-id', ['b'])
    const before = plain(env.store.getState().currentProject.collections[0])
    let release
    env.wait(new Promise(resolve => { release = resolve }))
    env.reject(true)
    const action = operation === 'add' ? env.store.getState().addClipToCollection('p', 'real-id', ['b', 'b'])
      : operation === 'remove' ? env.store.getState().removeClipFromCollection('p', 'real-id', 'a')
      : env.store.getState().reorderCollectionClips('p', 'real-id', ['b', 'a'])
    assert.notDeepEqual(plain(env.store.getState().currentProject.collections[0].clip_ids), before.clip_ids)
    release()
    await assert.rejects(action, /server rejected/)
    for (const p of [env.store.getState().currentProject, env.store.getState().projects[0]]) {
      assert.deepEqual(plain(p.collections[0]), before)
    }
  })
}

test('batch endpoints, ordering and server statistics replace optimistic values', async () => {
  const env = setup()
  env.seed()
  // currentProject-only lookup must work too.
  env.store.setState({ projects: [] })
  await env.store.getState().addClipToCollection('p', 'real-id', ['c', 'b', 'b'])
  assert.deepEqual(env.calls.at(-1), { method: 'post', url: '/collections/real-id/clips', body: { clip_ids: ['c', 'b', 'b'] } })
  await env.store.getState().reorderCollectionClips('p', 'real-id', ['b', 'c', 'a'])
  assert.equal(env.calls.at(-1).url, '/collections/real-id/reorder')
  await env.store.getState().removeClipFromCollection('p', 'real-id', 'c')
  assert.deepEqual(env.calls.at(-1), { method: 'delete', url: '/collections/real-id/clips', body: { clip_ids: ['c'] } })
  const saved = env.store.getState().currentProject.collections[0]
  assert.deepEqual(plain(saved.clip_ids), ['b', 'a'])
  assert.equal(saved.total_clips, 2)
  assert.equal(saved.total_duration_seconds, 20)
  assert.equal(saved.avg_score, 7)
  assert.deepEqual(plain(await env.api.projectApi.getCollections('p')), plain([saved]))
  await assert.rejects(env.store.getState().reorderCollectionClips('p', 'real-id', ['a']), /full permutation/)
})

test('invalid reorder response is rejected and rolled back', async () => {
  const env = setup()
  env.seed()
  await env.store.getState().addClipToCollection('p', 'real-id', ['b'])
  env.transport.patch = async () => ({ ...collection, clip_ids: ['a', 'b'] })
  await assert.rejects(env.store.getState().reorderCollectionClips('p', 'real-id', ['b', 'a']), /Invalid collection order/)
  assert.deepEqual(plain(env.store.getState().currentProject.collections[0].clip_ids), ['a', 'b'])
})

test('overlapping mutations wait for rollback rather than overwriting later success', async () => {
  const env = setup()
  env.seed()
  let reject
  env.transport.post = () => new Promise((_, fail) => { reject = fail })
  const adding = env.store.getState().addClipToCollection('p', 'real-id', ['b'])
  const removing = env.store.getState().removeClipFromCollection('p', 'real-id', 'a')
  assert.equal(env.calls.length, 0, 'removal must wait for the pending addition')
  reject(new Error('first failed'))
  await assert.rejects(adding, /first failed/)
  await removing
  assert.deepEqual(plain(env.store.getState().currentProject.collections[0].clip_ids), [])
  assert.deepEqual(plain(await env.api.projectApi.getCollections('p')), plain(env.store.getState().currentProject.collections))
})

test('page member callbacks propagate failures to the preview after rollback', async () => {
  const env = setup()
  env.seed()
  env.reject(true)
  const preview = mountPage(env)('CollectionPreviewModal')
  await assert.rejects(preview.onRemoveClip('real-id', 'a'), /server rejected/)
  await assert.rejects(preview.onAddClip('real-id', ['b']), /server rejected/)
  await assert.rejects(preview.onReorderClips('real-id', ['a']), /server rejected/)
  assert.deepEqual(plain(env.store.getState().currentProject.collections[0].clip_ids), ['a'])
})

test('add modal submits selected IDs as one batch and retains selection on failure', async () => {
  const states = [['b', 'a'], '', false]
  let cursor = 0
  const received = []
  let fail = true
  const modal = load('components/AddClipToCollectionModal.tsx', {
    react: { ...React, useMemo: callback => callback(), useState(initial) {
      const index = cursor++
      if (!(index in states)) states[index] = initial
      return [states[index], value => { states[index] = typeof value === 'function' ? value(states[index]) : value }]
    } },
    antd: { ...ui, Modal: 'Modal', List: 'List', Tag: 'span', Input: { Search: 'Search' }, Checkbox: 'Checkbox' },
    '@ant-design/icons': icons
  })
  const render = () => {
    cursor = 0
    return modal.default({ visible: true, clips: [], existingClipIds: [], onCancel() {},
      async onConfirm(ids) { received.push(plain(ids)); if (fail) throw new Error('failed') }
    })
  }
  const pending = render().props.footer[1].props.onClick()
  assert.equal(states[2], true)
  await pending
  assert.deepEqual(states[0], ['b', 'a'])
  fail = false
  await render().props.footer[1].props.onClick()
  assert.deepEqual(received, [['b', 'a'], ['b', 'a']])
  assert.deepEqual(plain(states[0]), [])
})

for (const values of [
  { total_clips: 3, total_duration_seconds: 125, avg_score: 6.5, scored_clips: 2 },
  { total_clips: 0, total_duration_seconds: 0, avg_score: null, scored_clips: 0 }
]) {
  test(`card and preview render server stats (count ${values.total_clips}) without loaded clip details`, () => {
    const env = setup()
    const data = env.api.mapCollection({ ...collection, ...values })
    const stats = load('components/CollectionStats.tsx', {})
    const child = ({ children }) => React.createElement(React.Fragment, null, children)
    const card = load('components/CollectionCard.tsx', {
      antd: { ...ui, Card: ({ cover, children }) => React.createElement('section', null, cover, children), Tooltip: child }, '@ant-design/icons': icons,
      './EditableCollectionTitle': { __esModule: true, default: () => null }, './CollectionStats': stats
    })
    const text = renderToStaticMarkup(React.createElement(card.default, { collection: data, clips: [], onView() {} }))
    const duration = values.total_duration_seconds ? '2:05' : '0:00'
    assert.ok(text.includes(`${values.total_clips} 个切片`))
    assert.ok(text.includes(`总时长 ${duration}`))
    assert.ok(text.includes(`平均评分 ${values.avg_score ?? '—'}`))
    const preview = load('components/CollectionPreviewModal.tsx', {
      antd: { ...ui, Modal: child, Row: child, Col: child, Tag: 'span', Popconfirm: child },
      '@ant-design/icons': icons, 'react-player': { __esModule: true, default: () => null },
      'react-beautiful-dnd': {
        DragDropContext: child, Droppable: ({ children }) => children({ droppableProps: {}, innerRef() {}, placeholder: null }),
        Draggable: child
      }, '../store/useProjectStore': { useProjectStore: env.store }, '../services/api': env.api,
      './CollectionStats': stats, './AddClipToCollectionModal': { __esModule: true, default: () => null },
      './UploadModal': { __esModule: true, default: () => null }, './EditableTitle': { __esModule: true, default: () => null },
      '../hooks/useCollectionVideoDownload': { useCollectionVideoDownload: () => ({}) }
    })
    const previewText = renderToStaticMarkup(React.createElement(preview.default, { collection: data, clips: [], visible: true, projectId: 'p' }))
    assert.ok(previewText.includes(`${values.total_clips} 个切片`))
    assert.ok(previewText.includes(`总时长 ${duration}`))
    assert.ok(previewText.includes(`平均评分 ${values.avg_score ?? '—'}`))
  })
}
