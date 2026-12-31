const { object, text, number, describe } = require('../schema');
const { ensure, distance, count, state, plainPosition, ToolError } = require('../common');
const { goals: { GoalNear } } = require('mineflayer-pathfinder');
const { hasInventorySpace } = require('./space');
const { dryStand, reachable } = require('../movement/routes');

// 物品能钻进玩家站不下的低枝下。原目标明确无路时，检查相邻同高且
// 足够接近掉落物的站位。不挖放，不更换实体，仍须看到实际入包。
function pickupSide(bot, position) {
  if (!bot.pathfinder?.getPathFromTo || Math.abs(position.y - Math.round(position.y)) > 0.05) return null;
  const options = [];
  for (const [x, z] of [[1, 0], [-1, 0], [0, 1], [0, -1]]) {
    const stand = position.floored().offset(x, 0, z);
    if (stand.offset(0.5, 0, 0.5).distanceTo(position) <= 1.15 && dryStand(bot, stand)) options.push({ stand });
  }
  return reachable(bot, options)?.stand;
}

module.exports = function registerCollect(registry) {
  registry.register({ name: 'collect_item', description: '在8格内拾取真实物品实体；先重新朝向当前目标，目标移动时有界更新路径。不挖掘，必须确认背包增量。',
    parameters: object({
      item_name: describe(text, '掉落物的真实物品名称，例如 cobblestone、oak_log；优先用 nearby_entities.itemName。'),
      radius: describe(number(1, 8), '拾取搜索半径（1-8 格，默认 8）。'),
      entity_id: describe(number(0, 2147483647, true), '可选：nearby_entities 返回的掉落物实体 ID；指定时必须与 item_name 匹配。'),
    }, ['item_name']),
    async execute(ctx, a) {
      const { bot } = ctx;
      const all = Object.values(bot.entities).filter((entity) => entity?.isValid && entity.position);
      if (a.entity_id !== undefined) {
        const exact = all.find((entity) => entity.id === a.entity_id);
        let actual = null;
        try { actual = exact?.getDroppedItem?.()?.name ?? null; } catch { actual = null; }
        ensure(!exact || !actual || actual === a.item_name, 'ITEM_MISMATCH',
          `指定实体实际是 ${actual ?? '未知物品'}，不是 ${a.item_name}；请按实际名称重新选择。`);
      }
      const candidates = all.filter((entity) => {
        let dropped = null;
        try { dropped = entity.getDroppedItem?.(); } catch { dropped = null; }
        return dropped?.name === a.item_name && (a.entity_id === undefined || entity.id === a.entity_id) &&
          distance(bot.entity.position, entity.position) <= (a.radius ?? 8);
      }).sort((x, y) => distance(bot.entity.position, x.position) - distance(bot.entity.position, y.position));
      const entity = candidates[0];
      ensure(entity, 'ITEM_ENTITY_MISSING', '范围内没有指定的掉落物实体；可能已被自动拾取，请查看背包确认。');
      ensure(hasInventorySpace(bot, a.item_name), 'INVENTORY_FULL', '背包没有可接收物品的空间。');
      const before = count(bot, a.item_name);
      let goal, goalPosition, pathStatus;
      let triedSide = false;
      const update = result => {
        if (goal && bot.pathfinder.goal === goal) pathStatus = result.status;
      };
      bot.on('path_update', update);
      ctx.cleanup(() => bot.removeListener('path_update', update));
      function unreachable(code) {
        const error = new ToolError(code, '当前安全路径未能拾取，掉落物仍在地面。先核对背包，换目标或结束。');
        error.details = { entityId: entity.id, item: a.item_name, position: plainPosition(entity.position),
          stillPresent: true, pathStatus: pathStatus ?? 'unknown', distance: distance(bot.entity.position, entity.position),
          inventoryDelta: count(bot, a.item_name) - before };
        throw error;
      }
      ctx.cleanup(() => { if (bot.pathfinder.goal === goal) { bot.pathfinder.setGoal(null); bot.clearControlStates(); } });
      const aimAndNavigate = async () => {
        // 每次恢复/换站位后重新读取真实坐标，不能沿用丢弃前的朝向或缓存路线。
        await ctx.step(() => bot.lookAt(entity.position.offset(0, 0.1, 0), true));
        const delta = count(bot, a.item_name) - before;
        if (delta > 0) return delta; // 转头期间可能已经自动拾取。
        if (!entity.isValid || bot.entities[entity.id] !== entity) return -1;
        ensure(distance(bot.entity.position, entity.position) <= (a.radius ?? 8), 'OUT_OF_RANGE', '掉落物离开本次拾取范围。');
        goalPosition = entity.position.clone();
        pathStatus = null;
        goal = new GoalNear(goalPosition.x, goalPosition.y, goalPosition.z, 0.5);
        bot.pathfinder.setGoal(goal);
        return 0;
      };
      const initialDelta = await aimAndNavigate();
      if (initialDelta > 0) return state('completed', { item: a.item_name, collected: initialDelta, entityId: entity.id });
      const lost = () => state('uncertain', { item: a.item_name, entityId: entity.id, collected: 0,
        stillPresent: false, reason: '实体消失但未确认背包增量。' });
      if (initialDelta < 0) return lost();
      for (let i = 0; i < 25; i++) {
        await ctx.pause(200);
        const delta = count(bot, a.item_name) - before;
        if (delta > 0) return state('completed', { item: a.item_name, collected: delta, entityId: entity.id });
        if (!entity.isValid || bot.entities[entity.id] !== entity) return lost();
        ensure(distance(bot.entity.position, entity.position) <= (a.radius ?? 8), 'OUT_OF_RANGE', '掉落物离开本次拾取范围。');
        // 落地时只漂移几厘米也可能换到相邻方块。以同一实体的两次真实
        // 坐标比较，不能拿小数坐标和 GoalNear 内部取整后的坐标比较。
        if (!goalPosition.floored().equals(entity.position.floored()) || distance(entity.position, goalPosition) > 0.75) {
          const movedDelta = await aimAndNavigate();
          if (movedDelta > 0) return state('completed', { item: a.item_name, collected: movedDelta, entityId: entity.id });
          if (movedDelta < 0) return lost();
        } else if (pathStatus === 'noPath' && distance(bot.entity.position, entity.position) > 1.5) {
          const side = !triedSide && pickupSide(bot, entity.position);
          if (!side) unreachable('ITEM_UNREACHABLE');
          triedSide = true;
          pathStatus = null;
          goal = new GoalNear(side.x, side.y, side.z, 0.5);
          bot.pathfinder.setGoal(goal);
        }
      }
      unreachable('ITEM_STILL_ON_GROUND');
    }
  });
};
