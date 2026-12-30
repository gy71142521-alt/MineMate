const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { createAgentClient, progressReply } = require('../src/agentclient');
const { registerChatEvents } = require('../src/events/chat');

const flush = () => new Promise(resolve => setImmediate(resolve));
const data = (overrides = {}) => ({ enabled: true, active: true, task: {
  status: 'running', phase: 'executing', current_operation: { kind: 'skill', name: 'craft_item' },
  total_steps: 3, verified_steps: 1, total_skill_steps: 2, verified_skill_steps: 1, uncertain: false, ...overrides
} });
const response = value => new Response(JSON.stringify({ success: true, error: null, data: value }));
const logger = { log() {}, error() {} };

test('进度查询走独立GET，不占用在途自然语言请求或调用次数', async () => {
  const calls = [];
  let release;
  const client = createAgentClient({ maxConcurrent: 1, requestsPerMinute: 1 }, { logger,
    fetchImpl: async (url, options) => {
      calls.push({ url, options });
      if (options.method === 'GET') return response(data());
      return new Promise(resolve => { release = () => resolve(response({ intent: 'conversation', arguments: {}, reply: '完成' })); });
    }
  });
  const pending = client.message('Steve', '做木镐');
  assert.equal(client.isActive('Steve'), true);
  const progress = await client.progress('Steve');
  assert.match(progress.reply, /技能 craft_item/);
  assert.match(progress.reply, /已核验 Skill 步骤 1\/2/);
  assert.equal(client.isActive('Steve'), true);
  assert.equal(calls[1].url, 'http://127.0.0.1:8000/api/agent/runtime/Steve');
  assert.equal(calls[1].options.body, undefined);
  release();
  await pending;
});

test('进度格式区分等待、失败、完成、未知和未确认，不虚报百分比', () => {
  assert.match(progressReply(data({ status: 'waiting_player', current_operation: null })), /等你补充/);
  assert.match(progressReply({ ...data({ status: 'failed' }), active: false }), /未完成/);
  assert.match(progressReply({ ...data({ status: 'completed' }), active: false }), /已完成/);
  assert.match(progressReply({ enabled: true, active: false, task: null }), /没有可查询/);
  assert.match(progressReply({ enabled: false, active: false, task: null }), /未启用/);
  assert.match(progressReply(data({ uncertain: true })), /未确认/);
  assert.doesNotMatch(progressReply(data()), /%|百分比/);
  assert.throws(() => progressReply(data({ verified_steps: 4 })));
  assert.throws(() => progressReply(data({ current_operation: { kind: 'skill', name: '/kill' } })));
});

test('Skill计数只使用Skill分母，无Skill或旧版零计数时不显示误导比例', () => {
  assert.match(progressReply(data()), /已核验 Skill 步骤 1\/2/);
  assert.doesNotMatch(progressReply(data()), /1\/3|计划步骤已核验/);
  const textOnly = progressReply(data({ total_skill_steps: 0, verified_skill_steps: 0, verified_steps: 0 }));
  assert.match(textOnly, /正在执行/);
  assert.doesNotMatch(textOnly, /步骤|0\//);
  const old = data();
  delete old.task.total_skill_steps;
  delete old.task.verified_skill_steps;
  assert.match(progressReply(old), /已核验 Skill 步骤 1 个/);
  assert.doesNotMatch(progressReply(old), /1\/3/);
  old.task.verified_steps = 0;
  assert.doesNotMatch(progressReply(old), /步骤|0\//);
  for (const counts of [
    { total_skill_steps: 1, verified_skill_steps: 2 },
    { total_skill_steps: 4 }, { verified_skill_steps: -1 }, { verified_skill_steps: true },
    { total_skill_steps: 2.5 }, { verified_skill_steps: 2 }
  ]) assert.throws(() => progressReply(data(counts)));
});

test('进度查询失败不回显服务端内容，非法请求和超量查询被限制', async () => {
  const failures = [async () => { throw Error('unit-secret'); }, async () => new Response('invalid'),
    async () => new Response('x'.repeat(17000)), async () => new Response('unit-secret', { status: 503 })];
  for (const fetchImpl of failures) {
    const client = createAgentClient({}, { logger, fetchImpl });
    const result = await client.progress('Steve');
    assert.match(result.reply, /查不到/);
    assert.doesNotMatch(result.reply, /unit-secret/);
  }
  let count = 0, now = 0;
  const client = createAgentClient({}, { logger, clock: () => now, fetchImpl: async () => {
    count += 1; return response(data());
  } });
  assert.equal(await client.progress('../secret'), null);
  await client.progress('Steve');
  assert.equal(await client.progress('Steve'), null);
  now = 1001;
  await client.progress('Steve');
  assert.equal(count, 2);
});

test('进度超时与断线清理有界，不影响其它请求', async () => {
  const fetchImpl = (_url, { signal }) => new Promise((_resolve, reject) => {
    signal.addEventListener('abort', () => reject(new Error('aborted')), { once: true });
  });
  const client = createAgentClient({}, { logger, fetchImpl, progressTimeout: 10 });
  assert.match((await client.progress('Steve')).reply, /查不到/);
  const closing = createAgentClient({}, { logger, fetchImpl });
  const pending = closing.progress('Steve');
  closing.dispose();
  assert.equal(await pending, null);
  assert.equal(await closing.progress('Steve'), null);
});

test('任务进度聊天优先于插话和LLM，不中止移动，断线后不发送迟到回复', async () => {
  const bot = new EventEmitter(), sent = [];
  bot.username = 'MineMate'; bot.chat = text => sent.push(text);
  let resolve, queries = 0;
  const agent = {
    isActive: () => true,
    message: () => assert.fail('不调用LLM'),
    steer: () => assert.fail('不插话'),
    cancel: () => assert.fail('不取消任务'),
    progress: async username => {
      assert.equal(username, 'Steve'); queries += 1;
      return new Promise(done => { resolve = done; });
    }
  };
  registerChatEvents(bot, logger, { stop: () => assert.fail('不停止移动') }, null, agent);
  bot.emit('spawn');
  bot.emit('chat', 'Steve', '任务进度');
  await flush();
  resolve({ reply: '正在合成' });
  await flush();
  assert.equal(sent.at(-1), '正在合成');
  bot.emit('chat', 'MineMate', '任务进度');
  assert.equal(queries, 1);
  bot.emit('chat', 'Steve', '任务进度');
  await flush();
  bot.emit('end');
  resolve({ reply: '迟到回复' });
  await flush();
  assert.equal(sent.includes('迟到回复'), false);
});
