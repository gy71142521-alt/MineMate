const { describe, object, position, text } = require('../schema');
const { state, ensure, vector, plainPosition } = require('../common');
const { reachable, dryStand, thinSnow } = require('./routes');
const { isTrunkBase } = require('../mining/tree');

// 树冠允许通行。遮住头顶的岩层意味着这里可能是另一个洞室，
// 不把它当作地表探索的终点。只读有限高度，区块缺失时不猜测。
function onSurface(bot, stand) {
  if (bot.blockAt(stand)?.skyLight === 15) return true;
  for (let h = 2; h <= 17; h++) {
    const b = bot.blockAt(stand.offset(0, h, 0));
    if (!b || (b.boundingBox === 'block' && !b.name.endsWith('_leaves'))) return false;
  }
  return true;
}

// 荒地先找林木或草地的方向。只沿实际可行走的地面分段靠近，
// 不把远处的单个原木当成可砍的树，也不预设世界种子或地形。
function exploreTerrain(ctx, origin, p, hint, trees, blocked) {
  const { bot } = ctx;
  const outward = Math.hypot(p.x - origin.x, p.z - origin.z);
  const underground = !onSurface(bot, p);
  const uphill = [];
  const alongSlope = [];
  for (const radius of [32, 20, 10, 6]) {
    const options = [];
    for (let i = 0; i < 32; i++) {
      ctx.check();
      const angle = i * Math.PI / 16;
      const q = p.offset(Math.round(radius * Math.cos(angle)), 0, Math.round(radius * Math.sin(angle)));
      if (blocked(q)) continue;
      const gain = Math.hypot(q.x - origin.x, q.z - origin.z) - outward;
      const approach = hint ? hint.distanceTo(p) - hint.distanceTo(q) : 0;
      const sideways = !underground && gain < 5 && approach < 6;
      if (sideways && (hint || gain < 0)) continue;
      for (let n = 0; n <= 32; n++) {
        const stand = q.offset(0, n % 2 ? -(n + 1) / 2 : n / 2, 0);
        if (!dryStand(bot, stand)) continue;
        const floor = bot.blockAt(stand.offset(0, -1, 0)).name;
        if (/_(leaves|planks|slab)$/.test(floor)) continue;
        if (!onSurface(bot, stand)) {
          if (underground && stand.y > p.y) uphill.push({ stand });
          continue;
        }
        const green = /^(grass_block|podzol|moss_block|coarse_dirt)$/.test(floor);
        const exposed = green && !thinSnow(bot.blockAt(stand));
        const height = Math.abs(stand.y - p.y);
        const score = gain + 3 * approach + (trees && exposed ? 16 : 0) - height;
        // 没有可见资源线索时，沿山脚平移优于为了十格外的高点绕回原路。
        if (!hint && !underground && (sideways || height > radius / 2)) {
          if (height <= radius / 2) alongSlope.push({ stand, score });
        } else options.push({ stand, score, exposed });
        break;
      }
    }
    options.sort((a, b) => b.score - a.score);
    // 让寻路器在方向相近的站位间选路。走不通再考虑绕行和较短的路线。
    const meadow = trees && !hint && !underground ? options.filter(o => o.exposed) : [];
    const groups = [options.slice(0, 8), options.slice(8)];
    if (meadow.length && meadow.length < options.length) groups.unshift(meadow.slice(0, 8));
    for (const group of groups) {
      const route = reachable(bot, group, trees, true, hint || underground ? Infinity : 2 * radius + 4);
      if (route) return route;
    }
  }
  if (alongSlope.length) {
    alongSlope.sort((a, b) => b.score - a.score);
    return reachable(bot, alongSlope.slice(0, 16), trees, true, 36);
  }
  // 已在地下且找不到能直接回到地表的路时，只向高处试探，允许原路折返。
  uphill.sort((a, b) => b.stand.y - a.stand.y);
  return reachable(bot, uphill.slice(0, 16), false, true);
}

// 只选已加载的脚部格。优先走到已观察到的目标附近，否则沿远离搜索起点的方向换视野。
function inspect(ctx, a) {
  const { bot } = ctx;
  const p = bot.entity.position.floored(), origin = vector(a.origin);
  // 重选时避开上次失败的扇区，不能只改变目标高度重试同一条通道。
  const blocked = q => {
    if (!a.avoid) return false;
    const dx = a.avoid.x - p.x, dz = a.avoid.z - p.z;
    const x = q.x - p.x, z = q.z - p.z;
    return Math.hypot(x - dx, z - dz) <= 5 || x * dx + z * dz > 0.7 * Math.hypot(x, z) * Math.hypot(dx, dz);
  };
  const suggestions = [];
  let hint = null;
  const id = a.block_name ? bot.registry.blocksByName[a.block_name]?.id : null;
  ensure(!a.block_name || Number.isInteger(id), 'UNKNOWN_BLOCK', '未知的探路目标。');
  if (a.trees || a.block_name) {
    const matching = a.block_name ? id : Object.values(bot.registry.blocksByName)
      .filter(b => /^(?!stripped_).*_log$/.test(b.name)).map(b => b.id);
    const seen = new Set();
    for (const q of bot.findBlocks({ matching, maxDistance: 80, count: 192 })) {
      if (q.distanceTo(p) < 10 || blocked(q)) continue;
      if (a.trees && !isTrunkBase(bot, q)) continue;
      hint ??= q;
      if (q.distanceTo(p) > 44) continue;
      const k = [q.x >> 2, q.z >> 2].join();
      if (seen.has(k)) continue;
      seen.add(k);
      for (const [dx, dz] of [[-2, 0], [2, 0], [0, -2], [0, 2]]) {
        for (const dy of [0, -1, 1, -2, 2, -3]) {
          const stand = q.offset(dx, dy, dz);
          if (blocked(stand) || !dryStand(bot, stand) || stand.distanceTo(p) < 8 || !onSurface(bot, stand)) continue;
          suggestions.push({ stand, observed: plainPosition(q) });
          break;
        }
      }
      if (suggestions.length >= 48) break;
    }
  }
  let step = reachable(bot, suggestions, a.trees, true);
  if (!step && (a.trees || a.block_name) && !hint) {
    const grass = bot.registry.blocksByName.grass_block?.id;
    if (grass != null) {
      const green = bot.findBlocks({ matching: grass, maxDistance: 80, count: 1 })[0];
      // 沙漠河岸的窄草带可能只有几株草。它只是地形线索，不值得折返。
      if (green?.distanceTo(p) >= 12 && !blocked(green) &&
          Math.hypot(green.x - origin.x, green.z - origin.z) > Math.hypot(p.x - origin.x, p.z - origin.z)) {
        hint = green;
      }
    }
  }
  if (!step) step = exploreTerrain(ctx, origin, p, hint, a.trees, blocked);
  return state('completed', { waypoint: step ? plainPosition(step.stand) : null,
    observed: step?.observed ?? null, coverageComplete: false });
}

module.exports = function registerScout(registry) {
  registry.register({ name: 'inspect_scout_route', mutates: false, description: '只读查看已加载区域内下一处可达的探路站位。移动后必须重新搜索。不会自动移动，不能证明目的地一定有目标。',
    parameters: object({ origin: describe(position, '这次探索的原始脚部格，避免折返。'),
      avoid: describe(position, '探路时已受阻或已搜索过的站位，避开相同方向。'),
      trees: describe({ type: 'boolean' }, '为砍树搜索附近可见区块中的原木方向，默认关闭。'),
      block_name: describe(text, '可选，优先找已加载的此类方块附近的落脚点。') }, ['origin']),
    execute: inspect });
};
