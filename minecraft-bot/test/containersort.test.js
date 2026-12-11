const test = require('node:test');
const assert = require('node:assert/strict');
const { Vec3 } = require('vec3');
const { fixture } = require('../test-support/physics');

// 使用真实registry、方块和Prismarine窗口点击语义；网络确认与开箱内容受控，不连接Minecraft。
function sortingFixture(t, entries = [], { size = 27, fullInventory = false, options = {} } = {}) {
  const f = fixture(t), bot = f.bot;
  const Item = require('prismarine-item')(bot.registry), windows = require('prismarine-windows')(bot.registry);
  const position = { x: 1, y: 64, z: 0 };
  f.set(size === 54 ? 'chest' : 'barrel', 1, 64, 0);
  if (size === 54) {
    const Block = require('prismarine-block')(bot.registry), def = bot.registry.blocksByName.chest;
    for (const [x, type] of [[1, 'left'], [2, 'right']]) {
      const id = Array.from({ length: def.maxStateId - def.minStateId + 1 }, (_, i) => i + def.minStateId)
        .find(id => { const p = Block.fromStateId(id, 0).getProperties(); return p.facing === 'north' && p.type === type && !p.waterlogged; });
      bot.world.setBlockStateId(new Vec3(x, 64, 0), id);
    }
  }
  function make(name, count, props = {}) {
    const item = new Item(bot.registry.itemsByName[name].id, count, props.metadata ?? 0, props.nbt ?? null);
    if (props.components) item.components = structuredClone(props.components);
    if (props.removedComponents) item.removedComponents = structuredClone(props.removedComponents);
    return item;
  }
  function clone(item) { return item ? make(item.name, item.count, item) : null; }
  let contents = Array(size).fill(null);
  for (const [slot, name, count, props] of entries) contents[slot] = make(name, count, props);
  let inventory = Array.from({ length: 36 }, (_, i) => fullInventory || i === 0 ? make('cobblestone', 64) : null);
  const initialInventory = inventory.map(clone), clicks = [], closed = [];
  let opens = 0;
  bot.inventory.slots = inventory;
  bot.inventory.selectedItem = null;
  bot.openContainer = async () => {
    opens++;
    const w = windows.createWindow(opens, `minecraft:generic_9x${size / 9}`, 'test');
    [...contents, ...inventory].forEach((item, i) => w.updateSlot(i, clone(item)));
    bot.currentWindow = w;
    await options.onOpen?.(w, opens);
    return w;
  };
  bot.closeWindow = async w => {
    closed.push(w);
    contents = w.slots.slice(0, size).map(clone);
    inventory = w.slots.slice(size, size + 36).map(clone);
    bot.inventory.slots = inventory;
    if (bot.currentWindow === w) bot.currentWindow = null;
  };
  bot.clickWindow = async (slot, mouseButton, mode) => {
    const w = bot.currentWindow;
    assert.ok(slot >= 0 && slot < size, '禁止点击背包或窗口外');
    assert.equal(mouseButton, 0); assert.equal(mode, 0);
    clicks.push(slot);
    await options.beforeClick?.(w, slot, clicks.length);
    w.acceptClick({ slot, mouseButton, mode, item: w.slots[slot] });
    await options.afterClick?.(w, slot, clicks.length);
  };
  return { ...f, position, clicks, closed, initialInventory,
    contents: () => contents, inventory: () => inventory, opens: () => opens,
    sort: (args = {}, id) => f.run('sort_container', { position, ...args }, id) };
}
const items = f => f.contents().filter(Boolean);

test('整理合并2+4与50+30，名称连续/空槽后置，独立重开箱且背包不变', async t => {
  const f = sortingFixture(t, [[0, 'stone', 2], [3, 'coal', 50], [7, 'stone', 4], [12, 'coal', 30], [18, 'dirt', 3]]);
  const result = await f.sort();
  assert.equal(result.data.status, 'completed', JSON.stringify(result));
  assert.deepEqual(items(f).map(i => [i.name, i.count]), [['coal', 64], ['coal', 16], ['dirt', 3], ['stone', 6]]);
  assert.equal(result.data.freedSlots, 1);
  assert.equal(result.data.merges, 2); assert.equal(result.data.verified, true);
  assert.equal(f.opens(), 2); assert.equal(f.bot.currentWindow, null);
  assert.deepEqual(f.inventory(), f.initialInventory);
});

