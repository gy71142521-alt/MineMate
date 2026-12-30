const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { createAgentClient } = require('../src/agentclient');
const { startBot } = require('../src/bot');

const logger = { log() {}, error() {} };
const messageResponse = () => new Response(JSON.stringify({ success: true, error: null,
  data: { intent: 'conversation', arguments: {}, reply: '完成' } }));
const steerResponse = () => new Response(JSON.stringify({ success: true, error: null,
  data: { accepted: true } }));
const flush = () => new Promise(resolve => setImmediate(resolve));

test('取消玩家同时取消消息、插话和查询，迟到回执不被误当送达，也不影响其他玩家', async () => {
  const pending = [];
  const client = createAgentClient({}, { logger, fetchImpl: (url, options) => new Promise(resolve => {
    pending.push({ url, options, resolve }); // Deliberately ignore abort to emulate a late response.
  }) });
  const steve = client.message('Steve', '旧任务');
  const alex = client.message('Alex', '另一任务');
  const steveSteer = client.steer('Steve', '旧插话');
  const alexSteer = client.steer('Alex', '另一插话');
  const progress = client.progress('Steve');
  client.cancel('STEVE');
  for (const request of pending) {
    const body = request.options.body ? JSON.parse(request.options.body) : { player: 'Steve' };
    assert.equal(request.options.signal.aborted, body.player === 'Steve');
    request.resolve(request.url.endsWith('/steer') ? steerResponse() : messageResponse());
  }
  assert.equal(await steve, null);
  assert.equal(await progress, null);
  assert.deepEqual(await steveSteer, { accepted: false });
  assert.equal((await alexSteer).accepted, true);
  assert.match((await alex).reply, /完成/);
  client.dispose();
});

test('生命周期cancelAll清理所有在途请求，恢复后同一客户端可以重新接收任务', async () => {
  let pending = [], hold = true;
  const client = createAgentClient({}, { logger, fetchImpl: (url, options) => {
    if (!hold) return Promise.resolve(messageResponse());
    return new Promise(resolve => pending.push({ url, options, resolve }));
  } });
  const task = client.message('Steve', '旧任务');
  const steer = client.steer('Steve', '旧插话');
  client.cancelAll();
  assert.ok(pending.every(request => request.options.signal.aborted));
  for (const request of pending) request.resolve(request.url.endsWith('/steer') ? steerResponse() : messageResponse());
  assert.equal(await task, null);
  assert.deepEqual(await steer, { accepted: false });
  hold = false;
  assert.match((await client.message('Steve', '复活后的新任务')).reply, /完成/);
  client.dispose();
});

test('dispose后的迟到插话不能重新显示为accepted', async () => {
  let release;
  const client = createAgentClient({}, { logger, fetchImpl: () => new Promise(resolve => { release = resolve; }) });
  const task = client.steer('Steve', '结束');
  client.dispose();
  release(steerResponse());
  assert.deepEqual(await task, { accepted: false });
});

test('死亡、重生取消旧Agent请求；再次spawn才接收新聊天，旧回复不会发送', async () => {
  const bot = new EventEmitter();
  bot.username = 'MineMate';
  bot.entity = { position: { x: 0, y: 64, z: 0 } };
  bot.isAlive = true;
  const sent = [], releases = [];
  let cancellations = 0, messages = 0;
  bot.chat = text => sent.push(text);
  const movement = new EventEmitter();
  movement.stop = () => ({ ok: true, message: '停止' });
  const agent = { cancelAll() { cancellations += 1; }, dispose() {},
    message() { messages += 1; return new Promise(resolve => releases.push(resolve)); } };
  startBot({ host: '127.0.0.1', port: 25565, auth: 'offline', username: 'MineMate', agent: { enabled: true } }, {
    createBot: () => bot, createMovement: () => movement,
    createPerceptionModule: () => ({ getWorldSnapshot: () => ({}) }), createAgent: () => agent, logger
  });
  bot.emit('spawn');
  bot.emit('chat', 'Steve', '旧任务');
  await flush();
  assert.equal(messages, 1);
  const before = sent.length;
  bot.emit('death');
  bot.emit('chat', 'Steve', '死亡期间不要发给模型');
  bot.emit('respawn');
  bot.emit('chat', 'Steve', '尚未spawn不要发给模型');
  releases[0]({ reply: '迟到的旧任务回复' });
  await flush();
  assert.equal(messages, 1);
  assert.equal(sent.length, before);
  assert.equal(cancellations, 2);
  bot.emit('spawn');
  bot.emit('chat', 'Steve', '新任务');
  await flush();
  assert.equal(messages, 2);
  releases[1]({ reply: '新任务回复' });
  await flush();
  assert.equal(sent.at(-1), '新任务回复');
  bot.emit('end', 'test');
});
