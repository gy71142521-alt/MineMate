const test = require('node:test');
const assert = require('node:assert/strict');
const { Vec3 } = require('vec3');
const register = require('../src/tools/building');

function fixture() {
  const tools = {};
  register({ register: definition => { tools[definition.name] = definition; } });
  const world = new Map();
  const center = new Vec3(-8, -20, -12);
  const stack = { name: 'oak_planks', type: 2, count: 55 };
  const bot = {
    game: { minY: -64, height: 384 },
    registry: require('minecraft-data')('1.21.4'), entities: {},
    entity: { position: center.offset(0.5, 0, 0.5), onGround: true },
    inventory: { items: () => stack.count ? [stack] : [] },
    blockAt(p) {
      const name = world.get(p.toString()) ?? (p.y === center.y - 1 ? 'grass_block' : 'air');
      return { name, boundingBox: name === 'air' ? 'empty' : 'block', position: p };
    },
    async equip(item) { bot.heldItem = item; },
    async placeBlock(reference, face) {
      const target = reference.position.plus(face);
      assert.equal(bot.blockAt(target).name, 'air');
      world.set(target.toString(), stack.name);
      stack.count--;
    }
  };
  const ctx = { bot, step: async f => f(), check() {}, pause: async () => {} };
  const inspect = (args = {}) => tools.inspect_house_site.execute(ctx, args);
  const build = (placed, size) => tools.build_house_batch.execute(ctx, { center, block_name: stack.name, placed, size });
  return { ctx, bot, center, stack, world, inspect, build };
}

test('小屋逐批使用真实放置检查，55块完整围墙和屋顶，北门、室内和出口畅通', async () => {
  const { inspect, build, world, stack, center, bot } = fixture();
  const initial = inspect();
  assert.equal(initial.block_name, 'oak_planks');
  assert.equal(initial.required, 55);
  bot.entities.seed = { name: 'item', isValid: true, position: center.offset(-0.5, 0, -1.5) };
  let placed = 0;
  for (let batch = 0; batch < 7; batch++) {
    const result = await build(placed);
    assert.equal(result.status, 'completed');
    assert.equal(result.placed, Math.min(placed + 8, 55));
    placed = result.placed;
  }
  assert.equal(world.size, 55);
  assert.equal(stack.count, 0);
  for (let x = -2; x <= 2; x++) for (let y = 0; y <= 2; y++) for (let z = -2; z <= 2; z++) {
    const wall = Math.max(Math.abs(x), Math.abs(z)) === 2 && !(x === 0 && z === -2);
    assert.equal(bot.blockAt(center.offset(x, y, z)).name, y === 2 || wall ? stack.name : 'air');
  }
  const args = { center, block_name: stack.name, placed };
  assert.equal(inspect(args).complete, true);
  world.set(center.offset(0, 0, -3).toString(), 'chest');
  assert.equal(inspect(args).complete, false);
});

test('未指定材料可以用采矿得到的砂岩建房，不能使用会下落的沙子', async () => {
  for (const name of ['sandstone', 'red_sandstone']) {
    const f = fixture();
    f.stack.name = name;
    f.stack.count = 38;
    assert.equal(f.inspect({ size: 3 }).block_name, name);
    for (let i = 0; i < 23; i += 8) await f.build(i, 3);
    assert.equal(f.stack.count, 15);
    assert.ok(f.inspect({ center: f.center, size: 3, block_name: name, placed: 23 }).complete);
    assert.throws(() => f.inspect({ block_name: name.replace('stone', '') }), { code: 'UNSUPPORTED_MATERIAL' });
  }
});

test('3×3 紧凑屋需要23块，保留北门与两格净空，屋顶全封闭', async () => {
  const f = fixture();
  f.stack.count = 23;
  assert.equal(f.inspect({ size: 3 }).required, 23);
  for (let placed = 0; placed < 23; placed += 8) {
    const r = await f.build(placed, 3);
    assert.equal(r.placed, Math.min(placed + 8, 23));
  }
  assert.equal(f.stack.count, 0);
  assert.equal(f.world.size, 23);
  for (let y = 0; y < 2; y++) for (const z of [-1, 0]) {
    assert.equal(f.bot.blockAt(f.center.offset(0, y, z)).name, 'air');
  }
  for (let x = -1; x <= 1; x++) for (let z = -1; z <= 1; z++) {
    assert.equal(f.bot.blockAt(f.center.offset(x, 2, z)).name, 'oak_planks');
  }
  assert.equal(f.inspect({ center: f.center, block_name: f.stack.name, size: 3, placed: 23 }).complete, true);
  assert.equal(f.inspect({ center: f.center, block_name: f.stack.name, placed: 23 }).complete, false);
});