test('16堆叠和不可堆叠装备使用真实上限，不同NBT/组件不合并且仍同名相邻', async t => {
  const tag = value => ({ type: 'compound', name: '', value: { enchanted: { type: 'string', value } } });
  const f = sortingFixture(t, [[0, 'snowball', 10], [2, 'diamond_sword', 1, { nbt: tag('a') }],
    [5, 'snowball', 12], [7, 'diamond_sword', 1, { nbt: tag('b') }],
    [9, 'stone', 2, { components: [{ type: 'custom_name', data: 'a' }] }],
    [14, 'stone', 3, { components: [{ type: 'custom_name', data: 'b' }] }], [20, 'coal', 1]]);
  const r = await f.sort();
  assert.equal(r.data.status, 'completed', JSON.stringify(r));
  assert.deepEqual(items(f).filter(i => i.name === 'snowball').map(i => i.count).sort((a,b) => b-a), [16, 6]);
  const swords = items(f).filter(i => i.name === 'diamond_sword');
  assert.equal(swords.length, 2); assert.deepEqual(swords.map(i => i.nbt.value.enchanted.value).sort(), ['a', 'b']);
  assert.equal(items(f).filter(i => i.name === 'stone').length, 2);
  assert.deepEqual(f.inventory(), f.initialInventory);
});

test('54槽双箱和满背包、满箱可原地交换，不借用额外空槽', async t => {
  const entries = Array.from({ length: 54 }, (_, i) => [i, i % 2 ? 'stone' : 'coal', 64]);
  const f = sortingFixture(t, entries, { size: 54, fullInventory: true });
  const result = await f.sort();
  assert.equal(result.data.status, 'completed', JSON.stringify(result));
  assert.equal(result.data.container.capacity, 54); assert.equal(result.data.freedSlots, 0);
  assert.equal(items(f).length, 54);
  assert.deepEqual(f.inventory(), f.initialInventory);
  assert.ok(f.clicks.every(i => i < 54));
});

test('空箱与已整理容器无需点击；同请求只回放回执', async t => {
  const f = sortingFixture(t);
  const empty = await f.sort({}, 'empty');
  assert.equal(empty.data.status, 'completed'); assert.equal(empty.data.clicks, 0);
  const opens = f.opens();
  assert.deepEqual(await f.sort({}, 'empty'), empty); assert.equal(f.opens(), opens);
  const g = sortingFixture(t, [[0, 'coal', 64], [1, 'stone', 10]]);
  assert.equal((await g.sort()).data.clicks, 0); assert.equal(g.clicks.length, 0);
});

test('参数、容器身份、距离、遮挡、游标、预算在移动物品前拒绝', async t => {
  const f = sortingFixture(t, [[0, 'stone', 2], [3, 'coal', 1], [6, 'stone', 4]]);
  assert.equal((await f.sort({ max_clicks: 0 })).error.code, 'INVALID_ARGUMENT');
  assert.equal((await f.sort({ expected_container_id: 'wrong' })).error.code, 'CONTAINER_CHANGED');
  assert.equal((await f.sort({ max_clicks: 1 })).error.code, 'SORT_LIMIT');
  assert.equal(f.clicks.length, 0);
  f.bot.inventory.selectedItem = { count: 1 };
  assert.equal((await f.sort()).error.code, 'CURSOR_BUSY');
  f.bot.inventory.selectedItem = null;
  assert.equal((await f.sort({ position: { x: 20, y: 64, z: 0 } })).error.code, 'OUT_OF_RANGE');
  f.bot.canSeeBlock = () => false;
  assert.equal((await f.sort()).error.code, 'NO_LINE_OF_SIGHT');
  assert.equal(f.clicks.length, 0); assert.equal(f.bot.currentWindow, null);
});

