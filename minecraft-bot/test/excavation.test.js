const test = require('node:test');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { Vec3 } = require('vec3');
const { createToolSystem } = require('../src/tools');
const { createMovementController } = require('../src/tools/movement');

// 使用真实方块、世界、pathfinder和物理模拟；服务器挖掘/放置回执用受控世界更新替代。
function fixture(t, { ownerUsername = '', origin = new Vec3(0.5, 64, 0.5) } = {}) {
  const bot = new EventEmitter();
  bot.version = '1.21.4'; bot.registry = require('prismarine-registry')(bot.version);
  const World = require('prismarine-world')(bot.registry), Chunk = require('prismarine-chunk')(bot.registry);
  bot.world = new World().sync;
  const chunkX = Math.floor(origin.x / 16), chunkZ = Math.floor(origin.z / 16);
  for (let x = chunkX - 1; x <= chunkX + 1; x++) for (let z = chunkZ - 1; z <= chunkZ + 1; z++) bot.world.setColumn(x, z, new Chunk({ minY: -64, worldHeight: 384 }));
  const set = (name, x, y, z) => bot.world.setBlockStateId(new Vec3(x, y, z), bot.registry.blocksByName[name].defaultState);
  for (let x = Math.floor(origin.x) - 10; x <= Math.floor(origin.x) + 12; x++)
    for (let z = Math.floor(origin.z) - 10; z <= Math.floor(origin.z) + 10; z++)
      for (let y = Math.max(-64, Math.floor(origin.y) - 4); y < Math.floor(origin.y); y++) set('stone', x, y, z);
  bot.entity = { id: 1, position: origin.clone(), velocity: new Vec3(0, 0, 0),
    onGround: true, eyeHeight: 1.62, height: 1.8, width: 0.6, effects: {}, attributes: {}, yaw: 0, pitch: 0 };
  bot.entities = { 1: bot.entity }; bot.players = {}; bot.isAlive = true; bot.food = 20;
  bot.game = { minY: -64, height: 384, dimension: 'overworld' };
  const inventory = ['iron_pickaxe', 'cobblestone'].map((name, i) => ({ name, type: bot.registry.itemsByName[name].id,
    count: i ? 64 : 1, maxDurability: i ? null : 250, durabilityUsed: 0 }));
  bot.inventory = { slots: [], items: () => inventory, emptySlotCount: () => 30 };
  bot.controlState = Object.fromEntries(['forward', 'back', 'left', 'right', 'jump', 'sprint', 'sneak'].map(k => [k, false]));
  bot.jumpQueued = false; bot.jumpTicks = 0;
  bot.setControlState = (k, value) => { if (k === 'jump' && value && !bot.controlState.jump) bot.jumpQueued = true; bot.controlState[k] = value; };
  bot.getControlState = k => bot.controlState[k];
  bot.clearControlStates = () => { for (const k in bot.controlState) bot.controlState[k] = false; };
  bot.look = async (yaw, pitch) => { bot.entity.yaw = yaw; bot.entity.pitch = pitch; };
  bot.lookAt = async p => { const d = p.minus(bot.entity.position.offset(0, 1.62, 0)); await bot.look(Math.atan2(-d.x, -d.z), Math.atan2(d.y, Math.hypot(d.x, d.z))); };
  bot.blockAt = p => bot.world.getBlock(p.floored());
  bot.canSeeBlock = b => {
    const eye = bot.entity.position.offset(0, 1.62, 0), end = b.position.offset(0.5, 0.5, 0.5);
    return bot.world.raycast(eye, end.minus(eye).normalize(), eye.distanceTo(end) + 0.01)?.position.equals(b.position) ?? false;
  };
  bot.canDigBlock = b => b.diggable && b.position.offset(0.5, 0.5, 0.5).distanceTo(bot.entity.position.offset(0, 1.65, 0)) <= 5.1;
  bot.equip = async item => { bot.heldItem = item; }; bot.unequip = async () => { bot.heldItem = null; };
  const digs = [], placements = [];
  bot.dig = async b => { await bot.lookAt(b.position.offset(0.5, 0.5, 0.5)); digs.push(b.position.clone()); set('air', b.position.x, b.position.y, b.position.z); };
  bot.stopDigging = () => {};
  let elapsed = 0;
  t.mock.method(performance, 'now', () => elapsed);
  bot.placeBlock = async (reference, face) => {
    const dest = reference.position.plus(face);
    assert.ok(bot.entity.position.y >= dest.y + 1, '放置前身体必须已离开目标一格');
    assert.equal(bot.blockAt(dest).name, 'air');
    placements.push({ position: dest.clone(), time: elapsed, y: bot.entity.position.y });
    set(bot.heldItem.name, dest.x, dest.y, dest.z); bot.heldItem.count--;
  };
  bot.loadPlugin = plugin => plugin(bot);
  const { Physics, PlayerState } = require('prismarine-physics');
  const world = { getBlock: p => bot.blockAt(p) };
  bot.physics = Physics(require('minecraft-data')(bot.version), world);
  const movement = createMovementController(bot, { ownerUsername, logger: { log() {}, error() {} } });
  const tools = createToolSystem(bot, { movement, ownerUsername, logger: { log() {}, error() {} } });
  tools.guardMovement(); bot.emit('spawn');
  t.after(() => { tools.dispose(); movement.dispose(); });
  const tick = async () => {
    elapsed += 50;
    bot.physics.simulatePlayer(new PlayerState(bot, bot.controlState), world).apply(bot);
    bot.emit('physicsTick');
    await new Promise(resolve => setImmediate(resolve));
  };
  async function drive(promise, { onTick, maxTicks = 220 } = {}) {
    let done = false, result, failure;
    promise.then(r => { done = true; result = r; }, e => { done = true; failure = e; });
    for (let i = 0; i < maxTicks && !done; i++) { await tick(); await onTick?.(i); }
    if (!done) { tools.cancel('Steve'); await tick(); }
    assert.ok(done, '动作必须有界完成');
    if (failure) throw failure;
    return result;
  }
  return { bot, set, tools, movement, digs, placements, inventory, tick, drive,
    run: (name, args, id) => tools.execute(name, args, 'Steve', id) };
}

