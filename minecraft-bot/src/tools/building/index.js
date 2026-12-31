const { object, text, position, describe } = require('../schema');
const { ensure, blockAt, vector, itemByName, state } = require('../common');
const { dryStand } = require('../movement/routes');
const FACES = Object.freeze({ up: [0, 1, 0], down: [0, -1, 0], north: [0, 0, -1], south: [0, 0, 1], east: [1, 0, 0], west: [-1, 0, 0] });
const parameters = object({
  block_name: describe(text, '要放置的方块真实名称，必须当前背包中有对应物品。'),
  position: describe(position, '要放置到的目标整数坐标 {x,y,z}；必须是空气，不能覆盖现有方块。'),
  reference_position: describe(position, '用于定位放置面的参照方块整数坐标；必须与 position 相邻并位于 face 方向。'),
  face: describe({ type: 'string', enum: Object.keys(FACES) }, '参照方块的哪个面朝向目标：up/down/north/south/east/west。'),
  keep_exit: describe({ type: 'boolean' }, '自动放置设施时保留脚边最后一处同高干燥出口，默认关闭。'),
}, ['block_name', 'position', 'reference_position', 'face']);

function checkExit(bot, target) {
  const here = bot.entity.position.floored();
  if (here.y !== target.y || here.distanceTo(target) !== 1 || !dryStand(bot, target)) return;
  const otherExit = ['north', 'south', 'east', 'west'].some(side => {
    const p = here.offset(...FACES[side]);
    return !p.equals(target) && dryStand(bot, p);
  });
  ensure(otherExit, 'LAST_EXIT', '这里是脚边最后一处同高出口，请换个位置放置。');
}

function inspect(ctx, a) {
  ensure(ctx.bot.registry.blocksByName[a.block_name], 'UNKNOWN_BLOCK', '指定名称不是当前版本的方块。');
  const target = blockAt(ctx, a.position);
  const reference = blockAt(ctx, a.reference_position);
  const [x, y, z] = FACES[a.face];
  const direction = vector({ x, y, z });
  ensure(reference.position.plus(direction).equals(vector(a.position)), 'INVALID_FACE', '目标必须位于参照方块所选面的相邻位置。');
  ensure(['air', 'cave_air', 'void_air'].includes(target.name), 'OCCUPIED', '目标位置已被占用，不会覆盖现有方块。');
  ensure(reference.boundingBox === 'block', 'INVALID_REFERENCE', '参照方块必须提供可靠的实体支撑。');
  if (a.keep_exit) checkExit(ctx.bot, target.position);
  ensure(!/chest|barrel|furnace|crafting_table|shulker|door|button|lever|bed$/.test(reference.name), 'INTERACTIVE_REFERENCE', '参照方块会触发交互，请选择普通实体方块。');
  for (const entity of Object.values(ctx.bot.entities ?? {})) {
    // 短草掉落的种子等物品没有实体碰撞箱。仍检查玩家、生物以及载具。
    if (!entity?.isValid || !entity.position || entity.name === 'item') continue;
    const p = entity.position;
    ensure(!(Math.abs(p.x - (a.position.x + 0.5)) < 0.8 && Math.abs(p.z - (a.position.z + 0.5)) < 0.8 && p.y < a.position.y + 1 && p.y + (entity.height ?? 1.8) > a.position.y), 'ENTITY_COLLISION', '目标位置可能与实体碰撞。');
  }
  return { reference, direction };
}
async function place(ctx, a) {
  inspect(ctx, a);
  const item = itemByName(ctx.bot, a.block_name);
  if (ctx.bot.heldItem !== item) await ctx.step(() => ctx.bot.equip(item, 'hand'));
  const { reference, direction } = inspect(ctx, a);
  await ctx.step(() => ctx.bot.placeBlock(reference, direction));
  const actual = ctx.bot.blockAt(vector(a.position));
  return state(actual?.name === a.block_name ? 'completed' : 'uncertain', { position: a.position, actualBlock: actual?.name ?? null });
}
function registerBuilding(registry) {
  require('./pillar').registerPillar(registry);
  require('./house')(registry, place);
  registry.register({ name: 'inspect_placement', description: '仅用于建造/放置前检查空位置、支撑面与碰撞；不是挖掘或查询已有方块的工具，查已有方块用 inspect_block。', parameters, mutates: false,
    execute(ctx, a) { inspect(ctx, a); return state('completed', { placeable: true, position: a.position }); } });
  registry.register({ name: 'place_block', description: '在明确坐标放置单个方块，不能覆盖方块或实体。', parameters,
    execute: place
  });
}
module.exports = registerBuilding;
