const { object, number, position, describe } = require('../schema');
const { ensure, vector, plainPosition, distance, state } = require('../common');
const { classifySlots, classifyItem } = require('./classification');

const TYPES = ['chest', 'trapped_chest', 'barrel'];
const clockwise = { north: [1, 0], east: [0, 1], south: [-1, 0], west: [0, -1] };
const key = p => `${p.x},${p.y},${p.z}`;
function containerIdentity(bot, block) {
  const p = block.position, properties = block.getProperties?.() ?? {};
  let positions = [plainPosition(p)], pairingComplete = true;
  if (block.name !== 'barrel' && properties.type && properties.type !== 'single') {
    const direction = clockwise[properties.facing], sign = properties.type === 'left' ? 1 : -1;
    if (!direction || !['left', 'right'].includes(properties.type)) pairingComplete = false;
    else {
      const neighbor = bot.blockAt(p.offset(direction[0] * sign, 0, direction[1] * sign));
      const other = neighbor?.getProperties?.();
      if (neighbor?.name === block.name && other?.facing === properties.facing && other.type === (properties.type === 'left' ? 'right' : 'left')) positions.push(plainPosition(neighbor.position));
      else pairingComplete = false;
    }
  }
  positions.sort((a, b) => a.x - b.x || a.y - b.y || a.z - b.z);
  return { containerId: `${block.name}:${positions.map(key).join('|')}`, blockName: block.name,
    position: positions[0], positions, pairingComplete, dimension: bot.game?.dimension ?? null };
}

function inspectContainerWindow(bot, block, window) {
  const identity = containerIdentity(bot, block), capacity = window.inventoryStart;
  ensure(identity.pairingComplete, 'CONTAINER_CHANGED', '双箱结构不完整，请加载相邻区块并重新检查。');
  ensure((capacity === 27 || capacity === 54) && Array.isArray(window.slots), 'WRONG_WINDOW', '未打开支持的箱子或木桶窗口。');
  ensure(capacity === identity.positions.length * 27, 'CONTAINER_CHANGED', '窗口容量与当前容器结构不一致。');
  const items = window.slots.slice(0, capacity).flatMap((item, slot) => {
    if (!item) return [];
    ensure(typeof item.name === 'string' && Number.isInteger(item.count) && item.count > 0, 'INVALID_CONTAINER', '容器物品数据无效。');
    return [{ name: item.name, count: item.count, slot }];
  });
  return { type: 'container', ...identity, ...classifySlots(bot.registry, items),
    capacity, emptySlots: capacity - items.length, observedAt: Date.now(), inventoryObserved: true };
}

function registerContainers(registry) {
  registry.register({ name: 'classify_container_item', description: '只读按当前Node registry和仓库规则返回一个物品的容器分类；不读取或修改容器。', mutates: false,
    parameters: object({ item_name: describe(require('../schema').text, '运行时registry中的真实物品名称。') }),
    execute({ bot }, args) {
      const exists = bot.registry.itemsByName?.[args.item_name] || bot.registry.blocksByName?.[args.item_name];
      ensure(exists, 'UNKNOWN_ITEM', '当前版本不存在指定物品。');
      return state('completed', { item_name: args.item_name, ...classifyItem(bot.registry, args.item_name) });
    } });
  registry.register({ name: 'inspect_containers', description: '只读发现附近已加载箱子/陷阱箱/木桶，双箱去重；不打开窗口，不知道库存。传position可复查某坐标是否仍为容器，区块未知不当作不存在。', mutates: false,
    parameters: object({ radius: describe(number(1, 16, true), '扫描半径，默认16；仅扫描已加载方块。'),
      max_results: describe(number(1, 16, true), '最多返回逻辑容器数，默认8，超过明确截断。'),
      position: describe(position, '可选：只复查该整数坐标，不做范围搜索；必须在Bot16格内。') }, []),
    execute({ bot }, a) {
      if (a.position) {
        ensure(distance(bot.entity.position, a.position) <= 16, 'OUT_OF_RANGE', '容器复查坐标超出16格范围。');
        const block = bot.blockAt(vector(a.position));
        ensure(block, 'CHUNK_UNAVAILABLE', '容器所在区块未加载，不能判断不存在。');
        return state('completed', { exists: TYPES.includes(block.name), actualName: block.name,
          containers: TYPES.includes(block.name) ? [containerIdentity(bot, block)] : [], inventoryObserved: false });
      }
      const radius = a.radius ?? 16, maximum = a.max_results ?? 8;
      const matching = TYPES.flatMap(name => Number.isInteger(bot.registry.blocksByName[name]?.id) ? [bot.registry.blocksByName[name].id] : []);
      const rawLimit = maximum * 2 + 1;
      const found = matching.length ? bot.findBlocks({ matching, maxDistance: radius, count: rawLimit }) : [];
      const seen = new Set(), containers = [];
      for (const p of found) {
        if (distance(bot.entity.position, p) > radius) continue;
        const block = bot.blockAt(p);
        if (!block || !TYPES.includes(block.name)) continue;
        const identity = containerIdentity(bot, block);
        if (seen.has(identity.containerId)) continue;
        seen.add(identity.containerId);
        containers.push({ ...identity, distance: distance(bot.entity.position, p) });
      }
      containers.sort((a, b) => a.distance - b.distance || a.containerId.localeCompare(b.containerId));
      return state('completed', { containers: containers.slice(0, maximum), truncated: containers.length > maximum || found.length >= rawLimit,
        radius, source: 'loaded_chunks', coverageComplete: false, inventoryObserved: false });
    } });
}

module.exports = { TYPES, containerIdentity, inspectContainerWindow, registerContainers };