test('先按直角路径准确进入盒内：只挖路径，分批续接，随后才运行区域队列', async t => {
  const f = fixture(t);
  for (let x = 1; x <= 4; x++) for (let y = 64; y <= 67; y++) for (let z = -1; z <= 2; z++) f.set('stone', x, y, z);
  f.set('iron_ore', 3, 64, 0); f.set('iron_ore', 3, 66, 1); f.set('iron_ore', 2, 65, 1);
  const bounds = { min: { x: 2, y: 64, z: 0 }, max: { x: 3, y: 66, z: 1 } };
  let r = await f.drive(f.run('excavate_region_batch', { bounds, phase: 'excavate' }));
  assert.equal(r.data.error.code, 'REGION_ENTRY_REQUIRED'); assert.equal(f.digs.length, 0);
  // 第一帧从静止速度启动物理引擎；用真实后续重力帧确认落地，不手改onGround。
  for (let i = 0; i < 3; i++) await f.tick();
  const enter = { bounds, phase: 'enter', entry_position: { x: 2, y: 64, z: 0 }, max_blocks: 2 };
  r = await f.drive(f.run('excavate_region_batch', enter));
  assert.equal(r.data.entryReached, false); assert.equal(r.data.error.code, 'BATCH_BLOCK_LIMIT', JSON.stringify(r));
  assert.equal(r.data.dugBlocks.length, 2); assert.deepEqual(r.data.targetHistory, []);
  r = await f.drive(f.run('excavate_region_batch', enter));
  assert.equal(r.data.entryReached, true, JSON.stringify(r)); assert.equal(r.data.error, null);
  assert.ok(f.bot.entity.position.distanceTo(new Vec3(2.5, 64, 0.5)) <= 0.2);
  assert.ok(f.digs.every(p => p.z === 0 && [1, 2].includes(p.x) && [64, 65].includes(p.y)));
  assert.equal(f.bot.blockAt(new Vec3(3, 64, 0)).name, 'iron_ore');
  r = await f.drive(f.run('excavate_region_batch', { bounds, phase: 'excavate', max_blocks: 16, max_steps: 32 }), { maxTicks: 1000 });
  assert.equal(r.data.error, null, JSON.stringify(r)); assert.equal(r.data.done, true);
});

test('temp.md埋藏铁矿：从实际负高度起点清障进入最近盒内坐标', async t => {
  const f = fixture(t, { origin: new Vec3(7.238772029543282, -60, 86.05450562243608) });
  for (let x = 8; x <= 13; x++) for (let y = -60; y <= -57; y++) for (let z = 84; z <= 88; z++) f.set('stone', x, y, z);
  for (const [x, y, z] of [[9,-59,87],[10,-60,86],[10,-59,86],[10,-59,87],[10,-58,86],
    [11,-60,86],[11,-59,86],[11,-59,87],[11,-59,85],[12,-59,85]]) f.set('iron_ore', x, y, z);
  const region = await f.run('inspect_excavation_region', { position: { x: 9, y: -59, z: 87 }, block_name: 'iron_ore', max_volume: 64 });
  assert.equal(region.data.complete, true); assert.equal(region.data.targetCount, 10);
  let r = await f.drive(f.run('excavate_region_batch', { bounds: region.data.bounds, phase: 'enter',
    entry_position: { x: 9, y: -60, z: 86 }, max_blocks: 4, target_block: 'iron_ore', max_clear_blocks: 64 }));
  assert.equal(r.data.error, null, JSON.stringify(r)); assert.equal(r.data.entryReached, true);
  assert.ok(f.bot.entity.position.distanceTo(new Vec3(9.5, -60, 86.5)) <= 0.2);
  assert.deepEqual(r.data.targetHistory, []); assert.equal(r.data.dugBlocks.length, 4);
  for (let i = 0; i < 12 && !r.data.done; i++) {
    const bounds = region.data.bounds, own = f.bot.entity.position.floored();
    const isInside = ['x', 'y', 'z'].every(a => own[a] >= bounds.min[a] && own[a] <= bounds.max[a]);
    r = await f.drive(f.run('excavate_region_batch', { bounds, phase: isInside ? 'excavate' : 'enter',
      ...(isInside ? {} : { entry_position: { x: 9, y: -60, z: 86 } }), max_blocks: 16, max_steps: 32 }), { maxTicks: 1500 });
    assert.equal(r.data.error, null, JSON.stringify(r));
  }
  assert.equal(r.data.done, true, JSON.stringify(r));
});

