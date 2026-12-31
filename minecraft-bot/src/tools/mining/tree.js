// 树干只读识别；所有挖掘/移动仍由现有工具执行，不复制物理控制逻辑。
const { object, text, number, position, describe } = require('../schema');
const { ensure, vector, plainPosition, distance, state, ToolError } = require('../common');
const { reachable, dryStand, soft } = require('../movement/routes');
const LOG = /^(?!stripped_).+_log$/;
const ANY_LOG = /_log$/;
const SOIL = /^(?:dirt|grass_block|coarse_dirt|rooted_dirt|podzol|mycelium|mud|moss_block|dirt_path)$/;
const AIR = new Set(['air', 'cave_air', 'void_air']);
const key = p => `${p.x},${p.y},${p.z}`;

function isTrunkBase(bot, p) {
  const log = bot.blockAt(p)?.name;
  return LOG.test(log) && SOIL.test(bot.blockAt(p.offset(0, -1, 0))?.name) &&
    bot.blockAt(p.offset(0, 1, 0))?.name === log;
}

// 低枝常遮住整棵云杉。先走到一条仅有树叶的短直通道口，最后几步由原区域工具推进。
function approachTree(bot, trees) {
  if (!bot.pathfinder?.getPathFromTo) return null;
  const options = [];
  for (const tree of trees) {
    const root = vector(tree.root);
    for (const [x, z] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
      for (let i = 1; i <= 4; i++) {
        const p = root.offset(x * i, 0, z * i);
        if (dryStand(bot, p)) {
          options.push({ tree, stand: p });
          break;
        }
        const ground = bot.blockAt(p.offset(0, -1, 0));
        if (!ground || !SOIL.test(ground.name) || ![p, p.offset(0, 1, 0)].every(q => {
          const n = bot.blockAt(q)?.name;
          return soft.test(n) || /_leaves$/.test(n);
        })) break;
      }
    }
  }
  return reachable(bot, options, true);
}

// 沼泽的整片高树冠有时没有安全下坡。只允许从自己所在的树冠走到
// 已确认直干的正上方，脚下连续的树叶、原木和原土壤之间不能有空洞。
function approachCrown(bot, trees) {
  const pos = bot.entity?.position?.floored();
  if (!pos || !/_(leaves|log)$/.test(bot.blockAt(pos.offset(0, -1, 0))?.name)) return null;
  const options = [];
  for (const tree of trees) {
    const root = vector(tree.root);
    if (!tree.hasLeaves || pos.y < root.y + 2) continue;
    let stand = root.offset(0, tree.height, 0);
    const leaves = [];
    for (let n = 0; n < 4; n++) {
      const block = bot.blockAt(stand);
      if (!block?.name.endsWith('_leaves') || block.getProperties?.().waterlogged) break;
      leaves.unshift({ name: block.name, position: plainPosition(stand) });
      stand = stand.offset(0, 1, 0);
    }
    if (stand.y - root.y > 15 || !dryStand(bot, stand)) continue;
    options.push({ tree, stand, crown: { leaves } });
  }
  return reachable(bot, options, true);
}

