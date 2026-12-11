const { object, text, number, position, describe } = require('../schema');
const { ensure, count, state, items } = require('../common');
const { interact } = require('./index');
const { isDeepStrictEqual } = require('node:util');
const { containerIdentity } = require('./containers');

// 同名不同NBT/组件不能被当作可叠加。只规划官方API下一次选中的首种变体。
const compatible = (a, b) => a.name === b.name && a.metadata === b.metadata &&
  isDeepStrictEqual(a.nbt, b.nbt) && isDeepStrictEqual(a.components, b.components);
function registerTransfer(registry) {
  registry.register({ name: 'transfer_item', description: '在指定箱子或木桶中存入/取出物品；allow_partial按实际背包/容器容量尽量转移，不按16件拆分，验证双方增减。',
    parameters: object({
      position: describe(position, '目标箱子/木桶的整数方块坐标。'),
      direction: describe({ type: 'string', enum: ['deposit', 'withdraw'] }, 'deposit=从背包存入容器，withdraw=从容器取回背包。'),
      item_name: describe(text, '要存入或取出的物品真实名称。'),
      count: describe(number(1, 4096, true), '本次授权转移数量上限（1-4096）；allow_partial=true时取实际来源与兼容容量的较小值，不多拿。'),
      allow_partial: describe({ type: 'boolean' }, '可选：true时按实际来源/目标容量转移不超过count的部分；默认false保持原整次数量合同。'),
      retain_count: describe(number(0, 4096, true), '可选：deposit时背包至少保留该名称数量，防止入库使用原有物品；withdraw不得设置。'),
      expected_container_id: describe({ type: 'string', minLength: 1, maxLength: 180 }, '可选：之前open_container的真实containerId，结构/类型变化时在转移前拒绝。'),
    }, ['position', 'direction', 'item_name', 'count']),
    execute(ctx, a) {
      ensure(a.direction === 'deposit' || a.retain_count === undefined, 'INVALID_ARGUMENT', '保留数量仅支持入库。');
      return interact(ctx, a.position, 'container', async (window, _adapter, block) => {
        const { bot } = ctx, type = bot.registry.itemsByName[a.item_name]?.id;
        ensure(Number.isInteger(type), 'UNKNOWN_ITEM', '指定物品不存在。');
        if (a.expected_container_id) {
          const actual = bot.blockAt(block.position);
          ensure(actual && containerIdentity(bot, actual).pairingComplete && containerIdentity(bot, actual).containerId === a.expected_container_id,
            'CONTAINER_CHANGED', '容器身份已变化，未转移物品。');
          ensure(bot.canSeeBlock(actual), 'NO_LINE_OF_SIGHT', '看不到容器，未转移物品。');
        }
        const containerCount = () => window.slots.slice(0, window.inventoryStart).reduce((sum, item) => sum + (item?.name === a.item_name ? item.count : 0), 0);
        const inventoryBefore = count(bot, a.item_name), containerBefore = containerCount();
        const sourceSlots = a.direction === 'deposit' ? items(bot) : window.slots.slice(0, window.inventoryStart).filter(Boolean);
        const destinationSlots = a.direction === 'deposit' ? window.slots.slice(0, window.inventoryStart) : (Number.isInteger(window.inventoryEnd) ? window.slots.slice(window.inventoryStart, window.inventoryEnd) : bot.inventory.slots);
        let amount = a.count, selected;
        if (a.allow_partial === true || a.retain_count !== undefined || a.count > 16) {
          selected = sourceSlots.find(item => item.name === a.item_name && item.count > 0);
          ensure(selected, 'INSUFFICIENT_ITEMS', '来源物品数量不足。');
          const stackSize = selected.stackSize ?? bot.registry.itemsByName[a.item_name]?.stackSize;
          ensure(Number.isInteger(stackSize) && stackSize > 0, 'NOT_READY', '物品堆叠容量未知。');
          const available = Math.min(sourceSlots.filter(item => compatible(item, selected)).reduce((n, item) => n + item.count, 0),
            a.direction === 'deposit' ? Math.max(0, inventoryBefore - (a.retain_count ?? 0)) : containerBefore);
          const capacity = destinationSlots.reduce((n, item) => n + (!item ? stackSize : compatible(item, selected) ? Math.max(0, stackSize - item.count) : 0), 0);
          ensure(available > 0, 'INSUFFICIENT_ITEMS', '来源不足或已达到保留数量。');
          ensure(a.count <= 16 || a.allow_partial === true || available >= a.count, 'INSUFFICIENT_ITEMS', '来源兼容物品数量不足，未转移物品。');
          ensure(capacity > 0, 'NO_SPACE', '目标没有兼容的接收空间。');
          amount = Math.min(a.count, available, capacity);
          ensure(a.allow_partial === true || amount === a.count, 'NO_SPACE', '本次数量无法完整放入，未转移物品。');
        } else {
          ensure((a.direction === 'deposit' ? inventoryBefore : containerBefore) >= a.count, 'INSUFFICIENT_ITEMS', '来源物品数量不足。');
          ensure(destinationSlots.some((item) => !item || (item.name === a.item_name && item.count < item.stackSize)), 'NO_SPACE', '目标没有可用槽位。');
        }
        // withdraw包装器会拒绝“无空槽但同类栈未满”；官方bot.transfer支持明确槽位范围。
        // 此分支仍先按当前窗口真实容量裁剪，不改写槽位、不自行发送背包协议包。
        if (a.direction === 'withdraw' && selected && bot.inventory.emptySlotCount() === 0) {
          ensure(typeof bot.transfer === 'function' && Number.isInteger(window.inventoryEnd), 'NOT_READY', '当前窗口无法执行容量存取。');
          await ctx.step(() => bot.transfer({ window, itemType: type, metadata: selected.metadata, nbt: selected.nbt,
            count: amount, sourceStart: 0, sourceEnd: window.inventoryStart,
            destStart: window.inventoryStart, destEnd: window.inventoryEnd }));
        } else {
          await ctx.step(() => window[a.direction](type, selected?.metadata ?? null, amount, selected?.nbt));
        }
        const inventoryDelta = count(bot, a.item_name) - inventoryBefore, containerDelta = containerCount() - containerBefore;
        const expected = a.direction === 'deposit' ? -amount : amount;
        return state(inventoryDelta === expected && containerDelta === -expected ? 'completed' : 'uncertain', {
          item: a.item_name, inventoryDelta, containerDelta, moved: amount,
          inventoryBefore, inventoryAfter: count(bot, a.item_name), containerBefore, containerAfter: containerCount(),
        });
      });
    }
  });
}
module.exports = registerTransfer;
