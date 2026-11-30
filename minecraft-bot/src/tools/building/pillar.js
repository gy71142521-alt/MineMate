const { object, text, number, describe } = require('../schema');
const { ensure, vector, plainPosition, itemByName, count, state } = require('../common');

const AIR = new Set(['air', 'cave_air', 'void_air']);
function full(block) {
  return block?.boundingBox === 'block' && block.shapes?.some(s => s.length === 6 && s.every((n, i) => n === (i < 3 ? 0 : 1)));
}

async function jumpPlace(ctx, a) {
  const { bot, movement, username } = ctx;
  ctx.check();
  ensure(typeof movement?.jumpPlace === 'function' && typeof movement?.terrainMove === 'function', 'NOT_READY', '逐格移动控制器尚未就绪。');
  ensure(bot.entity.onGround === true && !bot.entity.isInWater && !bot.entity.isInLava, 'NOT_GROUNDED', '跳搭需要站稳且不在液体中。');
  const start = bot.entity.position.floored(), target = start.offset(0, 1, 0);
  const definition = bot.registry.blocksByName[a.block_name];
  ensure(definition, 'UNKNOWN_BLOCK', '垫块不是当前版本注册的方块。');
  const Block = require('prismarine-block')(bot.registry);
  ensure(full(Block.fromStateId(definition.minStateId, 0)), 'INVALID_SCAFFOLD', '垫块必须是一格高的完整实体方块。');
  // 不用沙砾等坠落物或半砖来假定一格高的可靠支撑。
  ensure(!/sand$|gravel|concrete_powder|anvil|door|chest|furnace|table|slab|stairs|fence|wall|leaves|ice|slime|honey/.test(a.block_name), 'INVALID_SCAFFOLD', '请选择普通完整实体垫块，例如泥土或圆石。');
  for (const p of [start, target, start.offset(0, 2, 0), start.offset(0, 3, 0)]) {
    const b = bot.blockAt(p);
    ensure(b, 'CHUNK_UNAVAILABLE', '跳搭空间尚未加载。');
    ensure(AIR.has(b.name), 'HEADROOM_BLOCKED', '跳搭需要脚部起连续四格空气，避免碰头后提前下落，请先清障。');
  }
  const referencePosition = start.offset(0, -1, 0);
  ensure(full(bot.blockAt(referencePosition)), 'NO_SUPPORT', '脚下没有完整实体支撑。');
  itemByName(bot, a.block_name);
  const centered = await ctx.step(() => movement.terrainMove(username, start.offset(0.5, 0, 0.5), { signal: ctx.signal }));
  ensure(centered.ok, 'CENTERING_FAILED', centered.message ?? '未能站到方块中心。');
  await ctx.step(() => bot.equip(itemByName(bot, a.block_name), 'hand'));
  await ctx.step(() => bot.lookAt(start.offset(0.5, -0.01, 0.5), true));
  const before = count(bot, a.block_name);
  const delay = a.place_delay_ms ?? 300;
  ctx.logger?.log(`[Movement] 跳搭 block=${a.block_name} delay=${delay}ms target=${start.x},${start.y},${start.z}`);
  let attempted = false;
  const result = await ctx.step(() => movement.jumpPlace(username, target.offset(0.5, 0, 0.5), {
    signal: ctx.signal, delayMs: delay,
    async place() {
      ctx.check();
      ensure(bot.entity.position.floored().equals(target), 'JUMP_WINDOW_MISSED', '尚未升到放置位置之上，或已开始落回原方块。');
      ensure(AIR.has(bot.blockAt(start)?.name), 'BLOCK_CHANGED', '垫块位置已经改变。');
      ensure(bot.heldItem?.name === a.block_name, 'ITEM_CHANGED', '手持垫块已改变。');
      const reference = bot.blockAt(referencePosition);
      ensure(full(reference), 'NO_SUPPORT', '起跳后参照支撑已改变。');
      attempted = true;
      await ctx.step(() => bot.placeBlock(reference, vector({ x: 0, y: 1, z: 0 })));
    },
  }));
  const actual = bot.blockAt(start);
  const placed = actual?.name === a.block_name && full(actual);
  const landed = result.ok && bot.entity.onGround === true && Math.abs(bot.entity.position.y - target.y) < 0.15;
  if (!placed || !landed) {
    if (!attempted) ensure(false, result.status === 'jump_window_missed' ? 'JUMP_WINDOW_MISSED' : 'JUMP_FAILED', result.message ?? '跳搭未完成。');
    return state('uncertain', { attempted, blockPlaced: placed, landed: false, position: plainPosition(bot.entity.position),
      placedBlocks: placed ? [{ name: a.block_name, position: plainPosition(start) }] : [], note: '放置或落地未完整确认，不得盲目重试。' });
  }
  return state('completed', { blockPlaced: true, landed: true, position: plainPosition(bot.entity.position),
    placedBlocks: [{ name: a.block_name, position: plainPosition(start) }], inventoryDelta: count(bot, a.block_name) - before, placeDelayMs: delay });
}

function registerPillar(registry) {
  registry.register({ name: 'jump_place', description: '独立跳搭一格：居中、装备完整实体垫块、低头、起跳，默认300ms后只放置一次，确认方块与升高落地。place_delay_ms可选300～500；错过窗口返回失败，不自动重试。返回placedBlocks供后续回收。',
    parameters: object({ block_name: describe(text, '背包中用于垫脚的完整实体方块，例如 dirt、cobblestone。'),
      place_delay_ms: describe(number(300, 500, true), '从发出起跳控制开始的放置延迟，300～500毫秒，默认300。') }, ['block_name']),
    timeoutMs: 12000, execute: jumpPlace });
}

module.exports = { registerPillar, jumpPlace, full, AIR };
