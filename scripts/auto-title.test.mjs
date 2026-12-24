import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import { test } from 'node:test'
import ts from 'typescript'

const sourceUrl = new URL('../plugins/auto-title/extension.ts', import.meta.url)
const source = await readFile(sourceUrl, 'utf8')
const { outputText } = ts.transpileModule(source, {
  fileName: 'extension.ts',
  compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022, verbatimModuleSyntax: true },
})
const { activate } = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)

const modelSelection = { providerId: 'provider-1', modelId: 'reasoning-model' }
const modelOutput = text => ({ text, model: modelSelection })
const truncatedError = () => Object.assign(new Error('EXTENSION_MODEL_TRUNCATED'), { code: 'EXTENSION_MODEL_TRUNCATED' })

async function createHarness({ generateText } = {}) {
  let stored
  let action
  const configuration = { enabled: true, updateOnGoalChange: false, model: modelSelection }
  const context = {
    configuration: {
      get: async () => configuration,
      onChange: () => ({ dispose() {} }),
    },
    conditions: { register: () => ({ dispose() {} }) },
    storage: {
      get: async () => stored,
      set: async (value) => { stored = value },
    },
    agent: {
      registerAction: (id, execute) => {
        assert.equal(id, 'lexora.auto-title.generate')
        action = execute
        return { dispose() {} }
      },
    },
  }
  await activate(context)
  assert.equal(typeof action, 'function')

  const task = { id: 'task-1', title: '新任务', titleSource: 'fallback' }
  const messages = [
    { role: 'user', text: '帮我整理本周的合同审查要点' },
    { role: 'assistant', text: '可以从主体、价款、违约责任和争议解决四方面整理。' },
  ]
  const modelCalls = []
  const renames = []
  const run = causeType => action({
    cause: { type: causeType },
    task: {
      get: async () => ({ ...task }),
      messages: async () => messages.map(message => ({ ...message })),
      rename: async (input) => {
        renames.push(input)
        task.title = input.title
        task.titleSource = 'generated'
        return { applied: true }
      },
    },
    models: {
      generateText: async (input, preferences) => {
        modelCalls.push({ input, preferences })
        return generateText(input, modelCalls.length)
      },
    },
  })

  return {
    run,
    modelCalls,
    renames,
    stored: () => stored,
    // Record a fallback-title task as pending for first-turn naming without calling the model.
    async seedPending() {
      const result = await run('task:created')
      assert.equal(result.status, 'skipped')
      assert.equal(modelCalls.length, 0)
      assert.deepEqual(stored.pendingTasks, [task.id])
    },
  }
}

test('first naming succeeds with one 2048-token request using reasoning off and clears pending', async () => {
  const harness = await createHarness({ generateText: async () => modelOutput('合同审查要点整理') })
  await harness.seedPending()

  const result = await harness.run('task:turn:completed')
  assert.deepEqual(result, { status: 'completed', message: '标题已更新为「合同审查要点整理」' })
  assert.equal(harness.modelCalls.length, 1)
  assert.equal(harness.modelCalls[0].input.maxTokens, 2048)
  assert.deepEqual(harness.modelCalls[0].preferences, { reasoning: 'off' })
  assert.deepEqual(harness.modelCalls[0].input.model, modelSelection)
  assert.deepEqual(harness.renames, [{ title: '合同审查要点整理' }])
  assert.deepEqual(harness.stored().pendingTasks, [])
})

test('EXTENSION_MODEL_TRUNCATED retries once with 4096 and identical remaining parameters', async () => {
  const harness = await createHarness({
    generateText: async (input, callNumber) => {
      if (callNumber === 1)
        throw Object.assign(new Error(`provider failed: EXTENSION_MODEL_TRUNCATED (limit ${input.maxTokens})`), { code: 'EXTENSION_MODEL_TRUNCATED' })
      return modelOutput('整理本周合同审查要点')
    },
  })
  await harness.seedPending()

  const result = await harness.run('task:turn:completed')
  assert.equal(result.status, 'completed')
  assert.equal(harness.modelCalls.length, 2)
  assert.deepEqual(harness.modelCalls.map(call => call.input.maxTokens), [2048, 4096])
  assert.deepEqual(harness.modelCalls[0].preferences, { reasoning: 'off' })
  assert.deepEqual(harness.modelCalls[1].preferences, { reasoning: 'off' })
  const { maxTokens: firstMax, ...firstRest } = harness.modelCalls[0].input
  const { maxTokens: secondMax, ...secondRest } = harness.modelCalls[1].input
  assert.equal(firstMax, 2048)
  assert.equal(secondMax, 4096)
  assert.deepEqual(secondRest, firstRest)
  assert.deepEqual(harness.renames, [{ title: '整理本周合同审查要点' }])
  assert.deepEqual(harness.stored().pendingTasks, [])
})

test('two truncations return skipped without throwing or renaming, keep pending for a later turn', async () => {
  let shouldTruncate = true
  const harness = await createHarness({
    generateText: async () => {
      if (shouldTruncate)
        throw truncatedError()
      return modelOutput('后续回合生成的标题')
    },
  })
  await harness.seedPending()

  const result = await harness.run('task:turn:completed')
  assert.equal(result.status, 'skipped')
  assert.equal(typeof result.message, 'string')
  assert.ok(result.message.length > 0)
  assert.equal(harness.modelCalls.length, 2)
  assert.deepEqual(harness.modelCalls.map(call => call.input.maxTokens), [2048, 4096])
  assert.equal(harness.renames.length, 0)
  assert.deepEqual(harness.stored().pendingTasks, ['task-1'])

  shouldTruncate = false
  harness.modelCalls.length = 0
  const later = await harness.run('task:turn:completed')
  assert.equal(later.status, 'completed')
  assert.equal(harness.modelCalls.length, 1)
  assert.equal(harness.modelCalls[0].input.maxTokens, 2048)
  assert.deepEqual(harness.renames, [{ title: '后续回合生成的标题' }])
  assert.deepEqual(harness.stored().pendingTasks, [])
})

test('non-truncation EXTENSION_MODEL_FAILED is not retried and is rethrown unchanged', async () => {
  const failure = Object.assign(new Error('EXTENSION_MODEL_FAILED'), { code: 'EXTENSION_MODEL_FAILED' })
  const harness = await createHarness({
    generateText: async () => { throw failure },
  })
  await harness.seedPending()

  await assert.rejects(harness.run('task:turn:completed'), error => error === failure)
  assert.equal(harness.modelCalls.length, 1)
  assert.equal(harness.modelCalls[0].input.maxTokens, 2048)
  assert.equal(harness.renames.length, 0)
  assert.deepEqual(harness.stored().pendingTasks, ['task-1'])
})
