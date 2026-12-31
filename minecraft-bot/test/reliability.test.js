const test = require('node:test');
const assert = require('node:assert/strict');
const { Vec3 } = require('vec3');
const { fixture } = require('../test-support/physics');
const { correctPotionCodec } = require('../src/protocol');

test('767 的独立窗口字节向量含药水、泥土和空鼠标槽，读写一致且不改 768', async t => {
  const mc = require('minecraft-protocol');
  const md = require('minecraft-data');
  const newer = JSON.stringify(md('1.21.3').protocol.types.SlotComponent);
  correctPotionCodec();
  assert.equal(correctPotionCodec(), false);
  assert.equal(JSON.stringify(md('1.21.3').protocol.types.SlotComponent), newer);
  // 窗口 1、state 1、63 槽；物品 1158、组件 31、药水 ID 3、无颜色和效果，下一槽泥土。
  const wire = Buffer.concat([Buffer.from('1301013f01860901001f01030000011c0000', 'hex'), Buffer.alloc(62)]);
  const options = { version: '1.21.1', state: 'play' };
  const decoded = mc.createDeserializer(options).parsePacketBuffer(wire).data;
  assert.equal(decoded.name, 'window_items');
  assert.equal(decoded.params.items[0].components[0].data.potionId, 3);
  assert.equal(decoded.params.items[1].itemId, 28);
  assert.deepEqual(mc.createSerializer({ ...options, isServer: true }).createPacketBuffer(decoded), wire);
  const Item = require('prismarine-item')('1.21.1');
  const f = fixture(t);
  f.set('barrel', 2, 64, 0);
  f.bot.openContainer = async () => (f.bot.currentWindow = {
    slots: decoded.params.items.map(i => Item.fromNotch(i)), inventoryStart: 27, inventoryEnd: 63
  });
  f.bot.closeWindow = () => { f.bot.currentWindow = null; };
  const result = await f.run('open_container', { position: { x: 2, y: 64, z: 0 } });
  assert.equal(result.data?.status, 'completed', JSON.stringify(result.error));
  assert.deepEqual(result.data.items.map(i => i.name), ['splash_potion', 'dirt']);
  assert.equal(f.bot.currentWindow, null);
});

test('真实 A* 在隔墙台阶寻找可到达站位；封闭区域找不到安全站位，不动不挖', async t => {
  const f = fixture(t), position = { x: 5, y: 65, z: 0 };
  f.set('crafting_table', 5, 65, 0);
  for (let z = -1; z <= 1; z++) {
    f.set('stone', 2, 64, z);
    f.set('stone', 2, 65, z);
    f.set('stone', 4, 64, z);
  }
  const result = await f.run('find_interaction_positions', { position });
  assert.ok(result.data?.candidates.some(c => c.pathStatus === 'route_found'), JSON.stringify(result));
  assert.ok(result.data.probed <= 6);
  assert.equal(f.bot.pathfinder.goal, null);
  for (let x = 4; x <= 6; x++) for (let y = 64; y <= 66; y++) for (let z = -1; z <= 1; z++) {
    if (x !== 5 || y !== 65 || z !== 0) f.set('stone', x, y, z);
  }
  const sealed = await f.run('find_interaction_positions', { position });
  assert.equal(sealed.data.reason, 'NO_SAFE_STAND');
  assert.equal(sealed.data.candidates.length, 0);
  assert.equal(f.digs.length + f.placements.length, 0);
});

test('真实 A* 无法钻进低枝时，走到相邻落脚点拾取同一件原木', async t => {
  const f = fixture(t), { bot, inventory } = f;
  f.set('oak_leaves', 4, 65, 0);
  const position = new Vec3(4.125, 64, 0.72);
  bot.entities[2] = { id: 2, isValid: true, position, getDroppedItem: () => ({ name: 'oak_log' }) };
  const goals = [];
  bot.on('goal_updated', goal => { if (goal) goals.push(goal.x); });
  const result = await f.drive(f.run('collect_item', { item_name: 'oak_log', entity_id: 2 }), {
    onTick: async () => {
      if (bot.entities[2] && bot.entity.position.distanceTo(position) < 1.15) {
        inventory.push({ name: 'oak_log', count: 1 });
        delete bot.entities[2];
      }
      // 首次路径失败到 200ms 轮询之间按实际物理帧速率推进。
      await new Promise(resolve => setTimeout(resolve, 50));
    }
  });
  assert.equal(result.data?.collected, 1, JSON.stringify(result));
  assert.equal(result.data.entityId, 2);
  assert.deepEqual(goals, [4, 3]);
  assert.equal(f.digs.length + f.placements.length, 0);
  assert.equal(bot.pathfinder.goal, null);
});

