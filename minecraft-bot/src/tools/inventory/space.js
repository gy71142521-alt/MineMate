// 拾取与条件丢弃共用同一容量判断，避免模型思考期间已腾空间却仍继续丢物品。
function hasInventorySpace(bot, itemName) {
  return bot.inventory.emptySlotCount() > 0 ||
    bot.inventory.items().some((item) => item.name === itemName && item.count < item.stackSize);
}

module.exports = { hasInventorySpace };
