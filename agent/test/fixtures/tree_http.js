// Python Skill→真实HTTP/Node工具/物理模拟；dig与拾取回执受控，不连接Minecraft。
const { Vec3 } = require('vec3');
const { fixture } = require('./test-support/physics');
const { createPerception } = require('./src/tools/perception');
const { createApiServer } = require('./src/httpServer');
const cleanups = [];
const context = {
  mock: { method(object, name, value) { Object.defineProperty(object, name, { value, configurable: true }); } },
  after(fn) { cleanups.push(fn); },
};
const logger = { log() {}, error() {}, warn() {} };
const trench = process.argv.includes('--trench');
const f = fixture(context, { ...(trench ? { origin: new Vec3(-2.4996561365123293, -60, 87.58289130579666) } : {}),
  perceptionFactory: (bot, movement) => createPerception(bot, { movement, logger }) });
const { bot, movement, perception, tools, set, inventory } = f;
bot.tools = tools;
bot.username = 'MineMate'; bot.health = 20;
inventory.splice(0); // 从空背包开始，不能凭空获得搭块。
bot.inventory.slots = inventory;
const root = trench ? new Vec3(-3, -60, 89) : new Vec3(3, 64, 0);
const logName = trench ? 'birch_log' : 'oak_log', leavesName = trench ? 'birch_leaves' : 'oak_leaves';
const height = trench ? 6 : 10;
set('dirt', root.x, root.y - 1, root.z);
for (let y = root.y; y < root.y + height; y++) set(logName, root.x, y, root.z);
set(leavesName, root.x, root.y + height, root.z);
set(leavesName, root.x - 1, root.y + height - 4, root.z); set(leavesName, root.x + 1, root.y + height - 4, root.z);
if (trench) for (let x = -4; x <= -2; x++) set('air', x, -61, 88);
bot.findBlocks = args => {
  const out = [];
  for (let y = root.y; y <= root.y + height; y++) {
    const p = new Vec3(root.x, y, root.z), block = bot.blockAt(p);
    const match = Array.isArray(args.matching) ? args.matching.includes(block.type)
      : typeof args.matching === 'function' ? args.matching(block) : block.type === args.matching;
    if (match && p.distanceTo(bot.entity.position) <= args.maxDistance) out.push(p);
  }
  return out.sort((a, b) => a.distanceTo(bot.entity.position) - b.distanceTo(bot.entity.position)).slice(0, args.count);
};
const dig = bot.dig;
bot.dig = async block => {
  const name = block.name;
  await dig(block);
  if (name === logName) {
    let stack = inventory.find(i => i.name === name);
    if (!stack) { stack = { name, type: bot.registry.itemsByName[name].id, count: 0, stackSize: 64 }; inventory.push(stack); }
    // 服务端自动拾取以受控背包更新代替；最终仍通过实际API读回此背包。
    stack.count++;
  }
};
bot.mineMateStatus = () => ({ connected: true, spawned: true });
const server = createApiServer({ bot, movement, perception, logger });
server.listen(0, '127.0.0.1', () => console.log(server.address().port));
let ticking = false;
const timer = setInterval(async () => {
  if (ticking) return;
  ticking = true;
  try { await f.tick(); } finally { ticking = false; }
}, 5);
// 所有world更新来自原工具/受控服务器回执，禁止直接修改实体位置或速度。
process.on('SIGTERM', () => {
  clearInterval(timer);
  for (const cleanup of cleanups) cleanup();
  server.close();
});