test('进入区域阶段支持精确升降，错误入口和零清障预算不越权', async t => {
  const f = fixture(t);
  let bounds = { min: { x: 0, y: 65, z: 0 }, max: { x: 0, y: 65, z: 0 } };
  let r = await f.drive(f.run('excavate_region_batch', { bounds, phase: 'enter', entry_position: bounds.min }));
  assert.equal(r.data.entryReached, true, JSON.stringify(r)); assert.equal(r.data.placedBlocks.length, 1);
  bounds = { min: { x: 0, y: 64, z: 0 }, max: { x: 0, y: 64, z: 0 } };
  r = await f.drive(f.run('excavate_region_batch', { bounds, phase: 'enter', entry_position: bounds.min }));
  assert.equal(r.data.entryReached, true, JSON.stringify(r)); assert.equal(r.data.dugBlocks.length, 1);
  r = await f.run('excavate_region_batch', { bounds, phase: 'enter', entry_position: { x: 9, y: 64, z: 0 } });
  assert.equal(r.data.error.code, 'INVALID_ARGUMENT');
  f.set('stone', 1, 64, 0);
  bounds = { min: { x: 1, y: 64, z: 0 }, max: { x: 1, y: 64, z: 0 } };
  r = await f.drive(f.run('excavate_region_batch', { bounds, phase: 'enter', entry_position: bounds.min, max_clear_blocks: 0 }));
  assert.equal(r.data.error.code, 'CLEAR_BLOCK_LIMIT'); assert.equal(r.data.entryReached, false);
});

test('固定bounds独立复查清空和补放，不依赖种子仍存在；无参数和混合模式拒绝', async t => {
  const f = fixture(t), p = { x: 2, y: 64, z: 0 }, bounds = { min: p, max: p };
  f.set('iron_ore', 2, 64, 0);
  let r = await f.run('inspect_excavation_region', { bounds, block_name: 'iron_ore' });
  assert.equal(r.data.solidCount, 1); assert.equal(r.data.targetCount, 1);
  f.set('air', 2, 64, 0);
  r = await f.run('inspect_excavation_region', { bounds, block_name: 'iron_ore' });
  assert.equal(r.data.solidCount, 0); assert.deepEqual(r.data.remaining, []);
  f.set('stone', 2, 64, 0);
  r = await f.run('inspect_excavation_region', { bounds, block_name: 'iron_ore' });
  assert.equal(r.data.solidCount, 1); assert.equal(r.data.targetCount, 0);
  assert.equal((await f.run('inspect_excavation_region', {})).error.code, 'INVALID_ARGUMENT');
  assert.equal((await f.run('inspect_excavation_region', { bounds, position: p })).error.code, 'INVALID_ARGUMENT');
  assert.equal(f.digs.length + f.placements.length, 0);
});

test('区域清障与矿石预算在副作用前检查，保留已挖进度', async t => {
  const f = fixture(t);
  f.set('stone', 2, 65, 0); f.set('iron_ore', 2, 64, 0);
  const args = { bounds: { min: { x: 2, y: 64, z: 0 }, max: { x: 2, y: 65, z: 0 } },
    target_block: 'iron_ore', max_clear_blocks: 0, max_target_blocks: 1 };
  let r = await f.drive(f.run('excavate_region_batch', args));
  assert.equal(r.data.error.code, 'CLEAR_BLOCK_LIMIT'); assert.equal(f.digs.length, 0);
  r = await f.drive(f.run('excavate_region_batch', { ...args, max_clear_blocks: 1, max_target_blocks: 0 }));
  assert.equal(r.data.dugBlocks.length, 1); assert.equal(r.data.error.code, 'TARGET_BLOCK_LIMIT');
  assert.equal(f.bot.blockAt(new Vec3(2, 64, 0)).name, 'iron_ore');
});

test('逐格清障与跳搭预算覆盖通道和放置，0禁止副作用', async t => {
  const f = fixture(t);
  f.set('stone', 1, 65, 0); f.set('stone', 1, 64, 0);
  let r = await f.drive(f.run('terrain_step', { direction: 'east', max_clear_blocks: 0 }));
  assert.equal(r.error.code, 'CLEAR_BLOCK_LIMIT'); assert.equal(f.digs.length, 0);
  r = await f.drive(f.run('terrain_step', { direction: 'up', max_place_blocks: 0 }));
  assert.equal(r.error.code, 'PLACE_BLOCK_LIMIT'); assert.equal(f.placements.length, 0);
  assert.equal((await f.run('terrain_step', { direction: 'east', max_target_blocks: 1 })).error.code, 'INVALID_ARGUMENT');
});

test('包围盒外壳识别包含对角矿石及内部石头，读取埋藏信息且不改变世界', async t => {
  const f = fixture(t);
  f.set('iron_ore', 2, 64, 0); f.set('iron_ore', 3, 65, 1); f.set('stone', 2, 65, 0);
  const r = await f.run('inspect_excavation_region', { position: { x: 2, y: 64, z: 0 }, block_name: 'iron_ore' });
  assert.equal(r.success, true); assert.equal(r.data.complete, true);
  assert.deepEqual(r.data.bounds, { min: { x: 2, y: 64, z: 0 }, max: { x: 3, y: 65, z: 1 } });
  assert.equal(r.data.volume, 8); assert.equal(r.data.targetCount, 2); assert.equal(r.data.solidCount, 3);
  assert.equal(f.digs.length + f.placements.length, 0);
});

test('区域识别体积/半径有界，未知区块不能当作空气，严格校验参数', async t => {
  const f = fixture(t); f.set('iron_ore', 2, 64, 0); f.set('iron_ore', 3, 65, 1);
  const args = { position: { x: 2, y: 64, z: 0 }, block_name: 'iron_ore' };
  const limited = await f.run('inspect_excavation_region', { ...args, max_volume: 1 });
  assert.equal(limited.data.complete, false); assert.equal(limited.data.reason, 'VOLUME_LIMIT');
  assert.equal((await f.run('inspect_excavation_region', { ...args, radius: 9 })).error.code, 'INVALID_ARGUMENT');
  const original = f.bot.blockAt; f.bot.blockAt = p => p.x === 4 ? null : original(p);
  assert.equal((await f.run('inspect_excavation_region', args)).error.code, 'CHUNK_UNAVAILABLE');
});