test('不足、碰撞、外部补放或不在中心均不放，禁止覆盖与跳过进度', async () => {
  const f = fixture();
  f.stack.count = 54;
  await assert.rejects(f.build(0), { code: 'ITEMS_INSUFFICIENT' });
  f.stack.count++;
  f.bot.entity.onGround = false;
  await assert.rejects(f.build(0), { code: 'NOT_AT_SITE' });
  f.bot.entity.onGround = true;
  f.bot.entities.player = { isValid: true, position: f.center.offset(-0.5, 0, -1.5) };
  await assert.rejects(f.build(0), { code: 'ENTITY_COLLISION' });
  delete f.bot.entities.player;
  await assert.rejects(f.build(8), { code: 'SITE_CHANGED' });
  f.world.set(f.center.offset(1, 1, 0).toString(), 'chest');
  await assert.rejects(f.build(0), { code: 'SITE_CHANGED' });
  assert.equal(f.stack.count, 55);
  assert.notDeepEqual(f.inspect().center, { x: -8, y: -20, z: -12 });
  assert.throws(() => f.inspect({ block_name: 'tnt' }), { code: 'UNSUPPORTED_MATERIAL' });
  f.bot.blockAt = () => null;
  assert.throws(() => f.inspect(), { code: 'NO_HOUSE_SITE' });
});

test('雪地选址只列无碰撞单层雪，厚雪与细雪始终拒绝', () => {
  const f = fixture();
  const point = f.center.offset(1, 0, 0);
  const base = f.bot.blockAt;
  let cover = { name: 'snow', shapes: [] };
  f.bot.blockAt = p => p.equals(point) ? cover : base(p);
  const inspect = () => f.inspect({ center: f.center, size: 3 });
  assert.deepEqual(inspect().grass, [{ x: point.x, y: point.y, z: point.z, plant: 'snow' }]);
  cover = { name: 'snow', shapes: [[0, 0, 0, 1, 0.125, 1]] };
  assert.equal(inspect().valid, false);
  cover = { name: 'powder_snow', shapes: [] };
  assert.equal(inspect().valid, false);
});

test('只读选址可跨一级地形，不把小麦、液体和未加载格当成可清理的草', () => {
  const f = fixture(), site = f.center.offset(6, 1, 0);
  const plant = site.offset(2, 0, 0);
  f.bot.blockAt = p => {
    if (Math.abs(p.x - site.x) > 2 || p.z < site.z - 3 || p.z > site.z + 2) return null;
    if (p.y === site.y - 1) return { name: 'grass_block', boundingBox: 'block' };
    return { name: f.world.get(p.toString()) ?? 'air', boundingBox: 'empty' };
  };
  for (const name of ['water', 'wheat', 'lava', 'chest']) {
    f.world.set(plant.toString(), name);
    assert.throws(() => f.inspect(), { code: 'NO_HOUSE_SITE' });
  }
  f.world.set(plant.toString(), 'short_grass');
  assert.deepEqual(f.inspect().grass, [{ x: plant.x, y: plant.y, z: plant.z }]);
  assert.equal(f.world.size, 1);
});

test('库存未扣减立即停止，取消时不继续放块', async () => {
  const f = fixture();
  f.ctx.pause = async () => { f.stack.count++; };
  assert.equal((await f.build(0)).status, 'uncertain');
  assert.equal(f.world.size, 1);
  const g = fixture();
  g.ctx.pause = async () => { g.ctx.check = () => { throw new Error('cancelled'); }; };
  await assert.rejects(g.build(0), /cancelled/);
  assert.equal(g.world.size, 1);
});
