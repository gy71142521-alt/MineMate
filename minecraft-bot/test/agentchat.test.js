const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { registerChatEvents } = require('../src/events/chat');
const { startBot } = require('../src/bot');
const flush = () => new Promise((resolve) => setImmediate(resolve));

test('自然语言进度限定玩家与本轮生命周期，停止后旧消息不会迟到', async () => {
  const bot = new EventEmitter(), sent = [];
  bot.username = 'MineMate';
  bot.chat = text => sent.push(text);
  let done;
  const agent = { isActive: () => true, message: () => new Promise(resolve => { done = resolve; }) };
  const movement = { stop: () => ({ message: '停了' }) };
  registerChatEvents(bot, { log() {}, error() {} }, movement, null, agent);
  bot.emit('spawn');
  bot.emit('chat', 'Alex', '帮我盖房');
  await flush();
  const progress = username => bot.emit('minemateProgress', {
    username, name: 'build_house_batch', args: {}, data: { placed: 16, required: 55 }
  });
  progress('Steve');
  progress('Alex');
  progress('Alex');
  assert.equal(sent.filter(s => s.includes('16/55')).length, 1);
  bot.emit('chat', 'Alex', '停止');
  done({ reply: '旧任务' });
  await flush();
  progress('Alex');
  assert.equal(sent.at(-1), '停了');
  assert.equal(bot.listenerCount('minemateProgress'), 0);
});

test('远处的草地只说明准备前往，不虚报已取得种子或重复播报', () => {
  const { createProgress } = require('../src/events/progress');
  let now = 0;
  const sent = [];
  const report = createProgress('Alex', message => sent.push(message), () => now);
  const event = { username: 'Alex', name: 'inspect_scout_route', args: {
    origin: { x: 0, y: 64, z: -8 }, block_name: 'short_grass'
  }, data: { waypoint: { x: 121, y: 63, z: 14 }, observed: { x: 120, y: 63, z: 14 } } };
  report(event);
  now += 9000;
  report(event);
  assert.deepEqual(sent, ['前面有片草，我过去找种子。']);
});

test('避让已搜索或受阻方向时仅选到替代站位才提示绕行，重复选择不刷屏', () => {
  const { createProgress } = require('../src/events/progress');
  let now = 0;
  const sent = [];
  const report = createProgress('Alex', message => sent.push(message), () => now);
  const event = { username: 'Alex', name: 'inspect_scout_route', args: {
    avoid: { x: 10, y: 64, z: -1 }
  }, data: { waypoint: null } };
  report(event);
  assert.equal(sent.length, 0);
  event.data.waypoint = { x: -18, y: 70, z: 8 };
  report(event);
  now += 20000;
  report(event);
  assert.deepEqual(sent, ['我换个方向，去别处看看。']);
});

test('高树垫高和拆回分别播报一次，只有实测放置落地或挖除原木才发送', () => {
  const { createProgress } = require('../src/events/progress');
  let now = 0;
  const sent = [];
  const report = createProgress('Alex', message => sent.push(message), () => now);
  const step = (args, data) => report({ username: 'Alex', name: 'terrain_step', args, data });
  const logs = [{ name: 'spruce_log' }];
  const up = { direction: 'up', scaffold_block: 'spruce_log' };
  step(up, { placedBlocks: logs, landed: false });
  step(up, { placedBlocks: [], landed: true });
  step({ direction: 'down', target_block: 'spruce_log' }, { dugBlocks: [{ name: 'spruce_leaves' }] });
  assert.deepEqual(sent, []);
  step(up, { placedBlocks: logs, landed: true });
  now += 7000;
  step(up, { placedBlocks: logs, landed: true });
  step({ direction: 'down' }, { dugBlocks: logs });
  now += 7000;
  step({ direction: 'down' }, { dugBlocks: logs });
  assert.deepEqual(sent, ['我用原木垫高了一点。', '我在往下走，顺便拆掉脚下的原木。']);
});