test('真实 A* 深坑里的物品不可达，反馈实体位置且不修路，不残留监听', async t => {
  const f = fixture(t), { bot } = f;
  for (let y = 61; y <= 63; y++) f.set('air', 4, y, 0);
  bot.entities[2] = { id: 2, isValid: true, position: new Vec3(4.5, 61, .5),
    getDroppedItem: () => ({ name: 'oak_log' }) };
  const before = bot.listenerCount('path_update');
  const result = await f.drive(f.run('collect_item', { item_name: 'oak_log', entity_id: 2 }),
    { onTick: () => new Promise(resolve => setTimeout(resolve, 5)) });
  assert.equal(result.error?.code, 'ITEM_UNREACHABLE', JSON.stringify(result));
  assert.equal(result.error.details.position.y, 61);
  assert.equal(result.error.details.stillPresent, true);
  assert.equal(bot.listenerCount('path_update'), before);
  assert.equal(bot.pathfinder.goal, null);
  assert.equal(f.digs.length + f.placements.length, 0);
  assert.ok(bot.entity.position.y >= 64);
});

test('延迟拾取按库存与实体区分自动入包、消失和仍在地面', async t => {
  const { bot, inventory } = fixture(t);
  let execute;
  require('../src/tools/inventory/collect')({ register: tool => { execute = tool.execute; } });
  const drop = { id: 22, isValid: true, position: new Vec3(1.5, 64, .5),
    getDroppedItem: () => ({ name: 'oak_log' }) };
  for (const scenario of ['present', 'gone', 'picked']) {
    const cleanups = [];
    let polls = 0;
    bot.entities[22] = drop;
    const operation = execute({
      bot, cleanup: fn => cleanups.push(fn), step: fn => fn(),
      pause: async () => {
        polls++;
        if (scenario !== 'present') delete bot.entities[22];
        if (scenario === 'picked') inventory.push({ name: 'oak_log', count: 2 });
      }
    }, { item_name: 'oak_log' });
    try {
      if (scenario === 'present') {
        await assert.rejects(operation, e => e.code === 'ITEM_STILL_ON_GROUND' &&
          e.details.entityId === 22 && e.details.stillPresent && !e.details.inventoryDelta);
        assert.equal(polls, 25);
      } else {
        const result = await operation;
        assert.equal(result.status, scenario === 'picked' ? 'completed' : 'uncertain');
        assert.equal(result.entityId, 22);
        assert.equal(result.collected, scenario === 'picked' ? 2 : 0);
        assert.equal(polls, 1);
      }
    } finally { for (const cleanup of cleanups) cleanup(); }
  }
});

test('挖石头单独核验移除，运行时掉落候选和入包增量分开', async t => {
  const f = fixture(t);
  f.set('stone', 2, 64, 0);
  const result = await f.run('mine_block', { block_name: 'stone', position: { x: 2, y: 64, z: 0 } });
  assert.equal(result.data?.completionScope, 'block_removal', JSON.stringify(result));
  assert.equal(result.data.pickupVerified, false);
  assert.ok(result.data.possibleDrops.includes('cobblestone'));
  assert.ok(result.data.inventoryDeltas.some(d => d.name === 'cobblestone' && d.delta === 0));
});

test('释放租约中止仍在等待的操作，结算前保持锁，正常交接保留 generation', async t => {
  const f = fixture(t), { tools } = f;
  let resume, effect = false;
  const wait = new Promise(resolve => { resume = resolve; });
  tools.register({ name: 'pause_test', parameters: require('../src/tools/schema').object(),
    async execute(ctx) { await ctx.step(() => wait); effect = true; } });
  const { instanceId, generation } = tools.getState();
  const { lease } = tools.lease('acquire', 'Steve', { instanceId, generation });
  const context = { instanceId, generation, leaseId: lease.leaseId };
  const action = tools.execute('pause_test', {}, 'Steve', 'delay', context);
  tools.lease('release', 'Steve', context);
  assert.equal((await action).error.code, 'CANCELLED');
  assert.equal(tools.getState().active, 'pause_test');
  resume();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(effect, false);
  assert.equal(tools.getState().generation, generation);
  assert.equal(tools.getState().active, null);
});
