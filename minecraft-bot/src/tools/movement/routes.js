const { goals: { GoalBlock, GoalCompositeAny } } = require('mineflayer-pathfinder');
const { createSafeMovements } = require('./index');

// 只读预检。多个候选共用一次 A*，不会替换移动控制器正在执行的目标。
function reachable(bot, candidates, canopy = false, scouting = false, maxSteps = Infinity) {
  if (!candidates.length || !bot.pathfinder?.getPathFromTo || !bot.pathfinder.movements) return null;
  const origin = bot.entity.position;
  const movements = createSafeMovements(bot);
  const leaves = canopy && bot.blockAt(origin.floored().offset(0, -1, 0))?.name.endsWith('_leaves');
  movements.setCanopyDescent(leaves, scouting);
  const shortlist = candidates.slice(0, 64);
  const goals = shortlist.map(({ stand: p }) => new GoalBlock(p.x, p.y, p.z));
  const { result } = bot.pathfinder.getPathFromTo(movements, origin, new GoalCompositeAny(goals),
    { timeout: 40, tickTimeout: 40, searchRadius: 64, optimizePath: false }).next().value;
  if (result.status !== 'success' || result.path.length > maxSteps) return null;
  const end = result.path.at(-1) ?? origin.floored();
  return shortlist.find((_, i) => goals[i].isEnd(end)) ?? null;
}

const soft = /^(air|cave_air|short_grass|tall_grass|fern|large_fern)$/;
const thinSnow = b => b?.name === 'snow' && b.shapes?.length === 0;
function dryStand(bot, p, { checkHead = true } = {}) {
  const ground = bot.blockAt(p.offset(0, -1, 0));
  const feet = bot.blockAt(p);
  // 单层积雪没有碰撞体，实际脚部仍在下方完整方块的顶面。厚雪和细雪不适用。
  return ground && !/lava|fire|magma|cactus|powder_snow|water|campfire/.test(ground.name) &&
    ground.shapes?.some(s => s.length === 6 && s.every((n, i) => n === (i < 3 ? 0 : 1))) &&
    (thinSnow(feet) || soft.test(feet?.name)) && (!checkHead || soft.test(bot.blockAt(p.offset(0, 1, 0))?.name));
}

module.exports = { reachable, dryStand, soft, thinSnow };
