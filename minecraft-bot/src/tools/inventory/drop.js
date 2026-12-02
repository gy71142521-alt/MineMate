const { ensure, count, itemByName, state, distance, vector } = require('../common');
const { validEntity } = require('../combat/helpers');
const { hasInventorySpace } = require('./space');

const finitePosition = p => [p?.x, p?.y, p?.z].every(Number.isFinite);

function recipientEntity(bot, username) {
  const entity = Object.values(bot.entities).find(e => e?.type === 'player' &&
    e.username?.toLowerCase() === username.toLowerCase());
  ensure(entity && validEntity(bot, entity, Infinity), 'PLAYER_NOT_FOUND', '未看到指定玩家，请让玩家靠近。');
  ensure(distance(bot.entity.position, entity.position) <= 4.5, 'OUT_OF_RANGE', '玩家超出本次抛出范围，请先靠近再递给玩家。');
  return entity;
}

function pickupEntity(bot, a) {
  return Object.values(bot.entities).filter(e => {
    if (!e?.isValid || !finitePosition(e.position) || (a.pickup_entity_id !== undefined && e.id !== a.pickup_entity_id)) return false;
    try { return e.getDroppedItem?.()?.name === a.if_full_for && distance(bot.entity.position, e.position) <= 8; }
    catch { return false; }
  }).sort((x, y) => distance(bot.entity.position, x.position) - distance(bot.entity.position, y.position))[0];
}

function disposalAim(bot, a) {
  const pickup = pickupEntity(bot, a), p = bot.entity.position;
  const dx = pickup ? pickup.position.x - p.x : 0, dz = pickup ? pickup.position.z - p.z : 0;
  // Mineflayer水平朝向：(-sin(yaw), -cos(yaw))，优先朝拾取目标反方向抛。
  const away = Math.hypot(dx, dz) > 0.1 ? Math.atan2(dx, dz) : bot.entity.yaw;
  const eye = p.offset(0, Number.isFinite(bot.entity.eyeHeight) ? bot.entity.eyeHeight : 1.62, 0);
  let best = null;
  for (const angle of [0, Math.PI / 4, -Math.PI / 4, Math.PI / 2, -Math.PI / 2, 3 * Math.PI / 4, -3 * Math.PI / 4, Math.PI]) {
    const yaw = away + angle;
    let clearance = 0;
    // 只读已加载的有限格子；不为了扔物品挖掘或移动。开阔程度相同时保留远离目标的方向。
    for (let d = 0.5; d <= 2.5; d += 0.5) {
      const block = bot.blockAt(eye.offset(-Math.sin(yaw) * d, 0, -Math.cos(yaw) * d));
      if (!block || block.boundingBox !== 'empty') break;
      clearance = d;
    }
    if (!best || clearance > best.clearance) best = { yaw, pitch: 0, clearance };
    if (clearance === 2.5) break;
  }
  return { ...best, pickupEntityId: pickup?.id ?? null };
}

async function dropItem(ctx, a) {
  const { bot } = ctx;
  ensure(!(a.recipient && a.if_full_for) && (a.pickup_entity_id === undefined || a.if_full_for),
    'INVALID_ARGUMENT', '递给玩家和满包丢弃不能混用；拾取目标ID仅用于满包丢弃。');
  if (a.if_full_for && hasInventorySpace(bot, a.if_full_for)) {
    return state('completed', { item: a.item_name, dropped: 0, skipped: 'space_available' });
  }
  const item = itemByName(bot, a.item_name), before = count(bot, a.item_name);
  ensure(before >= a.count, 'INSUFFICIENT_ITEMS', '物品数量不足。');
  const entity = bot.entity, saved = { yaw: entity.yaw, pitch: entity.pitch }, dimension = bot.game?.dimension;
  ensure(Number.isFinite(saved.yaw) && Number.isFinite(saved.pitch), 'NOT_READY', '当前朝向尚不可用。');
  const restore = Boolean(a.if_full_for);
  const player = a.recipient ? recipientEntity(bot, a.recipient) : null;
  const playerPosition = player ? vector(player.position) : null;
  let aim;
  if (player) {
    const delta = playerPosition.offset(0, 0.9, 0).minus(entity.position.offset(0, entity.eyeHeight ?? 1.62, 0));
    aim = { yaw: Math.atan2(-delta.x, -delta.z),
      pitch: Math.max(-Math.PI / 9, Math.min(Math.PI / 18, Math.atan2(delta.y, Math.hypot(delta.x, delta.z)))) };
  } else {
    aim = a.if_full_for ? disposalAim(bot, a) : { yaw: saved.yaw, pitch: 0 };
  }
  let result, orientationRestored = false;
  try {
    // 官方文档明确要求抛物时force=true，使服务器先收到朝向，再收到丢弃包。
    await ctx.step(() => bot.look(aim.yaw, aim.pitch, true));
    // 当前版本look(force)只更新待发送角度，下一个物理帧才发包；不能立即toss再恢复。
    await ctx.step(() => bot.waitForTicks(1));
    ensure(bot.entity === entity && bot.game?.dimension === dimension, 'BOT_NOT_READY', '世界状态变化，已停止丢弃。');
    if (player) {
      ensure(recipientEntity(bot, a.recipient) === player && distance(player.position, playerPosition) <= 0.5,
        'PLAYER_MOVED', '玩家在转向期间移动，请重新确认位置再递给玩家。');
    }
    const tossed = await ctx.step(async () => {
      if (a.if_full_for && hasInventorySpace(bot, a.if_full_for)) return false;
      await bot.toss(item.type, null, a.count);
      return true;
    });
    if (!tossed) result = state('completed', { item: a.item_name, dropped: 0, skipped: 'space_available' });
    else {
      const delta = before - count(bot, a.item_name);
      result = state(delta === a.count ? 'completed' : 'uncertain', {
        item: a.item_name, dropped: delta, recipient: a.recipient ?? null,
        // 丢出不等于玩家已收到，不声称交付成功。
        deliveryConfirmed: false, aim,
      });
    }
  } finally {
    // 同一工具持锁恢复，不在cleanup中启动脱离执行器的异步转头。
    // 取消、死亡、换维度和断线后不发送迟到朝向。
    if (restore && !ctx.signal.aborted && bot.entity === entity && bot.game?.dimension === dimension) {
      ctx.check();
      await ctx.step(() => bot.look(saved.yaw, saved.pitch, true));
      await ctx.step(() => bot.waitForTicks(1));
      orientationRestored = true;
    }
  }
  if (restore) {
    ensure(orientationRestored, 'BOT_NOT_READY', '世界状态变化，未恢复旧朝向；请重新定位当前任务。');
    result.orientationRestored = true;
  }
  return result;
}

module.exports = { dropItem };