function inspectTree(ctx, a) {
  const { bot } = ctx, radius = a.radius ?? 16, maximum = a.max_height ?? 32;
  const cache = new Map();
  function read(p) {
    ctx.check();
    ensure(p.y >= bot.game.minY && p.y < bot.game.minY + bot.game.height, 'OUT_OF_RANGE', '树干检查超出维度高度。');
    if (!cache.has(key(p))) {
      ensure(cache.size < 4096, 'TREE_SCAN_LIMIT', '本次树木读取已达4096格上限。');
      const b = bot.blockAt(p);
      ensure(b, 'CHUNK_UNAVAILABLE', '树干或周围区块未加载，不能当作空气。');
      cache.set(key(p), b);
    }
    return cache.get(key(p));
  }
  if (a.block_name) ensure(LOG.test(a.block_name) && bot.registry.blocksByName[a.block_name], 'NOT_TREE_LOG', '请选择当前版本注册的未去皮原木。');
  if (a.height !== undefined) {
    ensure(a.root_position && a.block_name && a.max_height === undefined, 'INVALID_ARGUMENT', '固定树干复查需要root_position/block_name/height，不能混用max_height。');
    const root = vector(a.root_position);
    ensure(distance(bot.entity.position, root) <= 40, 'OUT_OF_RANGE', '固定树干复查超出40格范围。');
    const remaining = [];
    for (let i = 0; i < a.height; i++) {
      const p = root.offset(0, i, 0), b = read(p);
      if (!AIR.has(b.name)) remaining.push({ name: b.name, position: plainPosition(p) });
    }
    const ground = read(root.offset(0, -1, 0));
    return state('completed', { root: a.root_position, height: a.height, blockName: a.block_name,
      remaining, remainingLogs: remaining.filter(b => b.name === a.block_name).length,
      ground: { name: ground.name, position: plainPosition(ground.position) }, complete: true, scanned: cache.size });
  }
  const types = Object.values(bot.registry.blocksByName).filter(b => LOG.test(b.name) && (!a.block_name || b.name === a.block_name));
  ensure(types.length, 'NOT_TREE_LOG', '当前版本没有匹配的树干方块。');
  const candidates = a.root_position ? [vector(a.root_position)] : bot.findBlocks({
    matching: types.map(b => b.id), maxDistance: radius, count: 32 });
  const seen = new Set(), trees = [], rejected = [];
  for (const candidate of candidates) {
    if (seen.size >= 8) break;
    let root = candidate.floored();
    try {
      const name = read(root).name;
      ensure(LOG.test(name) && (!a.block_name || a.block_name === name), 'NOT_TREE_LOG', '指定树根不是目标原木。');
      if (!a.root_position) {
        let down = 0;
        while (read(root.offset(0, -1, 0)).name === name && down < maximum) { root = root.offset(0, -1, 0); down++; }
        ensure(down < maximum, 'TREE_HEIGHT_LIMIT', '未在高度限制内找到树根。');
      }
      if (seen.has(key(root))) continue;
      seen.add(key(root));
      ensure(distance(bot.entity.position, root.offset(0.5, 0, 0.5)) <= radius, 'OUT_OF_RANGE', '树根超出本次搜索范围。');
      const ground = read(root.offset(0, -1, 0));
      ensure(SOIL.test(ground.name), 'TREE_ROOT_NOT_ON_SOIL', '树根下方须为泥土、草方块等土壤；不自动追砍悬空原木。');
      const trunk = [];
      let hasLeaves = false;
      for (let i = 0; i <= maximum; i++) {
        const p = root.offset(0, i, 0), b = read(p);
        if (b.name !== name) {
          ensure(!ANY_LOG.test(b.name), 'UNSUPPORTED_TREE_SHAPE', '树干混有其它种类或去皮原木，本版不将其当作树干终点。');
          break;
        }
        ensure(i < maximum, 'TREE_HEIGHT_LIMIT', '树干超过本次高度上限。');
        trunk.push({ name, position: plainPosition(p) });
        for (let dx = -1; dx <= 1; dx++) for (let dz = -1; dz <= 1; dz++) {
          if (dx === 0 && dz === 0) continue;
          const neighbor = read(p.offset(dx, 0, dz));
          ensure(!ANY_LOG.test(neighbor.name), 'UNSUPPORTED_TREE_SHAPE', '本版只处理单列直树干，不处理分叉、相连树干或2×2树干。');
          hasLeaves ||= /_leaves$/.test(neighbor.name);
        }
      }
      // 顶部树叶也作为自动选择的自然树候选证据；显式根坐标可测试无叶直原木柱。
      hasLeaves ||= /_leaves$/.test(read(root.offset(0, trunk.length, 0)).name);
      ensure(a.root_position || trunk.length >= 2 && hasLeaves, 'TREE_NOT_CONFIRMED', '自动选择需要至少两格直树干及附近树叶；也可明确指定树根。');
      trees.push({ root: plainPosition(root), blockName: name, itemName: name, height: trunk.length, trunk,
        bounds: { min: plainPosition(root), max: plainPosition(root.offset(0, trunk.length - 1, 0)) },
        ground: { name: ground.name, position: plainPosition(ground.position) }, hasLeaves,
        shape: 'single_column', complete: true, distance: distance(bot.entity.position, root) });
      if (a.root_position) break;
    } catch (error) {
      if (!(error instanceof ToolError) || a.root_position || ['CHUNK_UNAVAILABLE', 'TREE_SCAN_LIMIT'].includes(error.code)) throw error;
      rejected.push({ position: plainPosition(root), reason: error.code });
    }
  }
  trees.sort((a, b) => a.distance - b.distance);
  ensure(trees.length, 'TREE_NOT_FOUND', '本次已加载范围未找到符合单列直树干条件的树；可明确指定树根。');
  const approach = approachTree(bot, trees) ?? approachCrown(bot, trees);
  return state('completed', { ...(approach?.tree ?? trees[0]), ...(approach && { approach: plainPosition(approach.stand) }),
    ...(approach?.crown && { crown: approach.crown }),
    scanned: cache.size, candidatesTruncated: candidates.length >= 32,
    rejected: rejected.slice(0, 8), source: 'runtime_registry_loaded_column' });
}

module.exports = function registerTree(registry) {
  registry.register({ name: 'inspect_tree', mutates: false,
    description: '只读寻找并检查一棵单列直树干，返回真实树根、原木名、树干坐标、高度和土壤；自动选择要求附近树叶，显式root_position可检查无叶原木柱。分叉/2×2拒绝。height模式独立复查已砍树干，不要求树根仍存在。',
    parameters: object({ root_position: describe(position, '可选的明确树根整数坐标；不是玩家坐标。'),
      block_name: describe(text, '可选的当前版本未去皮原木名，例如oak_log；不提供时从运行时registry选择。'),
      radius: describe(number(1, 16, true), '初始树根搜索半径，默认16格。'),
      max_height: describe(number(1, 32, true), '初始树干最大高度，默认32格；截断不能当作整棵树。'),
      height: describe(number(1, 32, true), '固定树干复查模式：配合root_position及block_name重新读取该列，不能与max_height混用。') }, []),
    execute: inspectTree });
};
module.exports.isTrunkBase = isTrunkBase;
