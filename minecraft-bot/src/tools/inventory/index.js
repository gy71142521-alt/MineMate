const { object, text, number, describe } = require('../schema');
const { ensure, count, itemByName, items, state } = require('../common');
const { validEntity } = require('../combat/helpers');
const { dropItem } = require('./drop');
// 与当前 Mineflayer consume 的原版满饥饿食用例外保持一致。
const ALWAYS_EDIBLE = new Set(['golden_apple', 'enchanted_golden_apple']);
async function consume(ctx, name) {
  const { bot } = ctx, item = itemByName(bot, name), food = bot.registry.foodsByName?.[name];
  ensure(food || name === 'milk_bucket' || name === 'honey_bottle', 'UNSUPPORTED_ITEM', '当前只支持已知食物、蜂蜜或牛奶；其他饮品效果需另行适配。');
  ensure(!food || bot.food < 20 || ALWAYS_EDIBLE.has(name) || bot.game?.gameMode === 'creative', 'CANNOT_CONSUME', '饥饿值已满，普通食物当前不能食用；金苹果和附魔金苹果不受此限制。');
  const before = { count: count(bot, name), health: bot.health, food: bot.food };
  await ctx.step(() => bot.equip(item, 'hand'));
  ctx.cleanup(() => bot.deactivateItem());
  await ctx.step(() => bot.consume());
  const after = { count: count(bot, name), health: bot.health, food: bot.food };
  return state(after.count < before.count ? 'completed' : 'uncertain', { item: name, before, after });
}
function registerInventory(registry) {
  registry.register({ name: 'announce_item_receipt', description: '入库接收开始时用口语化聊天邀请玩家丢物品，告诉玩家丢完可说“结束”；不执行拾取/丢弃或改背包，窗口由deposit_items管理。',
    parameters: object({ seconds: describe(number(1, 60, true), '当前入库接收窗口秒数（1-60）。') }),
    async execute(ctx, a) {
      await ctx.step(() => ctx.bot.chat(`好呀，丢给我吧！丢完跟我说“结束”就行，我最多等你${a.seconds}秒。`));
      return state('completed', { announced: true, seconds: a.seconds });
    } });
  registry.register({ name: 'equip_item', description: '装备指定背包物品并验证装备槽。',
    parameters: object({
      item_name: describe(text, '要装备的背包物品真实名称。'),
      destination: describe({ type: 'string', enum: ['hand', 'off-hand', 'head', 'torso', 'legs', 'feet'] }, '目标装备槽；例如手持用 hand，头盔用 head，护甲分别用 torso/legs/feet。'),
    }),
    async execute(ctx, a) {
      const item = itemByName(ctx.bot, a.item_name);
      await ctx.step(() => ctx.bot.equip(item, a.destination));
      const actual = a.destination === 'hand' ? ctx.bot.heldItem : ctx.bot.inventory.slots[ctx.bot.getEquipmentDestSlot(a.destination)];
      return state(actual?.name === a.item_name ? 'completed' : 'uncertain', { destination: a.destination, actualItem: actual?.name ?? null });
    }
  });
  registry.register({ name: 'consume_item', description: '食用指定已知食物或牛奶；金苹果/附魔金苹果允许满饥饿食用，使用后验证数量变化。', parameters: object({ item_name: describe(text, '要食用的食物/牛奶/蜂蜜真实名称；必须是当前背包中的已知可食用物品。') }), execute: (ctx, a) => consume(ctx, a.item_name) });
  registry.register({ name: 'drop_item', description: '按名称数量丢弃任意物品，不判断价值。递给玩家须填recipient，先面向附近玩家再丢；满包if_full_for时水平向外丢并恢复朝向。单次1–16个，较多数分批。丢出不代表玩家已经拾取。',
    parameters: object({
      item_name: describe(text, '要丢弃的背包物品真实名称；允许钻石、附魔装备及最后一件。'),
      count: describe(number(1, 16, true), '本次丢弃数量（1-16，必须不超过当前持有数量）。'),
      if_full_for: describe(text, '可选：满包恢复时填实际待拾取物品名；该物品已有接收空间时跳过丢弃。玩家明确要求丢弃时不传。'),
      recipient: describe({ type: 'string', minLength: 3, maxLength: 16, pattern: '^[A-Za-z0-9_]{3,16}$' }, '可选：递给玩家时填写真实玩家名；给我时用消息发送者。玩家须已加载且在4.5格内，先转向再丢。不能与if_full_for混用。'),
      pickup_entity_id: describe(number(0, 2147483647, true), '可选：满包时当前待拾取的真实实体ID，用于朝远离拾取路线的方向丢弃；仅与if_full_for一起使用。'),
    }, ['item_name', 'count']),
    execute: dropItem,
  });
  registry.register({ name: 'use_item', description: '按类型使用食物/牛奶、短暂举盾或对指定羊使用剪刀；其他道具拒绝执行。',
    parameters: object({
      item_name: describe(text, '要使用的物品真实名称；支持食物/牛奶、盾牌、剪刀等已适配类型。'),
      entity_id: describe(number(0, 2147483647, true), '可选：对指定实体使用（例如给羊剪毛）时必须提供真实实体 ID。'),
    }, ['item_name']),
    async execute(ctx, a) {
      const { bot } = ctx;
      if (bot.registry.foodsByName?.[a.item_name] || ['milk_bucket', 'honey_bottle'].includes(a.item_name)) return consume(ctx, a.item_name);
      ensure(['shield', 'shears'].includes(a.item_name), 'UNSUPPORTED_ITEM', '该道具尚无安全的使用适配器。');
      const item = itemByName(bot, a.item_name);
      await ctx.step(() => bot.equip(item, 'hand'));
      if (a.item_name === 'shield') {
        ctx.cleanup(() => bot.deactivateItem());
        bot.activateItem(); await ctx.pause(500);
        return state('uncertain', { item: a.item_name, reason: '已发送短暂举盾操作，未确认服务器防御状态。' });
      }
      const entity = bot.entities[a.entity_id];
      ensure(validEntity(bot, entity, 3) && entity.name === 'sheep', 'INVALID_TARGET', '剪刀只支持明确指定的附近有效羊实体。');
      const before = JSON.stringify(entity.metadata);
      await ctx.step(() => bot.lookAt(entity.position));
      ensure(validEntity(bot, entity, 3), 'ENTITY_MISSING', '目标已经失效。');
      bot.useOn(entity); await ctx.pause(300);
      return state('uncertain', { item: a.item_name, entityId: entity.id, metadataChanged: before !== JSON.stringify(entity.metadata) });
    }
  });
}
module.exports = registerInventory;
