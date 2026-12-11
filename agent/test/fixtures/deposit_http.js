// 真实HTTP/工具注册表/世界/寻路物理；窗口和物品转移回执受控，不连接Minecraft。
const { Vec3 } = require('vec3');
const { fixture } = require('./test-support/physics');
const { createPerception } = require('./src/tools/perception');
const { createApiServer } = require('./src/httpServer');
const { isDeepStrictEqual } = require('node:util');
const Item = require('prismarine-item')('1.21.4');
const windows = require('prismarine-windows')('1.21.4');
const callbacks = [];
const context = { mock: { method(o, k, v) { Object.defineProperty(o, k, { value: v, configurable: true }); } }, after(f) { callbacks.push(f); } };
const logger = { log() {}, error() {}, warn() {} };
const f = fixture(context, { perceptionFactory: (bot, movement) => createPerception(bot, { movement, logger }) });
const { bot, movement, perception, tools, inventory } = f;
bot.username = 'MineMate'; bot.health = 20; bot.tools = tools; bot.chat = () => {};
inventory.splice(0, inventory.length, new Item(bot.registry.itemsByName.iron_pickaxe.id, 1, 0));
bot.inventory.slots = inventory;
bot.inventory.items = () => inventory.filter(i => i && i.count > 0);
bot.inventory.emptySlotCount = () => 36 - bot.inventory.items().length;
const locations = [new Vec3(3, 64, 0), new Vec3(8, 64, 0)];
const boxes = locations.map(() => Array(27).fill(null));
for (const p of locations) f.set('barrel', p.x, p.y, p.z);
bot.findBlocks = args => locations.filter(p => {
  const block = bot.blockAt(p);
  const matches = typeof args.matching === 'function' ? args.matching(block)
    : Array.isArray(args.matching) ? args.matching.includes(block.type) : args.matching === block.type;
  return matches && p.distanceTo(bot.entity.position) <= args.maxDistance;
}).slice(0, args.count);
function item(name, n) { return new Item(bot.registry.itemsByName[name].id, n, 0); }
const clone = i => i ? Object.assign(new Item(i.type, i.count, i.metadata), i) : null;
boxes[0][0] = item('coal', 1);
boxes[1][0] = item('iron_ingot', 64);
boxes[1][1] = item('iron_ingot', 64);
boxes[1][2] = item('iron_ingot', 2);
bot.openContainer = async block => {
  const index = locations.findIndex(p => p.equals(block.position));
  const w = windows.createWindow(index + 1, 'minecraft:generic_9x3', 'barrel');
  const slots = w.slots;
  boxes[index].forEach((i, n) => { slots[n] = clone(i); });
  bot.inventory.items().forEach((i, n) => { slots[27 + n] = clone(i); });
  const move = (deposit, type, metadata, amount, nbt) => {
    const start = deposit ? 27 : 0, end = deposit ? 63 : 27;
    const destStart = deposit ? 0 : 27, destEnd = deposit ? 27 : 63;
    for (let n = 0; n < amount; n++) {
      const from = slots.slice(start, end).find(i => i && i.count > 0 && i.type === type &&
        (metadata == null || metadata === i.metadata) && (nbt == null || isDeepStrictEqual(nbt, i.nbt)));
      if (!from) throw new Error('missing source');
      let to = -1;
      for (let i = destStart; i < destEnd; i++) if (slots[i]?.type === type && slots[i].count < slots[i].stackSize) { to = i; break; }
      if (to < 0) for (let i = destStart; i < destEnd; i++) if (!slots[i]) { to = i; break; }
      if (to < 0) throw new Error('no capacity');
      if (!slots[to]) { slots[to] = clone(from); slots[to].count = 0; }
      slots[to].count++; from.count--;
      if (from.count === 0) slots[slots.indexOf(from)] = null;
    }
  };
  w.deposit = async (...args) => move(true, ...args);
  w.withdraw = async (...args) => move(false, ...args);
  w._index = index; bot.currentWindow = w; return w;
};
bot.clickWindow = async (slot, mouseButton, mode) => {
  bot.currentWindow.acceptClick({ slot, mouseButton, mode });
};
bot.closeWindow = async w => {
  boxes[w._index] = w.slots.slice(0, 27).map(clone);
  inventory.splice(0, inventory.length, ...w.slots.slice(27, 63).filter(Boolean).map(clone));
  bot.currentWindow = null;
};
bot.mineMateStatus = () => ({ connected: true, spawned: true });
const server = createApiServer({ bot, movement, perception, logger });
server.listen(0, '127.0.0.1', () => console.log(server.address().port));
let ticking = false;
const timer = setInterval(async () => { if (ticking) return; ticking = true; try { await f.tick(); } finally { ticking = false; } }, 5);
process.on('SIGTERM', () => { clearInterval(timer); for (const cleanup of callbacks) cleanup(); server.close(); });