test('每次点击检测外部修改，恢复游标并停止，不把不确定结果当成功', async t => {
  const options = { afterClick(w, _slot, count) { if (count === 1) w.slots[25] = null; } };
  const f = sortingFixture(t, [[1, 'stone', 2], [7, 'stone', 4], [25, 'coal', 1]], { options });
  const result = await f.sort();
  assert.equal(result.data.status, 'uncertain'); assert.equal(result.data.reason, 'WINDOW_CHANGED');
  assert.equal(result.data.verified, false); assert.equal(f.clicks.length, 2);
  assert.ok(f.closed.every(w => !w.selectedItem)); assert.equal(f.bot.currentWindow, null);
});

test('重新开箱读取不同内容时核验失败，不能只凭点击预测完成', async t => {
  const options = { onOpen(w, n) { if (n === 2) w.updateSlot(0, null); } };
  const f = sortingFixture(t, [[1, 'stone', 2], [7, 'stone', 4]], { options });
  const result = await f.sort();
  assert.equal(result.data.status, 'uncertain'); assert.equal(result.data.reason, 'SORT_NOT_VERIFIED');
  assert.equal(result.data.verification.itemsConserved, false);
});

test('取消在途点击先保留窗口和互斥锁，结算后仅归还游标再关闭', async t => {
  let release;
  const options = { afterClick: (_w, _slot, n) => n === 1 ? new Promise(resolve => { release = resolve; }) : undefined };
  const f = sortingFixture(t, [[1, 'stone', 2], [7, 'stone', 4]], { options });
  const pending = f.sort({}, 'cancel');
  while (!release) await new Promise(setImmediate);
  f.tools.cancel('Steve');
  assert.equal((await pending).error.code, 'CANCELLED');
  assert.equal(f.closed.length, 0); assert.equal(f.tools.getState().active, 'sort_container');
  assert.equal((await f.sort()).error.code, 'BUSY');
  release();
  while (f.tools.getState().active) await new Promise(setImmediate);
  assert.equal(f.clicks.length, 2); assert.ok(f.closed.every(w => !w.selectedItem));
  assert.equal(f.opens(), 1); assert.deepEqual(f.inventory(), f.initialInventory);
});

test('取消发生在合并余栈或满箱交换第二次点击后，可收回游标并保持数量', async t => {
  for (const entries of [[[1, 'stone', 50], [7, 'stone', 30]], [[0, 'stone', 64], [7, 'coal', 64]]]) {
    let release;
    const options = { afterClick: (_w, _slot, n) => n === 2 ? new Promise(resolve => { release = resolve; }) : undefined };
    const f = sortingFixture(t, entries, { options, fullInventory: true });
    const pending = f.sort();
    while (!release) await new Promise(setImmediate);
    f.tools.cancel('Steve'); assert.equal((await pending).error.code, 'CANCELLED');
    release();
    while (f.tools.getState().active) await new Promise(setImmediate);
    assert.equal(f.clicks.length, 3); assert.ok(f.closed.every(w => !w.selectedItem));
    const counts = new Map();
    for (const item of items(f)) counts.set(item.name, (counts.get(item.name) ?? 0) + item.count);
    for (const name of counts.keys()) assert.equal(counts.get(name), entries.filter(e => e[1] === name).reduce((n,e) => n + e[2], 0));
    assert.deepEqual(f.inventory(), f.initialInventory);
  }
});

test('点击抛异常时只收回原游标，不重复原点击；错误不暴露底层消息', async t => {
  const options = { afterClick(_w, _slot, n) { if (n === 1) throw new Error('secret-internal'); } };
  const f = sortingFixture(t, [[1, 'stone', 2], [7, 'stone', 4]], { options });
  const r = await f.sort();
  assert.equal(r.data.status, 'uncertain'); assert.equal(f.clicks.length, 2);
  assert.doesNotMatch(JSON.stringify(r), /secret-internal/);
  assert.ok(f.closed.every(w => !w.selectedItem));
});

test('断线或死亡后在途点击结算不再迟到归还/排序', async t => {
  for (const event of ['end', 'death']) {
    let release;
    const options = { afterClick: (_w, _slot, n) => n === 1 ? new Promise(resolve => { release = resolve; }) : undefined };
    const f = sortingFixture(t, [[1, 'stone', 2], [7, 'stone', 4]], { options });
    const pending = f.sort();
    while (!release) await new Promise(setImmediate);
    f.bot.emit(event);
    assert.equal((await pending).success, false);
    release();
    while (f.tools.getState().active) await new Promise(setImmediate);
    assert.equal(f.clicks.length, 1); assert.equal(f.opens(), 1);
  }
});

