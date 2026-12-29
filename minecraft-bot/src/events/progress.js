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
    case 'planning':
      return ['planning', '收到，稍等我想一下。'];
    case 'inspect_tree':
      if (!args.height && data.height) return ['tree', `找到一棵 ${data.height} 格高的树了，我去砍。`];
      break;
    case 'mine_block':
      if (!data.blockRemoved) break;
      if (['short_grass', 'grass', 'tall_grass'].includes(args.block_name)) return ['grass', '这边有草，我先打掉几株。'];
      if (args.block_name.endsWith('_log')) return ['log', '我在砍树干了。'];
      return ['mine', '已经挖开了，我顺手把掉落物捡起来。'];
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
        return [data.placed > 30 ? 'roof' : 'wall',
          `${data.placed > 30 ? '正在封屋顶' : '正在砌墙'}，已经放了 ${data.placed}/${data.required} 块。`];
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
