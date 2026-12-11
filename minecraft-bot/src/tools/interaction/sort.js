const { isDeepStrictEqual } = require('node:util');
const { object, number, position, describe } = require('../schema');
const { ensure, ToolError, blockAt, state } = require('../common');
const { withWindow } = require('./window');
const { TYPES, containerIdentity, inspectContainerWindow } = require('./containers');

// 不比较slot/count；属性不同只按name相邻，绝不把它们合并。
function variant(item) {
  return structuredClone({ name: item.name, type: item.type, metadata: item.metadata,
    nbt: item.nbt, components: item.components, removedComponents: item.removedComponents, stackSize: item.stackSize });
}
const compatible = (a, b) => Boolean(a && b && isDeepStrictEqual(a.variant, b.variant));
function copyItem(item) {
  if (!item) return null;
  ensure(typeof item.name === 'string' && Number.isInteger(item.type) && Number.isInteger(item.stackSize)
    && item.stackSize > 0 && Number.isInteger(item.count) && item.count > 0 && item.count <= item.stackSize,
  'INVALID_CONTAINER', '物品类型、数量或堆叠上限不可确认，未继续整理。');
  return { variant: variant(item), count: item.count };
}
function read(window) {
  ensure(Number.isInteger(window.inventoryEnd) && window.inventoryEnd > window.inventoryStart
    && window.slots.length >= window.inventoryEnd, 'WRONG_WINDOW', '当前窗口背包范围无效。');
  return { slots: window.slots.slice(0, window.inventoryEnd).map(copyItem), cursor: copyItem(window.selectedItem) };
}
function totals(slots) {
  const result = [];
  for (const item of slots.filter(Boolean)) {
    let group = result.find(g => compatible(g, item));
    if (!group) { group = { variant: item.variant, count: 0 }; result.push(group); }
    group.count += item.count;
  }
  return result;
}
const conserved = (before, after) => {
  const a = totals(before), b = totals(after);
  return a.length === b.length && a.every(g => b.some(h => compatible(g, h) && g.count === h.count));
};
const names = slots => slots.filter(Boolean).map(i => i.variant.name).sort();
const ordered = slots => isDeepStrictEqual(slots.map(i => i?.variant.name ?? null),
  [...names(slots), ...Array(slots.filter(i => !i).length).fill(null)]);
const consolidated = slots => !slots.some((a, i) => a && a.count < a.variant.stackSize
  && slots.slice(i + 1).some(b => compatible(a, b) && b.count < b.variant.stackSize));

function planSort(original) {
  const slots = structuredClone(original), operations = [];
  // 先填前方未满兼容栈，留下至多一栈余数；每对操作至少填满目标或清空来源。
  for (let i = 0; i < slots.length; i++) {
    for (let j = i + 1; slots[i] && slots[i].count < slots[i].variant.stackSize && j < slots.length; j++) {
      // 已满栈不拆开；每个变体只需消除多个未满栈，避免重排后重复搬动唯一余栈。
      if (!compatible(slots[i], slots[j]) || slots[j].count === slots[j].variant.stackSize) continue;
      const amount = Math.min(slots[i].variant.stackSize - slots[i].count, slots[j].count);
      operations.push({ from: j, to: i, kind: 'merge', clicks: slots[j].count > amount ? 3 : 2 });
      slots[i].count += amount; slots[j].count -= amount;
      if (!slots[j].count) slots[j] = null;
    }
  }
  const target = names(slots);
  // 已在正确名称组内的栈不再交换，避免相同物品的普通点击触发额外合并。
  for (let i = 0; i < target.length; i++) {
    if (slots[i]?.variant.name === target[i]) continue;
    const j = slots.findIndex((item, index) => index > i && item?.variant.name === target[i]);
    ensure(j >= 0, 'INVALID_SORT_PLAN', '无法生成容器排列。');
    operations.push({ from: j, to: i, kind: 'move', clicks: slots[i] ? 3 : 2 });
    [slots[i], slots[j]] = [slots[j], slots[i]];
  }
  return { slots, operations, clicks: operations.reduce((sum, op) => sum + op.clicks, 0) };
}
function applyClick(value, slot) {
  const item = value.slots[slot];
  if (compatible(item, value.cursor)) {
    const amount = Math.min(item.variant.stackSize - item.count, value.cursor.count);
    item.count += amount; value.cursor.count -= amount;
    if (!value.cursor.count) value.cursor = null;
  } else [value.slots[slot], value.cursor] = [value.cursor, item];
}
const summary = slots => slots.flatMap((item, slot) => item ? [{ slot, name: item.variant.name, count: item.count }] : []);

