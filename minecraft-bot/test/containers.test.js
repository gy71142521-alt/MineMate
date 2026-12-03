const test = require('node:test');
const assert = require('node:assert/strict');
const { Vec3 } = require('vec3');
const { fixture } = require('../test-support/physics');
const { CATEGORIES, classifyItem, classifySlots } = require('../src/tools/interaction/classification');
const { containerIdentity } = require('../src/tools/interaction/containers');

function chest(f, p, properties = { facing: 'north', type: 'single' }) {
  const r = f.bot.registry.blocksByName.chest, Block = require('prismarine-block')(f.bot.registry);
  const id = Array.from({ length: r.maxStateId - r.minStateId + 1 }, (_, i) => i + r.minStateId)
    .find(id => { const props = Block.fromStateId(id, 0).getProperties(); return !props.waterlogged && props.type === properties.type && props.facing === properties.facing; });
  f.bot.world.setBlockStateId(p, id);
}

function window(f, size = 27, contents = []) {
  const slots = Array(size + 36).fill(null);
  for (const [slot, name, count] of contents) slots[slot] = { name, count, slot, nbt: { preserved: true } };
  const w = { slots, inventoryStart: size, inventoryEnd: size + 36, type: 'minecraft:generic_9x3' };
  f.bot.openContainer = async () => { f.bot.currentWindow = w; return w; };
  f.bot.closeWindow = async value => { assert.equal(value, w); f.bot.currentWindow = null; };
  return w;
}

test('分类按明确规则优先，运行时食物/装备/方块属性回退，未知物品不猜价值', t => {
  const f = fixture(t), r = f.bot.registry;
  for (const [category, names] of Object.entries({
    minerals: ['raw_iron', 'iron_ingot', 'gold_nugget', 'coal', 'charcoal', 'deepslate_diamond_ore', 'netherite_scrap', 'quartz_block'],
    equipment: ['iron_helmet', 'diamond_sword', 'wooden_axe', 'shield', 'fishing_rod', 'elytra'],
    tools: ['milk_bucket', 'water_bucket', 'torch', 'iron_horse_armor', 'ender_eye'],
    brewing: ['redstone', 'redstone_block', 'potion', 'glass_bottle', 'gunpowder', 'spider_eye'],
    enchanting: ['lapis_lazuli', 'lapis_block', 'book', 'enchanted_book'],
    food: ['bread', 'golden_apple', 'apple', 'beef'],
    biomass: ['oak_sapling', 'wheat_seeds', 'sugar_cane', 'poppy', 'lily_of_the_valley'],
    blocks: ['oak_log', 'stone', 'copper_bulb'], misc: ['paper', 'unknown_mod:ore'],
  })) for (const name of names) assert.equal(classifyItem(r, name).category, category, name);
});

test('箱子分类以非空槽位而非数量计数，严格大于50%，空箱未分类', t => {
  const r = fixture(t).bot.registry;
  const item = (name, count, slot) => ({ name, count, slot });
  assert.equal(classifySlots(r, []).classification.inferredCategory, 'unclassified');
  const split = classifySlots(r, [item('diamond', 1, 0), item('dirt', 64, 1)]);
  assert.equal(split.classification.inferredCategory, 'mixed');
  const majority = classifySlots(r, [item('diamond', 1, 0), item('coal', 1, 2), item('dirt', 64, 9)]);
  assert.equal(majority.classification.inferredCategory, 'minerals');
  assert.equal(majority.classification.occupiedSlots, 3);
  assert.equal(majority.classification.dominantRatio, 2 / 3);
  assert.equal(Object.keys(majority.classification.slotCounts).length, CATEGORIES.length);
});

test('四种朝向双箱两半归一，扫描不重复；半箱区块未知时不伪造单箱', t => {
  const f = fixture(t);
  for (const [facing, delta] of Object.entries({ north: [1, 0], east: [0, 1], south: [-1, 0], west: [0, -1] })) {
    const p = new Vec3(1, 64, 1), q = p.offset(delta[0], 0, delta[1]);
    chest(f, p, { facing, type: 'left' }); chest(f, q, { facing, type: 'right' });
    const first = containerIdentity(f.bot, f.bot.blockAt(p)), second = containerIdentity(f.bot, f.bot.blockAt(q));
    assert.deepEqual(first, second, facing);
    assert.equal(first.positions.length, 2);
    assert.equal(first.pairingComplete, true);
    f.set('air', p.x, p.y, p.z); f.set('air', q.x, q.y, q.z);
  }
  chest(f, new Vec3(1, 64, 1), { facing: 'north', type: 'left' });
  assert.equal(containerIdentity(f.bot, f.bot.blockAt(new Vec3(1, 64, 1))).pairingComplete, false);
});

