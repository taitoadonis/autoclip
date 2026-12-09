const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const vm = require('node:vm')
const React = require('react')
const ts = require('typescript')

const source = ts.transpileModule(fs.readFileSync(path.join(__dirname, 'ProjectDetailPage.tsx'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.React, esModuleInterop: true }
}).outputText

// Run the page's hooks and callbacks without a DOM or additional test dependencies.
function mountPage(records) {
  const hooks = []
  const timers = new Map()
  const queries = []
  let cursor = 0
  let dirty = true
  let pendingEffects = []
  let tree
  const project = { id: 'project', name: 'Project', status: 'completed', clips: records, collections: [] }
  const store = {
    currentProject: project,
    setCurrentProject(value) { store.currentProject = value; dirty = true },
    upsertProject() {}
  }
  const react = {
    ...React,
    useState(initial) {
      const index = cursor++
      if (!hooks[index]) hooks[index] = { value: initial }
      return [hooks[index].value, (value) => {
        const next = typeof value === 'function' ? value(hooks[index].value) : value
        if (!Object.is(hooks[index].value, next)) { hooks[index].value = next; dirty = true }
      }]
    },
    useEffect(callback, deps) {
      const index = cursor++
      const previous = hooks[index]
      if (!previous || deps.some((value, i) => !Object.is(value, previous.deps[i]))) {
        pendingEffects.push(() => {
          previous?.cleanup?.()
          hooks[index] = { deps, cleanup: callback() }
        })
      }
    }
  }
  const api = {
    async getProject() { return project },
    async getCollections() { return [] },
    async getProcessingStatus() { return {} },
    getClipVideoUrl() { return '/api/v1/projects/project/clips/video' },
    async getClips(_id, params) {
      if (!params) return records.map((clip) => ({ ...clip }))
      queries.push({ ...params })
      const matches = records.filter((clip) => (
        (!params.search || `${clip.title} ${clip.description || ''}`.toLowerCase().includes(params.search.toLowerCase())) &&
        (!params.status || clip.status === params.status) &&
        (params.min_score === undefined || clip.final_score >= params.min_score)
      ))
      return matches.map((clip) => ({ ...clip }))
    }
  }
  const exports = {}
  vm.runInNewContext(source, {
    exports,
    console: { log() {}, error() {} },
    window: {
      setTimeout(callback, delay) { const id = {}; timers.set(id, { callback, delay }); return id },
      clearTimeout(id) { timers.delete(id) }
    },
    require(name) {
      if (name === 'react') return react
      if (name === 'react-router-dom') return { useParams: () => ({ id: 'project' }), useNavigate: () => () => {} }
      if (name === 'antd') return {
        Layout: { Content: 'Content' }, Typography: { Title: 'Title', Text: 'Text' },
        Card: 'Card', Button: 'Button', Space: 'Space', Alert: 'Alert', Spin: 'Spin', Empty: 'Empty',
        message: { success() {}, error() {} }
      }
      if (name === '@ant-design/icons') return { ArrowLeftOutlined: 'Arrow', PlayCircleOutlined: 'Play', PlusOutlined: 'Plus' }
      if (name === '../store/useProjectStore') return { useProjectStore: () => store }
      if (name === '../services/api') return { projectApi: api }
      if (name === '../hooks/useCollectionVideoDownload') return { useCollectionVideoDownload: () => ({}) }
      if (name === '../components/ProjectTaskManager') return { ProjectTaskManager: 'ProjectTaskManager' }
      if (name.startsWith('../components/')) return { __esModule: true, default: name.split('/').at(-1) }
      throw new Error(`Unexpected dependency: ${name}`)
    }
  })
  return {
    queries,
    store,
    async settle() {
      for (let attempt = 0; attempt < 20; attempt += 1) {
        if (dirty) {
          dirty = false
          cursor = 0
          pendingEffects = []
          tree = exports.default()
          pendingEffects.forEach((effect) => effect())
        }
        await new Promise((resolve) => setImmediate(resolve))
        if (!dirty) return
      }
      throw new Error('Page did not settle')
    },
    find(type) {
      const matches = []
      function visit(node) {
        if (Array.isArray(node)) { node.forEach(visit); return }
        if (!node || typeof node !== 'object') return
        if (node.type === type) matches.push(node)
        visit(node.props?.children)
      }
      visit(tree)
      return matches
    },
    debounceSearch() {
      assert.equal(timers.size, 1)
      const timer = [...timers.values()][0]
      assert.equal(timer.delay, 300)
      timers.clear()
      timer.callback()
    }
  }
}

for (const stillMatches of [false, true]) {
  test(`saved title refetches current query (${stillMatches ? 'description still matches' : 'no longer matches'})`, async () => {
    const records = [
      { id: 'a', title: 'Alpha', description: stillMatches ? 'Alpha description' : '', status: 'completed', final_score: 9 },
      { id: 'b', title: 'Beta', status: 'completed', final_score: 8 },
      { id: 'c', title: 'Alpha low', status: 'failed', final_score: 1 }
    ]
    const page = mountPage(records)
    await page.settle()
    page.find('input')[0].props.onChange({ target: { value: 'Alpha' } })
    await page.settle()
    page.debounceSearch()
    const [status, minimum, sortBy, sortOrder] = page.find('select')
    status.props.onChange({ target: { value: 'completed' } })
    minimum.props.onChange({ target: { value: '8' } })
    sortBy.props.onChange({ target: { value: 'duration' } })
    sortOrder.props.onChange({ target: { value: 'asc' } })
    await page.settle()
    assert.equal(page.find('ClipCard').length, 1)
    const savedTitleCallback = page.find('ClipCard')[0].props.onClipUpdate
    const before = page.queries.length

    records[0].title = 'Renamed'
    records[0].generated_title = 'Server title after save'
    savedTitleCallback('a', { title: 'Renamed' })
    await page.settle()

    assert.equal(page.queries.length, before + 1, 'saving must trigger a server query')
    assert.deepEqual(JSON.parse(JSON.stringify(page.queries.at(-1))), {
      search: 'Alpha', status: 'completed', min_score: 8, sort_by: 'duration', sort_order: 'asc'
    })
    const cards = page.find('ClipCard')
    assert.equal(cards.length, stillMatches ? 1 : 0)
    if (stillMatches) assert.equal(cards[0].props.clip.generated_title, 'Server title after save')
    else assert.equal(page.find('Empty').length, 1)
    assert.equal(page.store.currentProject.clips.length, 3, 'collections retain the full clip list')
    assert.equal(page.store.currentProject.clips.find((clip) => clip.id === 'a').title, 'Renamed')
  })
}
