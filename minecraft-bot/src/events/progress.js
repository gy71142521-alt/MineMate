// 仅用于游戏聊天的显示名，不参与物品解析或配方选择。
const labels = new Map(Object.entries({
  wooden_pickaxe: '木镐', stone_pickaxe: '石镐', wooden_axe: '木斧', stone_axe: '石斧',
  crafting_table: '工作台', stick: '木棍', cobblestone: '圆石', coal: '煤炭',
  raw_iron: '粗铁', wheat_seeds: '小麦种子'
}));

function label(item) {
  if (labels.has(item)) return labels.get(item);
  if (item?.endsWith('_planks')) return '木板';
  if (item?.endsWith('_slab')) return '台阶';
  if (item?.endsWith('_log')) return '原木';
  return null;
}

// 每条游戏聊天请求独立限频。只使用固定短句和实测数字，不转发模型文本或工具错误。
function describe({ name, args, data }) {
  switch (name) {
    case 'inspect_scout_route':
      if (args.avoid && data.waypoint) return ['detour', '我换个方向，去别处看看。'];
      if (args.trees && data.observed) return ['woods', '找到原木了，我过去看看是不是能砍的树。'];
      if (args.block_name === 'short_grass' && data.observed) return ['green', '前面有片草，我过去找种子。'];
      if (data.waypoint && args.origin && Math.hypot(data.waypoint.x - args.origin.x, data.waypoint.z - args.origin.z) >= 100) {
        return ['distance', args.trees ? '这片还没找到合适的树，我再往远处看看。' : '这边还没找着，我再走远点看看。'];
      }
      if (data.waypoint) return ['scout', '我往前走一段，再看看周围。'];
      break;
    case 'terrain_step':
      if (args.direction === 'up' && data.landed && data.placedBlocks?.some(b => b.name.endsWith('_log'))) {
        return ['climb', '我用原木垫高了一点。'];
      }
      if (args.direction === 'down' && data.dugBlocks?.some(b => b.name.endsWith('_log'))) {
        return ['trunk', args.target_block?.endsWith('_log')
          ? '我正顺着树干往下砍。' : '我在往下走，顺便拆掉脚下的原木。'];
      }
      if (args.prospect_from && data.dugBlocks?.some(b => b.name.endsWith('coal_ore'))) return ['coal', '挖开煤矿了，我看看捡到了多少。'];
      if (args.prospect_from && data.dugBlocks?.some(b => b.name.endsWith('iron_ore'))) return ['iron', '挖开铁矿了，我核对一下掉落。'];
      if (args.prospect_from && args.mode === 'ascend') return ['return', '我在沿着台阶往上走。'];
      if (args.prospect_from && data.dugBlocks?.length) return ['stairs', '我在顺着岩层挖，给回程留条路。'];
      break;
    case 'inspect_prospect':
      if (data.route) return ['prospect', '这边有条路能走，我去那边找找。'];
      break;
    case 'planning':
      return ['planning', '收到，稍等我想一下。'];
    case 'inspect_tree':
      if (!args.height && data.height) return ['tree', `找到一棵 ${data.height} 格高的树了，我去砍。`];
      break;
    case 'mine_block':
      if (!data.blockRemoved) break;
      if (args.block_name === 'snow' && args.clear_snow_layer) return ['snow', '我在清理地上的积雪。'];
      if (args.canopy_exit) return ['canopy', '树叶挡住路了，我在清出一条通道。'];
      if (['short_grass', 'grass', 'tall_grass'].includes(args.block_name)) return ['grass', '这边有草，我先打掉几株。'];
      if (args.block_name.endsWith('_log')) return ['log', '我在砍树干了。'];
      return ['mine', '挖开了，我看看有没有掉东西。'];
    case 'excavate_region_batch':
      if (data.dugBlocks?.some(b => b.name.endsWith('_log'))) return ['log', '树根这边砍开了，我接着往上砍。'];
      if (data.dugBlocks?.some(b => b.name.endsWith('coal_ore'))) return ['coal', '挖到煤矿了，我把煤捡起来。'];
      if (data.dugBlocks?.some(b => b.name.endsWith('iron_ore'))) return ['iron', '铁矿已经挖开了，我核对一下掉落。'];
      break;
    case 'craft_item':
      if (data.actualIncrease > 0 && label(data.item)) {
        return [data.item, data.actualIncrease === 1 ? `${label(data.item)}做好了。` : `刚做了 ${data.actualIncrease} 个${label(data.item)}。`];
      }
      break;
    case 'collect_item':
      if (data.collected > 0 && label(data.item)) return ['collect', `刚捡到了 ${data.collected} 个${label(data.item)}。`];
      break;
    case 'build_house_batch':
      if (data.placed < data.required) {
        const roof = data.placed > (args.size === 3 ? 14 : 30);
        return [roof ? 'roof' : 'wall',
          `${roof ? '正在封屋顶' : '正在砌墙'}，已经放了 ${data.placed}/${data.required} 块。`];
      }
  }
}

function createProgress(player, send, now = Date.now) {
  const seen = new Set();
  let last = -Infinity;
  return event => {
    if (event.username !== player || seen.size >= 5 || now() - last < 6000) return;
    const update = describe(event);
    if (!update || seen.has(update[0])) return;
    seen.add(update[0]);
    last = now();
    send(update[1]);
  };
}

module.exports = { createProgress };