test('只读发现有三维范围/数量上限并报告截断，不开箱不改世界', async t => {
  const f = fixture(t);
  chest(f, new Vec3(1, 64, 0)); chest(f, new Vec3(2, 64, 0));
  f.set('barrel', 1, 75, 0);
  f.bot.findBlocks = ({ matching, maxDistance, count }) => [new Vec3(1, 64, 0), new Vec3(2, 64, 0), new Vec3(1, 75, 0)]
    .filter(p => matching.includes(f.bot.blockAt(p).type) && p.distanceTo(f.bot.entity.position) <= maxDistance).slice(0, count);
  const result = await f.run('inspect_containers', { radius: 5, max_results: 1 });
  assert.equal(result.data.containers.length, 1); assert.equal(result.data.truncated, true);
  assert.equal(result.data.inventoryObserved, false); assert.equal(result.data.coverageComplete, false);
  assert.equal(f.bot.currentWindow, undefined); assert.equal(f.digs.length, 0);
  assert.equal((await f.run('inspect_containers', { radius: 17 })).error.code, 'INVALID_ARGUMENT');
  assert.equal((await f.run('inspect_containers', { position: { x: 2, y: 66, z: 0 } })).data.exists, false);
  const original = f.bot.blockAt; f.bot.blockAt = () => null;
  assert.equal((await f.run('inspect_containers', { position: { x: 1, y: 64, z: 0 } })).error.code, 'CHUNK_UNAVAILABLE');
  f.bot.blockAt = original;
});

test('双箱扫描去重，真实开箱返回54槽分类摘要，物品/NBT保持原样且窗口关闭', async t => {
  const f = fixture(t), p = new Vec3(1, 64, 0), q = p.offset(1, 0, 0);
  chest(f, p, { facing: 'north', type: 'left' }); chest(f, q, { facing: 'north', type: 'right' });
  f.bot.findBlocks = () => [p, q];
  const discovered = await f.run('inspect_containers', {});
  assert.equal(discovered.data.containers.length, 1);
  const w = window(f, 54, [[0, 'diamond', 1], [13, 'coal', 3], [30, 'oak_log', 64]]), original = structuredClone(w.slots);
  const result = await f.run('open_container', { position: { x: 1, y: 64, z: 0 } });
  assert.equal(result.success, true, JSON.stringify(result));
  assert.equal(result.data.containerId, discovered.data.containers[0].containerId);
  assert.equal(result.data.classification.inferredCategory, 'minerals');
  assert.equal(result.data.emptySlots, 51); assert.equal(result.data.capacity, 54);
  assert.deepEqual(w.slots, original); assert.equal(f.bot.currentWindow, null);
});

test('箱体容量不符、遮挡与取消不会留下窗口或写入物品', async t => {
  const f = fixture(t); chest(f, new Vec3(1, 64, 0));
  window(f, 54);
  const p = { position: { x: 1, y: 64, z: 0 } };
  assert.equal((await f.run('open_container', p)).error.code, 'CONTAINER_CHANGED');
  assert.equal(f.bot.currentWindow, null);
  f.bot.canSeeBlock = () => false;
  assert.equal((await f.run('open_container', p)).error.code, 'NO_LINE_OF_SIGHT');
  f.bot.canSeeBlock = () => true;
  let release;
  const w = window(f);
  f.bot.openContainer = () => new Promise(resolve => { release = () => { f.bot.currentWindow = w; resolve(w); }; });
  const pending = f.run('open_container', p); f.tools.cancel('Steve');
  assert.equal((await pending).error.code, 'CANCELLED');
  release(); await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.bot.currentWindow, null); assert.equal(f.digs.length, 0);
});
