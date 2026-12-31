// 仅为按量采矿寻找短阶梯。读取已加载区块（含被挡方块），不修改世界或活动导航。
const { describe, object, number, text, position } = require('../schema');
const { ensure, state, plainPosition, items, vector } = require('../common');
const { dryStand, soft, reachable, thinSnow } = require('../movement/routes');
const { full } = require('../building/pillar');

const natural = /^(stone|andesite|diorite|granite|deepslate|tuff|calcite|dirt|coarse_dirt|grass_block|rooted_dirt)$/;
const desert = /^(red_)?sand(stone)?$/;
const loose = /^(red_)?sand$/;
const MAX_DEPTH = 12;
const mineral = /^(?:stone|(?:\w+_)?ore)$/;
const unsafe = /water|lava|fire|portal|magma|powder_snow|cactus|berry_bush/;
const directions = { north: [0, -1], south: [0, 1], west: [-1, 0], east: [1, 0] };

function naturalLeaf(b) {
  const props = b?.name.endsWith('_leaves') && b.getProperties?.();
  return props?.persistent === false && props.waterlogged === false;
}

function safeCell(bot, p, name, clearedAbove, head) {
  const b = bot.blockAt(p);
  // 林下有时只有一片低垂的树叶挡住了下行入口，脚部必须已有净空。
  const leaf = head && naturalLeaf(b) && soft.test(bot.blockAt(p.offset(0, -1, 0))?.name);
  if (!b || (!soft.test(b.name) && b.name !== name && !natural.test(b.name) && !desert.test(b.name) && !leaf)) return false;
  if (soft.test(b.name)) return true;
  const above = bot.blockAt(p.offset(0, 1, 0));
  // 不从下方掏空液体、落沙、树根、花丛或功能方块的支撑。
  if (!above || above.getProperties?.().waterlogged || !((clearedAbove && thinSnow(above)) ||
    soft.test(above.name) || natural.test(above.name) ||
    mineral.test(above.name) || above.name.endsWith('_leaves') ||
    (desert.test(above.name) && (!loose.test(above.name) || clearedAbove)))) return false;
  for (const [x, z] of Object.values(directions)) {
    const side = bot.blockAt(p.offset(x, 0, z));
    if (!side || unsafe.test(side.name) || side.getProperties?.().waterlogged ||
        /wall_torch|button|lever|ladder|wall_sign|tripwire_hook/.test(side.name)) return false;
  }
  return true;
}

// 同一检查也在 terrain_step 内修改前执行。只从地面向前或斜下一格，保留整条退路。
function checkStep(bot, base, mode, name) {
  const floor = bot.blockAt(base.offset(0, -1, 0));
  if (!full(floor) || unsafe.test(floor.name) || !mineral.test(name)) return null;
  if (loose.test(floor.name) && !full(bot.blockAt(base.offset(0, -2, 0)))) return null;
  const blocks = [];
  const top = mode === 'flat' ? 1 : 2;
  for (let y = top; y >= 0; y--) {
    const p = base.offset(0, y, 0);
    const b = bot.blockAt(p);
    if (thinSnow(b)) {
      // 脚部积雪留在原地。仅清理本步将明确挖掉的岩土上覆盖的一层雪。
      if (y > 0) {
        const below = bot.blockAt(p.offset(0, -1, 0));
        if (!full(below) || !(natural.test(below.name) || desert.test(below.name) || below.name === name)) return null;
        blocks.push({ name: b.name, position: plainPosition(p) });
      }
      continue;
    }
    // 只接受本步明确自上而下挖掉的沙层。三格窗口上方仍有沙子则整步拒绝。
    if (!safeCell(bot, p, name, y < top, y === 2)) return null;
    if (!soft.test(b.name)) blocks.push({ name: b.name, position: plainPosition(p) });
  }
  return blocks;
}