test('实际物理模拟：两格清障后平移一格，准确居中且不启用全局挖掘', async t => {
  const f = fixture(t); f.set('stone', 1, 64, 0); f.set('stone', 1, 65, 0);
  const r = await f.drive(f.run('terrain_step', { direction: 'east', mode: 'flat' }));
  assert.equal(r.success, true, JSON.stringify(r));
  assert.equal(r.data.dugBlocks.length, 2);
  assert.ok(f.bot.entity.position.distanceTo(new Vec3(1.5, 64, 0.5)) < 0.2);
  assert.equal(f.bot.pathfinder.movements.canDig, false);
  assert.ok(Object.values(f.bot.controlState).every(v => !v));
});

test('实际物理模拟：上台阶清头顶、下台阶和挖脚下下降均核验落地', async t => {
  const f = fixture(t); f.set('stone', 1, 64, 0); f.set('stone', 1, 65, 0); f.set('stone', 0, 66, 0);
  let r = await f.drive(f.run('terrain_step', { direction: 'east', mode: 'ascend' }));
  assert.equal(r.success, true, JSON.stringify(r)); assert.equal(Math.round(f.bot.entity.position.y), 65);
  assert.equal(f.bot.blockAt(new Vec3(1, 64, 0)).name, 'stone');
  r = await f.drive(f.run('terrain_step', { direction: 'west', mode: 'descend' }));
  assert.equal(r.success, true, JSON.stringify(r)); assert.equal(Math.round(f.bot.entity.position.y), 64);
  r = await f.drive(f.run('terrain_step', { direction: 'down' }));
  assert.equal(r.success, true, JSON.stringify(r)); assert.equal(Math.round(f.bot.entity.position.y), 63);
  assert.equal(f.bot.blockAt(new Vec3(0, 62, 0)).name, 'stone');
});

test('普通挖掘仍拒绝脚下，逐格推进拒绝无落脚支撑和功能方块', async t => {
  const f = fixture(t);
  assert.equal((await f.run('mine_block', { position: { x: 0, y: 63, z: 0 }, block_name: 'stone' })).error.code, 'UNSAFE_TARGET');
  f.set('air', 1, 63, 0);
  assert.equal((await f.run('terrain_step', { direction: 'east' })).error.code, 'NO_SUPPORT');
  f.set('stone', 1, 63, 0); f.set('chest', 1, 64, 0);
  assert.equal((await f.run('terrain_step', { direction: 'east' })).error.code, 'PROTECTED_BLOCK');
  assert.equal(f.digs.length, 0);
});

test('实际物理模拟：独立跳搭默认300ms只放一次，确认升高一格和真实方块', async t => {
  const f = fixture(t);
  const r = await f.drive(f.run('jump_place', { block_name: 'cobblestone' }, 'pillar1'));
  assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.status, 'completed', JSON.stringify(r));
  assert.equal(r.data.blockPlaced, true); assert.equal(r.data.landed, true);
  assert.equal(r.data.placeDelayMs, 300);
  assert.equal(f.placements.length, 1); assert.equal(Math.round(f.bot.entity.position.y), 65);
  assert.deepEqual(r.data.placedBlocks[0].position, { x: 0, y: 64, z: 0 });
  const again = await f.run('jump_place', { block_name: 'cobblestone' }, 'pillar1');
  assert.deepEqual(again, r); assert.equal(f.placements.length, 1);
  assert.ok(Object.values(f.bot.controlState).every(v => !v));
});

test('跳搭错过500ms窗口不发送放置，头顶不足或无垫块在起跳前失败', async t => {
  const f = fixture(t);
  let r = await f.drive(f.run('jump_place', { block_name: 'cobblestone', place_delay_ms: 500 }));
  assert.equal(r.error.code, 'JUMP_WINDOW_MISSED'); assert.equal(f.placements.length, 0);
  for (let i = 0; i < 8; i++) await f.tick();
  f.set('stone', 0, 66, 0);
  assert.equal((await f.run('jump_place', { block_name: 'cobblestone' })).error.code, 'HEADROOM_BLOCKED');
  f.set('air', 0, 66, 0); f.inventory.pop();
  assert.equal((await f.run('jump_place', { block_name: 'cobblestone' })).error.code, 'ITEM_MISSING');
});

test('跳搭停止/死亡/断线取消定时动作，不迟到放块或泄漏物理监听器', async t => {
  for (const event of ['stop', 'death', 'end']) {
    const f = fixture(t); const before = f.bot.listenerCount('physicsTick');
    const pending = f.run('jump_place', { block_name: 'cobblestone' });
    const r = await f.drive(pending, { onTick: async i => {
      if (i === 5) { if (event === 'stop') await f.run('stop_movement', {}); else f.bot.emit(event); }
    } });
    assert.equal(r.success, false); assert.equal(f.placements.length, 0);
    for (let i = 0; i < 12; i++) await f.tick();
    assert.equal(f.placements.length, 0); assert.equal(f.bot.jumpQueued, false);
    assert.ok(Object.values(f.bot.controlState).every(v => !v));
    // 实际pathfinder保留自己的监听器；本控制器的前后两个钩子必须移除。
    assert.equal(f.bot.listenerCount('physicsTick'), event === 'end' ? before - 2 : before);
  }
});