test('超时等待原点击结算后收回游标，不提前释放互斥锁或继续排序', async t => {
  let release;
  const options = { afterClick: (_w, _slot, n) => n === 1 ? new Promise(resolve => { release = resolve; }) : undefined };
  const f = sortingFixture(t, [[1, 'stone', 2], [7, 'stone', 4]], { options });
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const pending = f.sort();
  while (!release) await new Promise(setImmediate);
  t.mock.timers.tick(20001);
  assert.equal((await pending).error.code, 'TIMEOUT');
  assert.equal(f.closed.length, 0); assert.equal(f.tools.getState().active, 'sort_container');
  release();
  while (f.tools.getState().active) await new Promise(setImmediate);
  t.mock.timers.reset();
  assert.equal(f.clicks.length, 2); assert.ok(f.closed.every(w => !w.selectedItem));
});

test('换维度后不操作游标；重开箱发现背包变化也不能报告完成', async t => {
  const f = sortingFixture(t, [[1, 'stone', 2], [7, 'stone', 4]], {
    options: { afterClick(_w, _slot, n) { if (n === 1) f.bot.game.dimension = 'the_nether'; } },
  });
  assert.equal((await f.sort()).data.status, 'uncertain'); assert.equal(f.clicks.length, 1);
  const g = sortingFixture(t, [[1, 'stone', 2], [7, 'stone', 4]], {
    options: { onOpen(w, n) { if (n === 2) w.slots[w.inventoryStart] = null; } },
  });
  const result = await g.sort();
  assert.equal(result.data.status, 'uncertain'); assert.equal(result.data.verification.inventoryUnchanged, false);
});

test('固定随机场景覆盖满/空槽及不同物品分布，重复整理不再点击', async t => {
  let seed = 7351;
  const next = n => { seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0; return seed % n; };
  for (let trial = 0; trial < 12; trial++) {
    const size = trial % 2 ? 54 : 27, entries = [];
    for (let slot = 0; slot < size; slot++) {
      const name = ['stone', 'coal', 'dirt', 'snowball', null][next(5)];
      if (name) entries.push([slot, name, 1 + next(name === 'snowball' ? 16 : 64)]);
    }
    const f = sortingFixture(t, entries, { size, fullInventory: true });
    const r = await f.sort();
    assert.equal(r.data.status, 'completed', JSON.stringify(r));
    assert.ok(r.data.clicks <= 512);
    const clicks = f.clicks.length;
    assert.equal((await f.sort()).data.status, 'completed'); assert.equal(f.clicks.length, clicks);
    assert.deepEqual(f.inventory(), f.initialInventory);
  }
});

test('真实HTTP目录/执行/回执走同一注册表，重复请求不再次重排', async t => {
  const { createApiServer } = require('../src/httpServer');
  const f = sortingFixture(t, [[1, 'stone', 2], [7, 'stone', 4], [11, 'coal', 5]]);
  const server = createApiServer({ bot: f.bot, movement: f.movement, tools: f.tools,
    getStatus: () => ({ connected: true, spawned: true }), logger: { log() {}, error() {} } });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  t.after(() => new Promise(resolve => { server.close(resolve); server.closeAllConnections(); }));
  const base = `http://127.0.0.1:${server.address().port}`;
  const catalog = (await (await fetch(`${base}/api/tools`)).json()).data;
  assert.ok(catalog.tools.find(d => d.name === 'sort_container'));
  const body = { username: 'Steve', tool: 'sort_container', requestId: 'sort-http', arguments: { position: f.position },
    instanceId: catalog.instanceId, generation: catalog.generation };
  const request = () => fetch(`${base}/api/tools/execute`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) }).then(r => r.json());
  const first = await request();
  assert.equal(first.data.data.status, 'completed', JSON.stringify(first));
  const clicks = f.clicks.length;
  assert.deepEqual(await request(), first); assert.equal(f.clicks.length, clicks);
  const receipt = await (await fetch(`${base}/api/tools/requests/sort-http?username=Steve&instanceId=${catalog.instanceId}`)).json();
  assert.equal(receipt.success, true);
});
