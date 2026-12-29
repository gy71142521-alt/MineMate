const { object, text, number, position, describe } = require('../schema');
const { count, ensure, items, plainPosition, state, vector } = require('../common');

const floor = /^(?:grass_block|dirt|coarse_dirt|stone|andesite|granite|diorite|deepslate|sand|red_sand|gravel)$/;
const material = /^(?:[a-z_]+_planks|cobblestone|cobbled_deepslate|stone|bricks|stone_bricks|dirt)$/;

// 从门左侧绕一圈，留两格高的北门。屋顶逐圈向内收，最后放头顶那格。
function blueprint() {
  const plan = [];
  const add = (x, y, z, face = 'up', dx = 0, dy = -1, dz = 0) =>
    plan.push({ x, y, z, face, dx, dy, dz });
  for (let y = 0; y <= 2; y++) {
    for (let x = -1; x >= -2; x--) add(x, y, -2);
    for (let z = -1; z <= 2; z++) add(-2, y, z);
    for (let x = -1; x <= 2; x++) add(x, y, 2);
    for (let z = 1; z >= -2; z--) add(2, y, z);
    add(1, y, -2);
  }
  add(0, 2, -2, 'west', 1, 0, 0);
  for (const x of [1, 0, -1]) add(x, 2, -1, 'south', 0, 0, -1);
  add(-1, 2, 0, 'east', -1, 0, 0);
  for (const x of [-1, 0, 1]) add(x, 2, 1, 'north', 0, 0, 1);
  add(1, 2, 0, 'west', 1, 0, 0);
  add(0, 2, 0, 'west', 1, 0, 0);
  return plan;
}
const plan = blueprint();
const batchSize = 8;

function matches(bot, center, name, placed, grass = null) {
  const expected = new Set(plan.slice(0, placed).map(p => [p.x, p.y, p.z].join()));
  for (let x = -2; x <= 2; x++) {
    for (let z = x === 0 ? -3 : -2; z <= 2; z++) {
      const ground = bot.blockAt(center.offset(x, -1, z));
      if (!ground || ground.boundingBox !== 'block' || !floor.test(ground.name)) return false;
      for (let y = 0; y <= (z === -3 ? 1 : 2); y++) {
        const pos = center.offset(x, y, z);
        const block = bot.blockAt(pos);
        if (grass && y === 0 && block?.name === 'short_grass' && grass.length < 10) {
          grass.push(plainPosition(pos));
          continue;
        }
        if (!block || (expected.has([x, y, z].join()) ? block.name !== name : !['air', 'cave_air'].includes(block.name))) return false;
      }
    }
  }
  return true;
}

function findSite(bot) {
  const origin = bot.entity.position.floored();
  const candidates = [];
  for (let x = -8; x <= 8; x++) for (let z = -8; z <= 8; z++) {
    for (let y = -2; y <= 2; y++) {
      const center = origin.offset(x, y, z);
      if (center.distanceTo(bot.entity.position) <= 8) candidates.push(center);
    }
  }
  // 所有候选重叠的列只读一次。先找无需动草的空地，其次选需清理短草最少的区域。
  const cache = new Map();
  const view = { blockAt(p) {
    const key = p.toString();
    if (!cache.has(key)) cache.set(key, bot.blockAt(p));
    return cache.get(key);
  } };
  candidates.sort((a, b) => a.distanceTo(origin) - b.distanceTo(origin));
  let best, cost = Infinity;
  for (const p of candidates) {
    const grass = [];
    if (!matches(view, p, null, 0, grass) || grass.length >= cost) continue;
    if (Object.values(bot.entities ?? {}).some(e =>
      e !== bot.entity && e.isValid && e.position && Math.abs(e.position.x - p.x - 0.5) < 2.8 &&
      Math.abs(e.position.z - p.z - 0.5) < 2.8 && Math.abs(e.position.y - p.y) < 3)) continue;
    best = p;
    cost = grass.length;
    if (!cost) break;
  }
  return best;
}

function supported(bot, name) {
  const block = bot.registry.blocksByName[name];
  return material.test(name) && block?.boundingBox === 'block' && Boolean(bot.registry.itemsByName[name]);
}

module.exports = function registerHouse(registry, place) {
  const fields = {
    block_name: describe(text, '当前版本的普通建材名，例如 oak_planks。只读选址时省略则选择现有数量最多的材料。'),
    center: describe(position, '房间中心的脚部整数坐标，初次只读选址时省略。'),
    placed: describe(number(0, plan.length, true), '同一位置同一材质已经核验的放置数，从0开始。')
  };
  registry.register({ name: 'inspect_house_site', mutates: false,
    description: '只读检查5×5平地小屋。省略center在八格内、上下两格选址，报告需打掉的短草。指定center和placed复查建造进度、室内及北门出口。',
    parameters: object(fields, []),
    execute(ctx, a) {
      const { bot } = ctx;
      const placed = a.placed ?? 0;
      ensure(!placed || (a.center && a.block_name), 'INVALID_ARGUMENT', '检查已建部分需要位置和材料。');
      const choices = [...new Set(items(bot).map(i => i.name))].filter(n => supported(bot, n));
      choices.sort((a, b) => count(bot, b) - count(bot, a));
      const name = a.block_name ?? choices[0] ?? null;
      if (name) ensure(supported(bot, name), 'UNSUPPORTED_MATERIAL', '小屋需要普通木板、石头、圆石、泥土或砖块。');
      const center = a.center ? vector(a.center) : findSite(bot);
      ensure(center && center.distanceTo(bot.entity.position) <= 8, 'NO_HOUSE_SITE', '附近未找到带北向出口的5×5空地。');
      const grass = [];
      const valid = matches(bot, center, name, placed, placed === 0 ? grass : null);
      return state('completed', { center: plainPosition(center), block_name: name, available: name ? count(bot, name) : 0,
        required: plan.length, batchSize, valid, grass, complete: valid && placed === plan.length });
    }
  });
  registry.register({ name: 'build_house_batch', parameters: object(fields),
    description: '从小屋中心按已核验进度建造下一批墙或屋顶。不会拆除方块或覆盖非空位置。仅供建房技能使用。',
    async execute(ctx, a) {
      const { bot } = ctx;
      const center = vector(a.center);
      const name = a.block_name;
      ensure(supported(bot, name), 'UNSUPPORTED_MATERIAL', '该材料不能用于小屋。');
      ensure(count(bot, name) >= plan.length - a.placed, 'ITEMS_INSUFFICIENT', '建房余料不足。');
      let placed = a.placed;
      for (const p of plan.slice(placed, placed + batchSize)) {
        ctx.check();
        ensure(bot.entity.position.floored().equals(center) && bot.entity.onGround, 'NOT_AT_SITE', '需要站在小屋中心。');
        ensure(matches(bot, center, name, placed), 'SITE_CHANGED', '场地或已建部分有变化，已停止。');
        const target = center.offset(p.x, p.y, p.z);
        const before = count(bot, name);
        const result = await place(ctx, { block_name: name, position: plainPosition(target),
          reference_position: plainPosition(target.offset(p.dx, p.dy, p.dz)), face: p.face });
        await ctx.pause(150);
        if (result.status !== 'completed' || count(bot, name) !== before - 1) {
          return state('uncertain', { placed, target: plainPosition(target) });
        }
        placed++;
      }
      return state('completed', { placed, required: plan.length });
    }
  });
};