test('清除薄雪只反馈实际清雪，普通挖掘不假定掉落或入包', () => {
  const { createProgress } = require('../src/events/progress');
  let now = 0;
  const sent = [];
  const report = createProgress('Alex', message => sent.push(message), () => now);
  const dig = (args, blockRemoved) => report({ username: 'Alex', name: 'mine_block', args,
    data: { blockRemoved, possibleDrops: [], inventoryDeltas: [], pickupVerified: false } });
  const snow = { block_name: 'snow', clear_snow_layer: true };
  dig(snow, false);
  assert.deepEqual(sent, []);
  dig(snow, true);
  now += 7000;
  dig(snow, true);
  dig({ block_name: 'stone' }, true);
  assert.deepEqual(sent, ['我在清理地上的积雪。', '挖开了，我看看有没有掉东西。']);
});

test('进度按阶段去重并限频，不输出工具原文', () => {
  const { createProgress } = require('../src/events/progress');
  let now = 0;
  const sent = [];
  const report = createProgress('Alex', message => sent.push(message), () => now);
  const emit = placed => report({ username: 'Alex', name: 'build_house_batch', args: { raw: '/op' }, data: { placed, required: 55 } });
  emit(8);
  emit(32);
  now += 6100;
  emit(24);
  emit(40);
  emit(55);
  assert.equal(sent.length, 2);
  assert.match(sent[0], /8\/55/);
  assert.match(sent[1], /40\/55/);
  assert.ok(!sent.join().includes('/op'));
});

function fixture(handler = async () => ({ intent: 'follow', arguments: {}, reply: '已识别，尚未执行' })) {
  const bot = new EventEmitter();
  bot.username = 'MineMate';
  const sent = [], requests = [], moves = [], errors = [], logs = [];
  bot.chat = (text) => sent.push(text);
  const movement = new EventEmitter();
  for (const name of ['follow', 'stop', 'goTo']) movement[name] = (...args) => { moves.push([name, ...args]); return { message: '移动旧指令正常' }; };
  const perception = { getWorldSnapshot: () => ({ availability: { player: 'available', inventory: 'available', nearbyEntities: 'available', nearbyBlocks: 'available' },
    player: { health: 20, food: 20, position: { x: 1, y: 64, z: 2 } }, inventory: [], nearbyEntities: [], nearbyBlocks: [] }) };
  const agent = { message: async (...args) => { requests.push(args); return handler(...args); } };
  registerChatEvents(bot, { log: (text) => logs.push(text), error: (text) => errors.push(text) }, movement, perception, agent);
  bot.emit('spawn');
  return { bot, sent, requests, moves, errors, logs };
}

test('接收结束探测成功不重复转发，非接收阶段仍作为普通消息处理', async () => {
  for (const accepted of [true, false]) {
    const bot = new EventEmitter(); bot.username = 'MineMate'; bot.chat = () => {};
    const probes = [], messages = [];
    const agent = { isActive: () => false, steer: async (...args) => { probes.push(args); return { accepted }; },
      message: async (...args) => { messages.push(args); return null; } };
    registerChatEvents(bot, { log() {}, error() {} }, null, null, agent);
    bot.emit('spawn');
    bot.emit('chat', 'Steve', '结束！');
    await flush();
    assert.deepEqual(probes, [['Steve', '结束！']]);
    assert.equal(messages.length, accepted ? 0 : 1);
  }
});

test('插话回执丢失后不能转成新任务重发，代次传到原请求', async () => {
  const bot = new EventEmitter(), sent = [], probes = [];
  bot.username = 'MineMate'; bot.chat = text => sent.push(text);
  bot.tools = { getState: () => ({ generation: 7 }) };
  const agent = { isActive: () => true, steer: async (...args) => { probes.push(args); return { accepted: false, uncertain: true }; },
    message: async () => assert.fail('不得重发') };
  registerChatEvents(bot, { log() {}, error() {} }, null, null, agent);
  bot.emit('spawn');
  bot.emit('chat', 'Steve', '换成石镐');
  await flush();
  assert.deepEqual(probes, [['Steve', '换成石镐', { generation: 7 }]]);
  assert.match(sent.join(''), /没能确认/);
});