test('批量挖掘严格限制挖掘数，重复同一请求不重挖，新批次直到区域清空', async t => {
  const f = fixture(t);
  f.set('iron_ore', 2, 64, 0); f.set('stone', 2, 65, 0); f.set('iron_ore', 3, 64, 0);
  const args = { bounds: { min: { x: 2, y: 64, z: 0 }, max: { x: 3, y: 65, z: 0 } }, max_blocks: 1 };
  let r = await f.drive(f.run('excavate_region_batch', args, 'batch1'));
  assert.equal(r.success, true); assert.equal(r.data.dugBlocks.length, 1); assert.equal(r.data.done, false);
  const calls = f.digs.length; await f.run('excavate_region_batch', args, 'batch1'); assert.equal(f.digs.length, calls);
  r = await f.drive(f.run('excavate_region_batch', { ...args, max_blocks: 8 }, 'batch2'));
  assert.equal(r.data.done, true, JSON.stringify(r)); assert.equal(r.data.remaining, 0);
  assert.equal(r.data.pickupVerified, false);
});

test('批量挖掘保留前面真实进度，区域未清空及被保护方块不得误报done', async t => {
  const f = fixture(t); f.set('stone', 2, 65, 0); f.set('chest', 2, 64, 0);
  const r = await f.drive(f.run('excavate_region_batch', { bounds: { min: { x: 2, y: 64, z: 0 }, max: { x: 2, y: 65, z: 0 } } }));
  assert.equal(r.data.done, false); assert.equal(r.data.dugBlocks.length, 1);
  assert.equal(r.data.error.code, 'PROTECTED_BLOCK'); assert.equal(r.data.remaining, 1);
});

test('新工具共享主人权限、修改互斥和参数校验，未出生拒绝', async t => {
  const f = fixture(t, { ownerUsername: 'Steve' });
  const args = { direction: 'east' };
  assert.equal((await f.tools.execute('terrain_step', args, 'Alex')).error.code, 'FORBIDDEN');
  assert.equal((await f.run('jump_place', { block_name: 'cobblestone', place_delay_ms: 299 })).error.code, 'INVALID_ARGUMENT');
  const pending = f.run('terrain_step', args);
  assert.equal((await f.run('jump_place', { block_name: 'cobblestone' })).error.code, 'BUSY');
  assert.equal((await f.movement.jumpPlace('Steve', { x: 0.5, y: 65, z: 0.5 })).status, 'busy');
  assert.equal((await f.drive(pending)).success, true);
  f.bot.emit('death');
  assert.equal((await f.run('terrain_step', args)).error.code, 'BOT_NOT_READY');
});

test('批量工具在远处逐格接近，头顶矿石可通过清障和跳搭处理，保留垫块记录', async t => {
  const f = fixture(t); f.set('iron_ore', 7, 64, 0);
  let r = await f.drive(f.run('excavate_region_batch', { bounds: { min: { x: 7, y: 64, z: 0 }, max: { x: 7, y: 64, z: 0 } } }));
  assert.equal(r.data.done, true, JSON.stringify(r)); assert.ok(r.data.steps > 0);
  f.bot.entity.position = new Vec3(0.5, 64, 0.5); f.bot.entity.velocity = new Vec3(0, 0, 0); f.bot.entity.onGround = true;
  for (let i = 0; i < 3; i++) await f.tick(); // 坐标重置后先让真实物理模拟确认接触地面。
  for (let y = 66; y <= 68; y++) f.set('iron_ore', 0, y, 0);
  r = await f.drive(f.run('excavate_region_batch', { bounds: { min: { x: 0, y: 66, z: 0 }, max: { x: 0, y: 68, z: 0 } }, max_blocks: 8 }));
  assert.equal(r.data.done, true, JSON.stringify(r)); assert.equal(r.data.dugBlocks.length, 3);
  assert.ok(r.data.placedBlocks.length > 0);
});

test('逐格动作等待物理事件有超时，批次步数耗尽保留进度并停止', async t => {
  const f = fixture(t);
  f.set('iron_ore', 10, 64, 0);
  const partial = await f.drive(f.run('excavate_region_batch', {
    bounds: { min: { x: 10, y: 64, z: 0 }, max: { x: 10, y: 64, z: 0 } }, max_steps: 1,
  }));
  assert.equal(partial.data.done, false); assert.equal(partial.data.error.code, 'BATCH_STEP_LIMIT');
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const pending = f.run('terrain_step', { direction: 'east' });
  await new Promise(resolve => setImmediate(resolve));
  t.mock.timers.tick(5001);
  const r = await pending;
  assert.equal(r.success, false); assert.equal(r.error.code, 'TERRAIN_MOVE_FAILED');
  assert.match(r.error.message, /mode=walk.*target=\(.*actual=\(.*horizontal_error=.*onGround=/);
  assert.ok(Object.values(f.bot.controlState).every(v => !v));
});

test('放置回执在途时停止立即响应，但保持互斥锁直到原API结算', async t => {
  const f = fixture(t);
  let resolvePlace, started = false;
  f.bot.placeBlock = () => { started = true; return new Promise(resolve => { resolvePlace = resolve; }); };
  const pending = f.run('jump_place', { block_name: 'cobblestone' });
  for (let i = 0; i < 25 && !started; i++) await f.tick();
  assert.equal(started, true);
  await f.run('stop_movement', {});
  assert.equal((await pending).success, false);
  assert.equal((await f.run('terrain_step', { direction: 'east' })).error.code, 'BUSY');
  resolvePlace();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.tools.getState().active, null);
  assert.ok(Object.values(f.bot.controlState).every(v => !v));
});

test('300ms跳搭可实际放置落地，三个入口同步接受300并拒绝范围外延迟', async t => {
  const f = fixture(t);
  const r = await f.drive(f.run('jump_place', { block_name: 'cobblestone', place_delay_ms: 300 }));
  assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.status, 'completed');
  assert.equal(r.data.placeDelayMs, 300); assert.equal(r.data.blockPlaced, true); assert.equal(r.data.landed, true);
  for (const [name, args] of [
    ['jump_place', { block_name: 'cobblestone' }],
    ['terrain_step', { direction: 'up' }],
    ['excavate_region_batch', { bounds: { min: { x: 2, y: 64, z: 0 }, max: { x: 2, y: 64, z: 0 } } }],
  ]) for (const delay of [299, 501]) {
    assert.equal((await f.run(name, { ...args, place_delay_ms: delay })).error.code, 'INVALID_ARGUMENT');
  }
});

