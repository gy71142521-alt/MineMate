// Python Skill→真实Node HTTP/registry/世界/pathfinder/物理；窗口回执受控，不连接Minecraft。
const { Vec3 } = require('vec3');
const { fixture } = require('./test-support/physics');
const { createPerception } = require('./src/tools/perception');
const { createApiServer } = require('./src/httpServer');
const callbacks = [];
const context = { mock: { method(o, k, v) { Object.defineProperty(o, k, { value: v, configurable: true }); } },
  after(fn) { callbacks.push(fn); } };
const logger = { log() {}, error() {}, warn() {} };
const f = fixture(context, { perceptionFactory: (bot, movement) => createPerception(bot, { movement, logger }) });
const { bot, movement, perception, tools } = f;
bot.username = 'MineMate'; bot.health = 20; bot.tools = tools;
bot.inventory.slots = f.inventory;
const locations = [new Vec3(3, 64, 0), new Vec3(8, 64, 0)];
for (const p of locations) f.set('barrel', p.x, p.y, p.z);
const inventories = locations.map((_, i) => {
  const slots = Array(63).fill(null);
  for (const [slot, name, count] of i ? [] : [[0, 'diamond', 1], [2, 'coal', 1], [8, 'oak_log', 64]]) {
    slots[slot] = { name, count, slot, nbt: { preserve: true } };
  }
  return slots;
});
const originalContents = JSON.stringify(inventories);
bot.findBlocks = args => locations.filter(p => args.matching.includes(bot.blockAt(p).type) &&
  p.distanceTo(bot.entity.position) <= args.maxDistance).slice(0, args.count);
bot.openContainer = async block => {
  const index = locations.findIndex(p => p.equals(block.position));
  if (index < 0) throw new Error('unknown test container');
  const win = { slots: inventories[index], inventoryStart: 27, inventoryEnd: 63, type: 'minecraft:generic_9x3' };
  bot.currentWindow = win;
  return win;
};
bot.closeWindow = async () => {
  if (JSON.stringify(inventories) !== originalContents) throw new Error('registration mutated container');
  bot.currentWindow = null;
};
bot.mineMateStatus = () => ({ connected: true, spawned: true });
const server = createApiServer({ bot, movement, perception, logger });
server.listen(0, '127.0.0.1', () => console.log(server.address().port));
let ticking = false;
const timer = setInterval(async () => { if (ticking) return; ticking = true;
  try { await f.tick(); } finally { ticking = false; } }, 5);
process.on('SIGTERM', () => { clearInterval(timer); for (const cleanup of callbacks) cleanup(); server.close(); });