// 被低树冠困住时只建议直线出口，末端可下落一格。复查时允许已清掉靠近身体的叶子。
function canopyExit(bot, budget, destination) {
  const here = bot.entity.position.floored();
  if (!budget || !dryStand(bot, here)) return null;
  const paths = [];
  for (const [x, z] of Object.values(directions)) {
    const blocks = [];
    for (let i = 1; i <= 4; i++) {
      const p = here.offset(x * i, 0, z * i);
      const head = p.offset(0, 1, 0), b = bot.blockAt(head);
      const level = dryStand(bot, p, { checkHead: false });
      const foot = level ? p : p.offset(0, -1, 0);
      if (!level && !dryStand(bot, foot)) break;
      if (soft.test(b?.name)) {
        if (!destination && i === 1) return null;
        if (blocks.length && (!destination || foot.equals(vector(destination)))) {
          paths.push({ position: plainPosition(foot), blocks });
          break;
        }
        if (!destination || !level) break;
        continue;
      }
      if (!level || !naturalLeaf(b) || blocks.length >= budget || !safeCell(bot, head, '', false, true)) break;
      blocks.push({ name: b.name, position: plainPosition(head) });
    }
  }
  return paths.sort((a, b) => a.blocks.length - b.blocks.length)[0] ?? null;
}

function openEntrance(bot, stand) {
  if (!dryStand(bot, stand)) return false;
  // 不把刚开的阶梯或洞内平台选成下一次「地面」入口。树冠下保留起跳空间。
  for (let i = 2; i <= 8; i++) {
    const top = bot.blockAt(stand.offset(0, i, 0));
    if (!top || (!soft.test(top.name) && !(i > 2 && /_(leaves|log)$/.test(top.name)))) return false;
  }
  return true;
}

// 停止后可能留在旧阶梯中。只识别可连续走出的干燥直梯，不在洞里猜路或凿墙。
function wayOut(bot) {
  const here = bot.entity.position.floored();
  if (openEntrance(bot, here) || !dryStand(bot, here)) return null;
  for (const [direction, [x, z]] of Object.entries(directions)) {
    const steps = [];
    let p = here;
    for (let i = 0; i < MAX_DEPTH; i++) {
      if (!soft.test(bot.blockAt(p.offset(0, 2, 0))?.name)) break;
      p = p.offset(x, 1, z);
      if (!dryStand(bot, p)) break;
      steps.push({ direction, mode: 'ascend', position: plainPosition(p) });
      if (openEntrance(bot, p)) return steps;
    }
  }
  return null;
}

function inspectSlope(bot, target, name, direction, depth, offset, a) {
  const [x, z] = directions[direction];
  const n = Math.max(1, depth), mode = depth ? 'descend' : 'flat';
  const stand = target.offset(-n * x, depth - offset, -n * z);
  if (!openEntrance(bot, stand)) return;
  const steps = [];
  let hits = 0, clear = 0;
  for (let i = 1; i <= n; i++) {
    const p = stand.offset(x * i, depth ? -i : 0, z * i);
    const blocks = checkStep(bot, p, mode, name);
    if (!blocks) return;
    for (const b of blocks) {
      if (b.name === name) hits++;
      else clear++;
    }
    if (hits > a.remaining || clear > a.clear_budget) return;
    steps.push({ direction, mode, position: plainPosition(p), blocks });
    if (hits) break;
  }
  if (!hits) return;
  // 采石时沿同一岩层平挖，够数即停，避免每两块石头重开一道楼梯。
  const end = stand.offset(x * steps.length, depth ? -steps.length : 0, z * steps.length);
  for (let i = 1; name === 'stone' && i <= 4 && steps.length < 8 && hits < a.remaining; i++) {
    const p = end.offset(i * x, 0, i * z);
    const blocks = checkStep(bot, p, 'flat', name);
    if (!blocks?.length || hits + blocks.length > a.remaining || blocks.some(b => b.name !== name)) break;
    steps.push({ direction, mode: 'flat', position: plainPosition(p), blocks });
    hits += blocks.length;
  }
  return finishPlan(bot, stand, steps, hits, clear, name, a);
}