test('terrain_step平移、上/下台阶、下降和跳搭后均恢复原始yaw与pitch', async t => {
  for (const kind of ['flat', 'ascend', 'descend', 'down', 'up']) {
    const f = fixture(t);
    f.bot.entity.yaw = 0.73; f.bot.entity.pitch = -0.29;
    let args = { direction: 'east', mode: kind };
    if (kind === 'ascend') { f.set('stone', 1, 64, 0); f.set('stone', 1, 65, 0); }
    if (kind === 'descend') f.set('stone', 1, 64, 0);
    if (kind === 'flat') { f.set('stone', 1, 64, 0); f.set('stone', 1, 65, 0); }
    if (kind === 'down' || kind === 'up') args = { direction: kind, place_delay_ms: 300 };
    const r = await f.drive(f.run('terrain_step', args));
    assert.equal(r.success, true, `${kind}: ${JSON.stringify(r)}`);
    assert.equal(r.data.status, 'completed');
    assert.equal(f.bot.entity.yaw, 0.73, kind); assert.equal(f.bot.entity.pitch, -0.29, kind);
  }
});

test('terrain_step已转头后发生挖掘错误仍恢复朝向，停止后不再发送恢复转头', async t => {
  const f = fixture(t); f.set('stone', 1, 65, 0);
  f.bot.entity.yaw = 0.61; f.bot.entity.pitch = 0.22;
  f.bot.dig = async b => { await f.bot.lookAt(b.position); throw new Error('controlled dig failure'); };
  const failed = await f.drive(f.run('terrain_step', { direction: 'east' }));
  assert.equal(failed.success, false); assert.equal(f.bot.entity.yaw, 0.61); assert.equal(f.bot.entity.pitch, 0.22);
  let viewsAfterStop = 0, stopped = false;
  const originalLook = f.bot.look;
  f.bot.look = async (...args) => { if (stopped) viewsAfterStop++; return originalLook(...args); };
  f.set('air', 1, 65, 0);
  const cancelled = await f.drive(f.run('terrain_step', { direction: 'east' }), { onTick: async i => {
    if (i === 3) { stopped = true; await f.run('stop_movement', {}); }
  } });
  assert.equal(cancelled.success, false); assert.equal(viewsAfterStop, 0);
});

test('5×4×3实物区域：逐片自上而下蛇形，跨15个批次持续推进且无需跳搭', async t => {
  const f = fixture(t);
  f.bot.entity.position = new Vec3(2.5, 64, -0.5);
  for (let z = 0; z < 4; z++) for (let y = 64; y <= 66; y++) for (let x = 0; x < 5; x++) f.set('stone', x, y, z);
  const bounds = { min: { x: 0, y: 64, z: 0 }, max: { x: 4, y: 66, z: 3 } };
  let result;
  for (let batch = 0; batch < 15; batch++) {
    result = await f.drive(f.run('excavate_region_batch', { bounds, max_blocks: 4, max_steps: 16 }, `slice-batch-${batch}`));
    assert.equal(result.success, true, JSON.stringify(result)); assert.equal(result.data.error, null, JSON.stringify(result));
    assert.equal(result.data.sequence.entrySide, 'north');
    assert.equal(result.data.sequence.pattern, 'front_slice_serpentine');
    assert.equal(result.data.dugBlocks.length, 4);
    assert.equal(result.data.remaining, 60 - (batch + 1) * 4);
    if (batch === 0) {
      // 换到另一侧再提交新批次，不能重新选择首行方向或改变下一目标。
      f.bot.entity.position = new Vec3(4.5, 64, -0.5);
    }
  }
  const ascending = [0, 1, 2, 3, 4], descending = [4, 3, 2, 1, 0];
  const expectedRows = [
    [ascending, descending, ascending], [descending, ascending, descending],
    [ascending, descending, ascending], [descending, ascending, descending],
  ];
  const expected = expectedRows.flatMap((rows, z) => rows.flatMap((xs, row) => xs.map(x => [x, 66 - row, z])));
  assert.deepEqual(f.digs.map(p => [p.x, p.y, p.z]), expected);
  assert.equal(result.data.done, true); assert.equal(f.placements.length, 0);
  assert.ok(f.bot.entity.position.z >= 2 && f.bot.entity.position.z < 3, '必须逐片进入上一片空通道');
  for (let x = 0; x < 5; x++) for (let z = 0; z < 4; z++) assert.equal(f.bot.blockAt(new Vec3(x, 63, z)).name, 'stone');
});

test('目标在接近中保持锁定，批次步数用完后继续同一坐标', async t => {
  const f = fixture(t); f.set('iron_ore', 10, 64, 0); f.set('iron_ore', 10, 64, 1);
  const args = { bounds: { min: { x: 10, y: 64, z: 0 }, max: { x: 10, y: 64, z: 1 } },
    entry_side: 'west', max_blocks: 1, max_steps: 1 };
  for (let i = 0; i < 3; i++) {
    const r = await f.drive(f.run('excavate_region_batch', args));
    assert.equal(r.data.done, false); assert.equal(r.data.error.code, 'BATCH_STEP_LIMIT');
    assert.deepEqual(r.data.sequence.nextTarget, { x: 10, y: 64, z: 0 });
    assert.equal(r.data.targetHistory.length, 1);
    assert.deepEqual(r.data.targetHistory[0].position, { x: 10, y: 64, z: 0 });
  }
  assert.equal(f.digs.length, 0);
});