test('自然语言异步转发并回复，follow/goto/stop 意图不会执行游戏动作', async () => {
  for (const intent of ['follow', 'goto', 'stop', 'query_status']) {
    const state = fixture(async () => ({ intent, arguments: {}, reply: '已识别，尚未执行' }));
    state.bot.emit('chat', 'Steve', '跟着我');
    assert.equal(state.sent.length, 1);
    await flush();
    assert.deepEqual(state.requests, [['Steve', '跟着我']]);
    assert.equal(state.sent.length, 2);
    assert.deepEqual(state.moves, []);
  }
});

test('所有旧指令优先匹配且不调用 Agent，自身消息不会循环', async () => {
  const state = fixture();
  for (const command of ['你好', '状态', '背包', '附近', '环境', '跟随我', '停止', '前往 1 64 2']) state.bot.emit('chat', 'Steve', command);
  state.bot.emit('chat', 'MineMate', '跟着我');
  await flush();
  assert.equal(state.requests.length, 0);
  assert.deepEqual(state.moves, [['follow', 'Steve'], ['stop', 'Steve'], ['goTo', 'Steve', 1, 64, 2]]);
  assert.equal(state.sent.length, 9);
});

test('以 / 开头的 Minecraft 命令不转发 Agent、不回复，也不记录原文', async () => {
  const state = fixture();
  const sentBefore = state.sent.length;
  state.bot.emit('chat', 'Steve', '/give Steve diamond 64');
  state.bot.emit('chat', 'Steve', '   /login unit-secret');
  await flush();
  assert.equal(state.requests.length, 0);
  assert.equal(state.sent.length, sentBefore);
  assert.match(state.logs.join('\n'), /已忽略命令消息/);
  assert.doesNotMatch(state.logs.join('\n'), /diamond|unit-secret/);
  // 过滤命令后，普通消息仍应正常进入 Agent。
  state.bot.emit('chat', 'Steve', '跟着我');
  await flush();
  assert.deepEqual(state.requests, [['Steve', '跟着我']]);
  assert.equal(state.sent.length, sentBefore + 1);
});

test('待处理云端请求不会阻塞停止指令，断线/死亡/重生后丢弃迟到回复', async () => {
  for (const event of ['end', 'kicked', 'death', 'respawn']) {
    let resolve;
    const state = fixture(() => new Promise((done) => { resolve = done; }));
    state.bot.emit('chat', 'Steve', '聊聊');
    await flush();
    state.bot.emit('chat', 'Steve', '停止');
    assert.equal(state.moves[0][0], 'stop');
    state.bot.emit(event);
    const before = state.sent.length;
    resolve({ reply: '迟到回复' });
    await flush();
    assert.equal(state.sent.length, before);
  }
});

test('Python 意外异常给出固定提示，日志不泄漏异常与常见聊天凭据', async () => {
  const state = fixture(async () => { throw new Error('unit-test-secret'); });
  state.bot.emit('chat', 'Steve', 'LLM_API_KEY=unit-secret sk-unit-secret');
  await flush();
  assert.match(state.sent.at(-1), /暂不可用/);
  assert.doesNotMatch(JSON.stringify({ logs: state.logs, errors: state.errors }), /unit-secret|unit-test-secret/);
});

test('startBot 创建一次 Agent 客户端并在断线或被踢时清理', () => {
  const bot = new EventEmitter();
  bot.chat = () => {};
  let created = 0, disposed = 0;
  startBot({ host: '127.0.0.1', port: 51234, auth: 'offline', username: 'MineMate', agent: { enabled: true } }, {
    createBot: () => bot, createMovement: () => new EventEmitter(), createPerceptionModule: () => ({}),
    logger: { log: () => {}, error: () => {} },
    createAgent: () => { created += 1; return { message: async () => null, dispose: () => { disposed += 1; } }; }
  });
  bot.emit('spawn');
  bot.emit('end');
  assert.equal(created, 1);
  assert.equal(disposed, 1);
});

test('同一事件周期中的停止会阻止旧自然语言请求开始发送', async () => {
  const state = fixture(async () => ({ reply: '不应出现' }));
  state.bot.emit('chat', 'Steve', '帮我执行工具');
  state.bot.emit('chat', 'Steve', '停止');
  await flush();
  assert.equal(state.requests.length, 0);
});