function finishPlan(bot, stand, steps, hits, clear, name, a) {
  // 先采脚边同层相连的矿，再考虑另开阶梯。绝不回挖原来的楼梯。
  if (hits < a.remaining) {
    const visited = new Set([stand, ...steps.map(s => s.position)].map(p => [p.x, p.z].join()));
    let last = vector(steps.at(-1).position);
    for (let i = 0; i < 2 && hits < a.remaining; i++) {
      const next = [];
      for (const [turn, [dx, dz]] of Object.entries(directions)) {
        const p = last.offset(dx, 0, dz);
        if (visited.has([p.x, p.z].join())) continue;
        const blocks = checkStep(bot, p, 'flat', name);
        const ores = blocks?.filter(b => b.name === name).length ?? 0;
        if (!ores || hits + ores > a.remaining || clear + blocks.length - ores > a.clear_budget) continue;
        if (name === 'stone' && blocks.length !== ores) continue;
        next.push({ p, turn, blocks, ores, rock: blocks.length - ores });
      }
      if (!next.length) break;
      const c = next.sort((a, b) => a.rock - b.rock || b.ores - a.ores)[0];
      last = c.p;
      visited.add([last.x, last.z].join());
      steps.push({ direction: c.turn, mode: 'flat', position: plainPosition(last), blocks: c.blocks });
      hits += c.ores;
      clear += c.rock;
    }
  }
  return { stand, steps, hits, clear, score: (clear * 3 + steps.length + stand.distanceTo(bot.entity.position) * 0.32) / hits };
}

// 刚从矿道回来时，先复查脚边现存的干燥直梯。只为已定位的矿脉开短支路，
// 不在地下盲挖，不从侧面切穿上行台阶。矿脉与楼梯均从当前方块重新读取。
function fromStairs(bot, seeds, a) {
  const stand = bot.entity.position.floored();
  if (!seeds.length || a.block_name === 'stone' || !openEntrance(bot, stand) ||
      (a.avoid && stand.distanceTo(vector(a.avoid)) <= 2)) return [];
  const options = [];
  for (const [direction, [x, z]] of Object.entries(directions)) {
    const stairs = [];
    let here = stand;
    for (let i = 0; i < MAX_DEPTH; i++) {
      here = here.offset(x, -1, z);
      if (checkStep(bot, here, 'descend', a.block_name)?.length !== 0) break;
      stairs.push({ position: plainPosition(here), mode: 'descend', direction, blocks: [] });
      for (const seed of seeds) {
        const dx = seed.x - here.x, dz = seed.z - here.z;
        if (seed.y < here.y || seed.y > here.y + 1 || Math.abs(dx) + Math.abs(dz) > 5) continue;
        const alongX = Array(Math.abs(dx)).fill(dx < 0 ? 'west' : 'east');
        const alongZ = Array(Math.abs(dz)).fill(dz < 0 ? 'north' : 'south');
        const paths = [alongX.concat(alongZ)];
        if (dx && dz) paths.push(alongZ.concat(alongX));
        for (const path of paths) {
          const steps = stairs.slice();
          let p = here, clear = 0;
          for (const turn of path) {
            const [tx, tz] = directions[turn];
            p = p.offset(tx, 0, tz);
            if ((p.x - here.x) * x + (p.z - here.z) * z < 0) break;
            const blocks = checkStep(bot, p, 'flat', a.block_name);
            if (!blocks) break;
            const hits = blocks.filter(b => b.name === a.block_name).length;
            clear += blocks.length - hits;
            if (hits > a.remaining || clear > a.clear_budget) break;
            steps.push({ position: plainPosition(p), mode: 'flat', direction: turn, blocks });
            if (hits) {
              options.push(finishPlan(bot, stand, steps, hits, clear, a.block_name, a));
              break;
            }
          }
        }
        if (options.length >= 16) return options;
      }
    }
  }
  return options;
}

