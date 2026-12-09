const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const vm = require('node:vm')
const ts = require('typescript')

const source = ts.transpileModule(fs.readFileSync(path.join(__dirname, 'api.ts'), 'utf8'), {
  compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 }
}).outputText

function loadProjectApi(get) {
  const exports = {}
  const api = {
    get,
    defaults: {},
    interceptors: { request: { use() {} }, response: { use() {} } }
  }
  vm.runInNewContext(source, {
    exports,
    console,
    require(name) {
      if (name === 'axios') return { default: { create: () => api } }
      if (name === '../utils/errorHandler') return { errorHandler: { handleError() {} } }
      if (name === '../utils/apiConfig') return {
        apiConfigManager: { getBaseUrl: () => '/api/v1', addListener() {} }
      }
      throw new Error(`Unexpected dependency: ${name}`)
    }
  })
  return exports.projectApi
}

const records = Array.from({ length: 125 }, (_, index) => ({
  id: `clip-${index}`,
  title: `Clip ${index}`,
  start_time: 3661,
  end_time: 3721,
  duration: 60,
  score: index % 11,
  clip_metadata: { outline: 'Outline', content: ['Content'] }
}))

for (const count of [0, 20, 21, 125]) {
  test(`getClips returns all ${count} records without an explicit page`, async () => {
    const calls = []
    const projectApi = loadProjectApi(async (url, { params }) => {
      assert.equal(url, '/clips/')
      assert.equal(params.project_id, 'project')
      assert.equal(params.size, 100)
      calls.push(params.page)
      const start = (params.page - 1) * params.size
      return {
        items: records.slice(start, Math.min(start + params.size, count)),
        pagination: { has_next: start + params.size < count }
      }
    })
    const clips = await projectApi.getClips('project')
    assert.equal(clips.length, count)
    assert.deepEqual(Array.from(clips, (clip) => clip.id), records.slice(0, count).map((clip) => clip.id))
    assert.deepEqual(calls, count > 100 ? [1, 2] : [1])
    if (count) {
      assert.equal(clips[0].start_time, '01:01:01')
      assert.equal(clips[0].final_score, 0)
      assert.equal(clips[0].outline, 'Outline')
      assert.deepEqual(Array.from(clips[0].content), ['Content'])
    }
  })
}

test('getClips forwards all filters on every page and joins tag arrays', async () => {
  const options = {
    search: 'Alpha & 科技', tags: ['news', 'tech'], status: 'completed',
    min_score: 0, max_score: 10, sort_by: 'score', sort_order: 'asc', size: 20
  }
  const pages = []
  const projectApi = loadProjectApi(async (url, { params }) => {
    assert.equal(url, '/clips/')
    assert.deepEqual(JSON.parse(JSON.stringify(params)), {
      ...options, tags: 'news,tech', project_id: 'project', page: pages.length + 1
    })
    pages.push(params.page)
    return { items: [], pagination: { has_next: params.page === 1 } }
  })
  await projectApi.getClips('project', options)
  assert.deepEqual(pages, [1, 2])
})

test('an explicit page returns only that page, preserving string tags', async () => {
  let calls = 0
  const projectApi = loadProjectApi(async (_url, { params }) => {
    calls += 1
    assert.equal(params.page, 2)
    assert.equal(params.size, 20)
    assert.equal(params.tags, 'news,tech')
    assert.equal(params.sort_by, 'duration')
    assert.equal(params.sort_order, 'desc')
    return { items: records.slice(20, 40), pagination: { has_next: true } }
  })
  const clips = await projectApi.getClips('project', {
    page: 2, size: 20, tags: 'news,tech', sort_by: 'duration', sort_order: 'desc'
  })
  assert.equal(calls, 1)
  assert.deepEqual(Array.from(clips, (clip) => clip.id), records.slice(20, 40).map((clip) => clip.id))
})

test('a failed later page rejects instead of silently returning partial data', async () => {
  const failure = new Error('Page two failed')
  const projectApi = loadProjectApi(async (_url, { params }) => {
    if (params.page === 2) throw failure
    return { items: records.slice(0, 100), pagination: { has_next: true } }
  })
  await assert.rejects(projectApi.getClips('project'), (error) => error === failure)
})