test('显式进入面固定顺序，停止后才允许从另一面重新开始', async t => {
  const f = fixture(t);
  f.set('iron_ore', 2, 64, 0); f.set('iron_ore', 2, 64, 1);
  const args = { bounds: { min: { x: 2, y: 64, z: 0 }, max: { x: 2, y: 64, z: 1 } }, max_blocks: 1 };
  const r = await f.drive(f.run('excavate_region_batch', { ...args, entry_side: 'south' }));
  assert.equal(r.data.sequence.entrySide, 'south'); assert.equal(r.data.dugBlocks[0].position.z, 1);
  const conflict = await f.run('excavate_region_batch', { ...args, entry_side: 'north' });
  assert.equal(conflict.error.code, 'ENTRY_SIDE_CONFLICT');
  await f.run('stop_movement', {});
  const next = await f.drive(f.run('excavate_region_batch', { ...args, entry_side: 'north' }));
  assert.equal(next.data.sequence.entrySide, 'north'); assert.equal(next.data.done, true);
});

test('四个进入面的队列及偶数高度的片间衔接均固定，方块键顺序不改变作业', async t => {
  const { createSliceOrder } = require('../src/tools/mining/excavation-order');
  const bounds = { min: { x: 0, y: 64, z: 0 }, max: { x: 2, y: 65, z: 2 } };
  for (const [side, origin, depthAxis, start, end] of [
    ['north', new Vec3(1.5, 64, -0.5), 'z', 0, 2], ['south', new Vec3(1.5, 64, 3.5), 'z', 2, 0],
    ['west', new Vec3(-0.5, 64, 1.5), 'x', 0, 2], ['east', new Vec3(3.5, 64, 1.5), 'x', 2, 0],
  ]) {
    const plan = createSliceOrder(bounds, origin);
    assert.equal(plan.entrySide, side); assert.equal(plan.order.length, 18);
    assert.equal(plan.order[0].position[depthAxis], start); assert.equal(plan.order.at(-1).position[depthAxis], end);
    assert.equal(plan.order[5].position[plan.widthAxis], plan.order[6].position[plan.widthAxis]);
    assert.equal(new Set(plan.order.map(e => e.position.toString())).size, 18);
  }
  const f = fixture(t); f.set('iron_ore', 2, 64, 0); f.set('iron_ore', 3, 64, 0);
  const a = { bounds: { min: { x: 2, y: 64, z: 0 }, max: { x: 3, y: 64, z: 0 } }, entry_side: 'north', max_blocks: 1 };
  await f.drive(f.run('excavate_region_batch', a));
  const b = { ...a, bounds: { min: { z: 0, y: 64, x: 2 }, max: { z: 0, y: 64, x: 3 } }, entry_side: 'south' };
  assert.equal((await f.run('excavate_region_batch', b)).error.code, 'ENTRY_SIDE_CONFLICT');
});

test('用户temp.md场景：负高度12块石头挖完，下降后残余水平速度不会卡住居中', async t => {
  const f = fixture(t, { origin: new Vec3(-5.5, -60, 85.75) });
  for (let x = -8; x <= -7; x++) for (let y = -60; y <= -59; y++) for (let z = 84; z <= 86; z++) f.set('stone', x, y, z);
  for (let i = 0; i < 3; i++) await f.tick(); // 模拟已进入游戏并站稳后再发指令。
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const r = await f.drive(f.run('excavate_region_batch', {
    bounds: { min: { x: -8, y: -60, z: 84 }, max: { x: -7, y: -59, z: 86 } }, max_blocks: 16, max_steps: 16,
  }), { onTick: () => t.mock.timers.tick(50), maxTicks: 450 });
  assert.equal(r.success, true, JSON.stringify(r));
  assert.equal(r.data.error, null, JSON.stringify(r));
  assert.equal(r.data.done, true); assert.equal(r.data.remaining, 0);
  assert.equal(f.digs.length, 12); assert.equal(f.placements.length, 0);
  assert.equal(r.data.sequence.entrySide, 'east'); assert.equal(r.data.sequence.widthStart, 'max');
});

test('日志中的0.146格偏移在新0.2格容差内直接完成，过程中不潜行', async t => {
  const f = fixture(t, { origin: new Vec3(-7.479569449852774, -60, 84.64474593892132) });
  // 最后两块未挖的石头位于落地点南边，重现窄通道碰撞条件。
  f.set('stone', -8, -60, 85); f.set('stone', -8, -60, 86);
  for (let i = 0; i < 3; i++) await f.tick();
  const target = new Vec3(-7.5, -60, 84.5);
  assert.ok(Math.hypot(f.bot.entity.position.x - target.x, f.bot.entity.position.z - target.z) > 0.13);
  const initial = f.bot.entity.position.clone();
  const originalControl = f.bot.setControlState;
  f.bot.setControlState = (name, value) => {
    assert.ok(name !== 'sneak' || value !== true, '逐格移动不得开启潜行');
    originalControl(name, value);
  };
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const result = await f.drive(f.movement.terrainMove('Steve', target, { kind: 'drop' }),
    { onTick: () => t.mock.timers.tick(50), maxTicks: 150 });
  assert.equal(result.ok, true, JSON.stringify(result));
  assert.ok(f.bot.entity.position.distanceTo(target) <= 0.2);
  assert.ok(f.bot.entity.position.distanceTo(initial) < 0.001, '容差内不应为强制居中来回调整');
  assert.ok(Math.hypot(f.bot.entity.velocity.x, f.bot.entity.velocity.z) <= 0.04);
  assert.equal(f.bot.entity.onGround, true);
  assert.ok(Object.values(f.bot.controlState).every(v => !v));
});