function inspect(ctx, a) {
  const { bot } = ctx;
  const id = bot.registry.blocksByName[a.block_name]?.id;
  ensure(Number.isInteger(id), 'UNKNOWN_BLOCK', '探采来源未注册。');
  if (!mineral.test(a.block_name)) return state('completed', { supported: false, route: null });
  const exit = wayOut(bot);
  if (exit) return state('completed', { supported: true, exit, route: null });
  const seeds = bot.findBlocks({ matching: id, maxDistance: a.radius ?? (a.block_name === 'stone' ? 16 : 40), count: 192 });
  const sample = seeds.map(p => bot.blockAt(p)).find(b => b?.name === a.block_name);
  if (sample) ensure(items(bot).some(t => (!a.tool_name || t.name === a.tool_name) && sample.canHarvest(t.type) &&
    (!t.maxDurability || t.maxDurability - t.durabilityUsed > 1)), 'TOOL_MISSING', '缺少能采集该矿物的工具。');
  const candidates = [];
  let probes = 0;
  for (const seed of seeds) {
    ctx.check();
    if (probes >= 8800) break;
    const block = bot.blockAt(seed);
    if (block?.name !== a.block_name) continue;
    // 从正面或上半格接触矿体，优先露天与短路线。
    for (let depth = 0; depth <= MAX_DEPTH; depth++) for (const direction of Object.keys(directions)) {
      for (let offset = 0; offset <= 1; offset++) {
        probes++;
        const plan = inspectSlope(bot, seed, a.block_name, direction, depth, offset, a);
        if (plan && (!a.avoid || plan.stand.distanceTo(vector(a.avoid)) > 2)) candidates.push(plan);
      }
    }
    if (candidates.length >= 100) break;
  }
  if (sample) candidates.push(...fromStairs(bot, seeds, a));
  const options = a.tool_name
    ? candidates.filter(plan => !plan.steps.some(s => s.blocks.some(b => b.name === 'snow')))
    : candidates;
  options.sort((a, b) => a.score - b.score);
  // A* 优先从成本相近的站位里挑最容易走到的。不能只选欧氏距离最近的地下矿。
  // 与其差一块石头再从地面挖一条梯子，优先一次完成的短通道。
  const enough = options.filter(o => o.hits === a.remaining && o.score <= options[0].score * 1.6);
  let route = enough.length && enough.length < options.length ? reachable(bot, enough.slice(0, 25)) : null;
  for (let i = 0; !route && i < Math.min(100, options.length); i += 25) {
    route = reachable(bot, options.slice(i, i + 25));
  }
  return state('completed', { supported: true, route: route ? { stand: plainPosition(route.stand), steps: route.steps } : null,
    ...(!route && !a.tool_name && sample && { canopy: canopyExit(bot, Math.min(a.clear_budget, 3)) }),
    scanned: seeds.length, probes, source: 'loaded_blocks', block_name: a.block_name });
}

module.exports = function registerProspect(registry) {
  registry.register({ name: 'inspect_prospect', mutates: false, description: '只读查询已加载的天然石头或矿石及可走回的阶梯路线，含遮挡信息；仅供采矿技能使用。',
    parameters: object({ block_name: describe(text, '运行时真实石头或矿石来源。'),
      tool_name: describe(text, '可选的指定采集工具。'),
      radius: describe(number(1, 40, true), '每次勘察的来源搜索半径，默认石头16格、矿石40格。'),
      avoid: describe(position, '可选，上次实际导航受阻的入口，避开其两格内站位。'),
      remaining: describe(number(1, 32, true), '本轮还允许挖的目标方块数。'),
      clear_budget: describe(number(0, 64, true), '允许清理的岩土上限。') }, ['block_name', 'remaining', 'clear_budget']),
    execute: inspect });
};
module.exports.checkStep = checkStep;
module.exports.naturalLeaf = naturalLeaf;
module.exports.canopyExit = canopyExit;
module.exports.desert = desert;