async function sortContainer(ctx, args) {
  const { bot } = ctx;
  ensure(!bot.inventory?.selectedItem, 'CURSOR_BUSY', '游标已有物品，请先放回再整理。');
  const block = blockAt(ctx, args.position);
  ensure(TYPES.includes(block.name), 'WRONG_BLOCK', '仅支持箱子、陷阱箱和木桶。');
  ensure(bot.canSeeBlock(block), 'NO_LINE_OF_SIGHT', '看不到容器，请先导航靠近。');
  const identity = containerIdentity(bot, block), entity = bot.entity;
  ensure(identity.pairingComplete && (!args.expected_container_id || args.expected_container_id === identity.containerId),
    'CONTAINER_CHANGED', '容器身份或双箱结构已变化。');
  let invalidLifecycle = false, touched = false, before, planned, result;
  const invalidate = () => { invalidLifecycle = true; };
  const events = ['death', 'respawn', 'kicked', 'end'];
  for (const event of events) bot.on(event, invalidate);
  const info = { containerId: identity.containerId, clicks: 0, plannedClicks: 0, merges: 0, moves: 0 };
  function sameContainer(window) {
    if (invalidLifecycle || bot.entity !== entity || bot.isAlive === false || bot.game?.dimension !== identity.dimension
      || bot.currentWindow !== window) return false;
    const current = bot.blockAt(block.position);
    if (!current || !TYPES.includes(current.name)) return false;
    const id = containerIdentity(bot, current);
    return id.pairingComplete && id.containerId === identity.containerId;
  }
  function check(window) {
    ctx.check();
    ensure(sameContainer(window), 'CONTAINER_CHANGED', '整理期间容器、窗口或维度已变化。');
    const current = blockAt(ctx, args.position);
    ensure(bot.canSeeBlock(current), 'NO_LINE_OF_SIGHT', '整理期间目标被遮挡。');
  }
  try {
    await withWindow(ctx, () => bot.openContainer(block), async window => {
      check(window); inspectContainerWindow(bot, block, window);
      before = read(window);
      ensure(!before.cursor, 'CURSOR_BUSY', '窗口游标已有物品，未执行整理。');
      const capacity = window.inventoryStart;
      planned = planSort(before.slots.slice(0, capacity));
      info.plannedClicks = planned.clicks;
      ensure(planned.clicks <= (args.max_clicks ?? 512), 'SORT_LIMIT', '所需点击超过本次上限，未执行整理。');
      let expected = structuredClone(before);
      async function click(slot) {
        check(window);
        ensure(isDeepStrictEqual(read(window), expected), 'WINDOW_CHANGED', '窗口被外部修改，停止整理。');
        const next = structuredClone(expected); applyClick(next, slot);
        touched = true; info.clicks++;
        await bot.clickWindow(slot, 0, 0);
        // 先确认真实回执，再检查取消；finally仍可收回本组尚持有的游标。
        ensure(bot.currentWindow === window && isDeepStrictEqual(read(window), next),
          'WINDOW_CHANGED', '点击结果与预期不同，未继续整理。');
        expected = next;
        check(window);
      }
      for (const operation of planned.operations) {
        const allowed = [expected.slots[operation.from], expected.slots[operation.to]].filter(Boolean);
        try {
          await click(operation.from); await click(operation.to);
          if (window.selectedItem) await click(operation.from);
          info[operation.kind === 'merge' ? 'merges' : 'moves']++;
        } finally {
          // 只允许本窗口、本容器、原来源空槽的一次归还；不整理其它槽，不借背包、不抛出。
          // 取消时等待原点击结算才执行；死亡/换维度/断线/换窗后禁止迟到操作。
          if (window.selectedItem && sameContainer(window) && !window.slots[operation.from]) {
            const held = copyItem(window.selectedItem);
            if (allowed.some(item => compatible(item, held))) {
              try { info.clicks++; await bot.clickWindow(operation.from, 0, 0); }
              catch { ctx.logger.error('[Sort] 游标归还未确认，请检查容器与背包。'); }
            }
          }
        }
      }
      check(window);
      ensure(!window.selectedItem && isDeepStrictEqual(read(window), expected), 'SORT_NOT_VERIFIED', '整理结算未确认。');
    }, { deferAbortClose: true });
    ctx.check();
    // 重新开箱读取服务器窗口，不能只相信本地点击预测。
    const current = blockAt(ctx, args.position);
    result = await withWindow(ctx, () => bot.openContainer(current), async window => {
      check(window);
      const observation = inspectContainerWindow(bot, current, window), after = read(window), capacity = window.inventoryStart;
      const slots = after.slots.slice(0, capacity);
      const verification = {
        itemsConserved: conserved(before.slots.slice(0, capacity), slots),
        inventoryUnchanged: isDeepStrictEqual(before.slots.slice(capacity), after.slots.slice(capacity)),
        cursorEmpty: !after.cursor, grouped: ordered(slots), consolidated: consolidated(slots),
        layoutConfirmed: isDeepStrictEqual(planned.slots, slots),
      };
      return { ...info, verification, verified: Object.values(verification).every(Boolean),
        freedSlots: before.slots.slice(0, capacity).filter(Boolean).length - slots.filter(Boolean).length,
        before: summary(before.slots.slice(0, capacity)), after: summary(slots), container: observation };
    });
    return state(result.verified ? 'completed' : 'uncertain', { ...result,
      containerId: identity.containerId,
      ...(result.verified ? {} : { reason: 'SORT_NOT_VERIFIED' }) });
  } catch (error) {
    if (ctx.signal.aborted || !touched) throw error;
    const reason = error instanceof ToolError ? error.code : 'SORT_CLICK_FAILED';
    ctx.logger.error(`[Sort] 整理结果未确认 code=${reason} clicks=${info.clicks}`);
    return state('uncertain', { ...info, verified: false, reason });
  } finally {
    for (const event of events) bot.removeListener(event, invalidate);
  }
}
module.exports = registry => registry.register({ name: 'sort_container',
  description: '整理指定箱子/陷阱箱/木桶：先合并同名且metadata/NBT/组件兼容的物品栈，再按name排列、空槽后置；不同附魔只相邻不合并。仅箱内点击，不借背包、不丢弃、不自动导航；重新开箱核验守恒，不确定不重试。',
  parameters: object({ position: describe(position, '当前4.5格内可交互容器的整数方块坐标。'),
    expected_container_id: describe({ type: 'string', minLength: 1, maxLength: 180 }, '可选：之前实际读取的containerId，防止箱体结构变化。'),
    max_clicks: describe(number(1, 1024, true), '本次点击计划上限，默认512；超过时在移动物品前拒绝。') }, ['position']),
  execute: sortContainer });