test('用户给出的整数初始坐标(-6,-60,85)也能完成同一12格区域', async t => {
  const f = fixture(t, { origin: new Vec3(-6, -60, 85) });
  for (let x = -8; x <= -7; x++) for (let y = -60; y <= -59; y++) for (let z = 84; z <= 86; z++) f.set('stone', x, y, z);
  for (let i = 0; i < 3; i++) await f.tick();
  t.mock.timers.enable({ apis: ['setTimeout'] });
  const r = await f.drive(f.run('excavate_region_batch', {
    bounds: { min: { x: -8, y: -60, z: 84 }, max: { x: -7, y: -59, z: 86 } }, max_blocks: 16, max_steps: 16,
  }), { onTick: () => t.mock.timers.tick(50), maxTicks: 450 });
  assert.equal(r.success, true, JSON.stringify(r)); assert.equal(r.data.error, null, JSON.stringify(r));
  assert.equal(r.data.done, true); assert.equal(r.data.remaining, 0);
  assert.equal(f.digs.length, 12); assert.equal(f.placements.length, 0);
});

test('无需潜行：超过0.2格的落地偏移仍主动纠正，平移和升降保留实际落地核验', async t => {
  const f = fixture(t);
  f.bot.entity.position = new Vec3(0.82, 64, 0.5);
  for (let i = 0; i < 3; i++) await f.tick();
  let sneakStarts = 0;
  const originalControl = f.bot.setControlState;
  f.bot.setControlState = (name, value) => { if (name === 'sneak' && value) sneakStarts++; originalControl(name, value); };
  const target = new Vec3(0.5, 64, 0.5);
  const result = await f.drive(f.movement.terrainMove('Steve', target, { kind: 'drop' }));
  assert.equal(result.ok, true, JSON.stringify(result));
  assert.ok(f.bot.entity.position.distanceTo(target) <= 0.2);
  assert.equal(sneakStarts, 0);
  const step = await f.drive(f.run('terrain_step', { direction: 'east' }));
  assert.equal(step.success, true, JSON.stringify(step));
  assert.equal(sneakStarts, 0); assert.equal(f.bot.entity.onGround, true);
});

test('单次调用期间补回已挖方块会报REGION_CHANGED，即使恰好用满本批挖掘数', async t => {
  const f = fixture(t); f.set('stone', 2, 64, 0); f.set('stone', 3, 64, 0);
  for (let i = 0; i < 3; i++) await f.tick();
  const originalDig = f.bot.dig;
  f.bot.dig = async block => {
    if (block.position.x === 3) f.set('stone', 2, 64, 0); // 挖第二块时外部补回第一块。
    await originalDig(block);
  };
  const args = { bounds: { min: { x: 2, y: 64, z: 0 }, max: { x: 3, y: 64, z: 0 } }, max_blocks: 2 };
  const result = await f.drive(f.run('excavate_region_batch', args));
  assert.equal(result.data.done, false); assert.equal(result.data.remaining, 1);
  assert.equal(result.data.error.code, 'REGION_CHANGED'); assert.equal(f.digs.length, 2);
  const next = await f.drive(f.run('excavate_region_batch', args));
  assert.equal(next.data.error, null, JSON.stringify(next)); assert.equal(next.data.done, true);
  assert.equal(next.data.dugBlocks[0].position.x, 2);
});

test('全部挖完后的新批次允许重建区域，同requestId仍只回放原结果', async t => {
  const f = fixture(t); f.set('stone', 2, 64, 0); f.set('stone', 3, 64, 0);
  const args = { bounds: { min: { x: 2, y: 64, z: 0 }, max: { x: 3, y: 64, z: 0 } }, entry_side: 'north', max_blocks: 2 };
  const first = await f.drive(f.run('excavate_region_batch', args, 'refill1'));
  assert.equal(first.data.done, true);
  f.set('stone', 2, 64, 0); f.set('stone', 3, 64, 0);
  assert.deepEqual(await f.run('excavate_region_batch', args, 'refill1'), first);
  assert.equal(f.digs.length, 2);
  const next = await f.drive(f.run('excavate_region_batch', args, 'refill2'));
  assert.equal(next.data.error, null, JSON.stringify(next)); assert.equal(next.data.done, true);
  assert.deepEqual(next.data.dugBlocks.map(b => b.position.x), [2, 3]);
  assert.equal(next.data.sequence.entrySide, 'north'); assert.equal(f.digs.length, 4);
});

test('未挖完的批次之间补放旧位置，下批按原蛇形队列重新处理而非报区域变化', async t => {
  const f = fixture(t); f.set('stone', 2, 64, 0); f.set('stone', 3, 64, 0);
  const args = { bounds: { min: { x: 2, y: 64, z: 0 }, max: { x: 3, y: 64, z: 0 } }, entry_side: 'north', max_blocks: 1 };
  const first = await f.drive(f.run('excavate_region_batch', args));
  assert.equal(first.data.done, false); assert.equal(first.data.sequence.cursor, 1);
  f.set('stone', 2, 64, 0);
  const next = await f.drive(f.run('excavate_region_batch', args));
  assert.equal(next.data.error, null); assert.equal(next.data.dugBlocks[0].position.x, 2);
  assert.equal(next.data.sequence.entrySide, first.data.sequence.entrySide);
  assert.equal(next.data.remaining, 1);
});
