const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { Vec3 } = require('vec3');
const { createToolSystem } = require('../src/tools');
const { createMovementController } = require('../src/tools/movement');

// 使用真实方块、世界、pathfinder和物理模拟；服务器挖掘/放置回执用受控世界更新替代。
function fixture(t, { ownerUsername = '', origin = new Vec3(0.5, 64, 0.5), perceptionFactory, setupMovement } = {}) {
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
  setupMovement?.(movement);
  const perception = perceptionFactory?.(bot, movement);
  const tools = createToolSystem(bot, { movement, perception, ownerUsername, logger: { log() {}, error() {} } });
  tools.guardMovement(); bot.emit('spawn');
  t.after(() => { tools.dispose(); movement.dispose(); perception?.dispose(); });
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
  return { bot, set, tools, movement, perception, digs, placements, inventory, tick, drive,
    run: (name, args, id) => tools.execute(name, args, 'Steve', id) };
}

module.exports = { fixture };
