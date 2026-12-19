// minecraft-protocol 首次编译后会按版本缓存编解码器。必须在 createBot 前修正
// 767 的共享协议表，且只能匹配已知错误形状。磁盘依赖与后续协议保持不变。
function correctPotionCodec() {
  const minecraftData = require('minecraft-data');
  const data = minecraftData('1.21.1');
  if (data?.version?.version !== 767) return false;
  const component = data.protocol.types.SlotComponent;
  const fields = component?.[1]?.find?.(field => field.name === 'data')?.type?.[1]?.fields;
  const potion = fields?.potion_contents;
  if (potion?.[0] !== 'container' || !Array.isArray(potion[1]) ||
      potion[1].map(field => field.name).join(',') !== 'potionId,customColor,customEffects,customName' ||
      JSON.stringify(potion[1][3].type) !== '["option","string"]') return false;
  fields.potion_contents = ['container', potion[1].slice(0, 3)];
  return true;
}

module.exports = { correctPotionCodec };
