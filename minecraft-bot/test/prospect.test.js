const test = require('node:test');
const assert = require('node:assert/strict');
const { Vec3 } = require('vec3');
const { fixture } = require('../test-support/physics');

test('原木跳搭未发出放置且落回原格才能重跳一次，已尝试放置的回执不重放', async t => {
  for (const mode of ['recover', 'miss', 'changed', 'uncertain']) {
    let attempts = 0;
    const f = fixture(t, { setupMovement(movement) {
      const jump = movement.jumpPlace.bind(movement);
      movement.jumpPlace = async (...args) => {
        attempts++;
        if (mode === 'uncertain') return { ...await jump(...args), ok: false };
        if (mode === 'changed') f.set('stone', 0, 64, 0);
        if (mode === 'recover' && attempts === 2) return jump(...args);
        return { ok: false, status: 'jump_window_missed' };
      };
    } });
    f.inventory.push({ name: 'oak_log', type: f.bot.registry.itemsByName.oak_log.id, count: 3 });
    const result = await f.drive(f.run('terrain_step', { direction: 'up', scaffold_block: 'oak_log' }));
    assert.equal(attempts, ['changed', 'uncertain'].includes(mode) ? 1 : 2);
    assert.equal(f.placements.length, ['recover', 'uncertain'].includes(mode) ? 1 : 0);
    if (mode === 'recover') assert.equal(result.data.status, 'completed');
    else if (mode === 'uncertain') assert.equal(result.data.status, 'uncertain');
    else assert.equal(result.error.code, 'JUMP_WINDOW_MISSED');
  }
});

test('低树冠出口先核实连续地面和末端落点，逐片复核，不能越过障碍清远处的叶子', async t => {
  const f = fixture(t);
  const { canopyExit } = require('../src/tools/mining/prospect');
  f.set('crafting_table', 1, 64, 0);
  for (const z of [-1, 1]) f.set('oak_log', 0, 64, z);
  for (const x of [-1, -2]) f.set('oak_leaves', x, 65, 0);
  f.set('air', -3, 63, 0);
  const exit = canopyExit(f.bot, 2);
  assert.deepEqual(exit.position, { x: -3, y: 63, z: 0 });
  assert.equal(exit.blocks.length, 2);
  assert.equal(canopyExit(f.bot, 1), null);
  const remove = i => f.drive(f.run('mine_block', { canopy_exit: exit.position,
    block_name: exit.blocks[i].name, position: exit.blocks[i].position }));
  assert.equal((await remove(1)).error.code, 'PROSPECT_CHANGED');
  f.set('water', -3, 63, 0);
  assert.equal((await remove(0)).error.code, 'PROSPECT_CHANGED');
  f.set('air', -3, 63, 0);
  f.set('air', 0, 64, 1);
  assert.equal(canopyExit(f.bot, 3), null);
  f.set('oak_log', 0, 64, 1);
  assert.equal((await remove(0)).data.blockRemoved, true);
  f.set('stone', -2, 65, 0);
  assert.equal((await remove(1)).error.code, 'BLOCK_CHANGED');
  f.set('oak_leaves', -2, 65, 0);
  assert.equal((await remove(1)).data.blockRemoved, true);
  assert.equal(f.digs.length, 2);
  assert.equal(f.bot.blockAt(new Vec3(1, 64, 0)).name, 'crafting_table');
});

test('自动放置工作台时保留三面低树冠下的最后一个出口，显式放置不变', async t => {
  const f = fixture(t);
  for (const [x, z] of [[0, -1], [0, 1], [-1, 0]]) f.set('oak_leaves', x, 65, z);
  const args = { block_name: 'crafting_table', position: { x: 1, y: 64, z: 0 },
    reference_position: { x: 1, y: 63, z: 0 }, face: 'up', keep_exit: true };
  for (const name of ['inspect_placement', 'place_block']) {
    assert.equal((await f.run(name, args)).error.code, 'LAST_EXIT');
  }
  assert.equal(f.placements.length, 0);
  assert.equal((await f.run('inspect_placement', { ...args, keep_exit: false })).success, true);
  assert.equal((await f.run('inspect_placement', { ...args, position: { x: -1, y: 64, z: 0 },
    reference_position: { x: -1, y: 63, z: 0 } })).success, true);
  f.set('air', -1, 65, 0);
  assert.equal((await f.run('inspect_placement', args)).success, true);
});

test('探采可从低树冠下进入，干燥天然叶占一格预算，拒绝人工叶、含水叶和成片树叶', async t => {
  const f = fixture(t);
  const p = new Vec3(1, 65, 0);
  const id = f.bot.registry.blocksByName.oak_leaves.defaultState;
  const request = { mode: 'descend', direction: 'east', prospect_from: { x: 0, y: 64, z: 0 },
    target_block: 'stone', max_target_blocks: 1, max_clear_blocks: 1, max_place_blocks: 0 };
  for (const delta of [-1, -2]) {
    f.bot.world.setBlockStateId(p, id + delta);
    const props = f.bot.blockAt(p).getProperties();
    assert.ok(props.waterlogged || props.persistent);
    assert.equal((await f.run('terrain_step', request)).error.code, 'PROSPECT_CHANGED');
  }
  f.set('oak_leaves', 1, 65, 0);
  f.set('oak_leaves', 1, 64, 0);
  assert.equal((await f.run('terrain_step', request)).error.code, 'PROSPECT_CHANGED');
  f.set('air', 1, 64, 0);
  assert.equal((await f.run('terrain_step', { ...request, max_clear_blocks: 0 })).error.code, 'PROSPECT_CHANGED');
  assert.equal(f.digs.length, 0);
  const result = await f.drive(f.run('terrain_step', request));
  assert.equal(result.success, true, JSON.stringify(result));
  assert.deepEqual(result.data.dugBlocks.map(b => b.name), ['oak_leaves', 'stone']);
});

test('首包前射线误拒时只挖同一方块的可见面，其它异常不重发', async t => {
  const f = fixture(t, { origin: new Vec3(14.5, 84, 0.44) });
  const original = f.bot.dig;
  const calls = [];
  f.bot.dig = async (block, force, face) => {
    calls.push(face);
    if (face === 'raycast') throw new Error('Block not in view');
    await original(block);
  };
  f.set('oak_leaves', 14, 85, -1);
  const result = await f.drive(f.run('terrain_step', { mode: 'auto', direction: 'north' }));
  assert.equal(result.success, true, JSON.stringify(result));
  assert.deepEqual(calls, ['raycast', new Vec3(0, 0, 1)]);
  f.set('oak_leaves', 14, 85, -2);
  f.bot.dig = async () => { calls.push('failed'); throw new Error('lost response'); };
  const failed = await f.drive(f.run('terrain_step', { mode: 'auto', direction: 'north' }));
  assert.equal(failed.success, false);
  assert.deepEqual(calls.slice(2), ['failed']);
});

test('浅矿预检可达且不修改世界，斜下采矿保留楼梯，能够走回地面', async t => {
  const f = fixture(t);
  const ore = new Vec3(2, 62, 0);
  f.set('iron_ore', 2, 62, 0);
  f.bot.findBlocks = () => [ore];
  const result = await f.run('inspect_prospect', { block_name: 'iron_ore', remaining: 1, clear_budget: 5 });
  const { stand, steps } = result.data.route;
  assert.equal(f.digs.length, 0);
  assert.equal(steps.length, 2);
  assert.deepEqual(stand, { x: 0, y: 64, z: 0 });
  let p = stand;
  for (const step of steps) {
    const hits = step.blocks.filter(b => b.name === 'iron_ore').length;
    const r = await f.drive(f.run('terrain_step', { prospect_from: p, mode: step.mode, direction: step.direction,
      target_block: 'iron_ore', max_target_blocks: hits, max_clear_blocks: step.blocks.length - hits, max_place_blocks: 0 }));
    assert.ok(r.success, JSON.stringify(r));
    assert.deepEqual(r.data.dugBlocks, step.blocks);
    p = step.position;
  }
  const arrived = await f.drive(f.run('goto_position', { ...stand, arrival_range: 0, wait_seconds: 4 }),
    { onTick: () => new Promise(resolve => setTimeout(resolve, 2)) });
  assert.equal(arrived.data?.status, 'completed', JSON.stringify(arrived));
  assert.equal(f.bot.entity.position.floored().equals(new Vec3(0, 64, 0)), true);
  assert.equal(f.bot.blockAt(ore).name, 'air');
  assert.equal(f.placements.length, 0);
});

test('三格高的矿道里分级走上六格直梯，回程不能挖、放或穿墙', async t => {
  const f = fixture(t, { origin: new Vec3(12.5, 76, -2.3) });
  f.bot.findBlocks = () => [];
  for (let i = 0; i <= 6; i++) {
    const z = i - 3, y = 76 + i;
    for (let h = 75; h < y; h++) f.set('stone', 12, h, z);
    if (i < 6) f.set('stone', 12, y + 3, z);
  }
  const { exit } = (await f.run('inspect_prospect', { block_name: 'coal_ore', remaining: 1, clear_budget: 4 })).data;
  assert.equal(exit.length, 6);
  let p = { x: 12, y: 76, z: -3 };
  const args = { direction: 'south', mode: 'ascend', target_block: 'coal_ore',
    max_target_blocks: 0, max_clear_blocks: 0, max_place_blocks: 0 };
  f.set('stone', 12, 78, -2);
  assert.equal((await f.run('terrain_step', { ...args, prospect_from: p })).error.code, 'PROSPECT_CHANGED');
  f.set('air', 12, 78, -2);
  for (const step of exit) {
    const r = await f.drive(f.run('terrain_step', { ...args, prospect_from: p }));
    assert.ok(r.success, JSON.stringify(r));
    assert.equal(f.bot.entity.position.floored().equals(new Vec3(12, p.y + 1, p.z + 1)), true);
    p = step.position;
  }
  assert.equal(f.digs.length + f.placements.length, 0);
});

test('积雪覆盖矿道时仅按预算清理下方要挖掉的岩土上的薄雪，再挖矿', async t => {
  const f = fixture(t);
  const origin = { x: 0, y: 64, z: 0 };
  const request = { mode: 'descend', direction: 'east', prospect_from: origin,
    target_block: 'iron_ore', max_target_blocks: 1, max_clear_blocks: 2, max_place_blocks: 0 };
  f.set('iron_ore', 1, 63, 0);
  f.set('dirt', 1, 64, 0);
  f.set('snow', 1, 65, 0);
  const { checkStep } = require('../src/tools/mining/prospect');
  const pos = new Vec3(1, 63, 0);
  assert.deepEqual(checkStep(f.bot, pos, 'descend', 'iron_ore').map(b => b.name), ['snow', 'dirt', 'iron_ore']);
  for (const args of [{ ...request, max_clear_blocks: 1 }, { ...request, tool_name: 'iron_pickaxe' }]) {
    assert.equal((await f.run('terrain_step', args)).error.code, 'PROSPECT_CHANGED');
  }
  f.bot.world.setBlockStateId(pos.offset(0, 2, 0), f.bot.registry.blocksByName.snow.maxStateId);
  assert.equal((await f.run('terrain_step', request)).error.code, 'PROSPECT_CHANGED');
  f.set('snow', 1, 65, 0);
  assert.equal(f.digs.length, 0);
  const result = await f.drive(f.run('terrain_step', request));
  assert.equal(result.success, true, JSON.stringify(result));
  assert.deepEqual(result.data.dugBlocks.map(b => b.name), ['snow', 'dirt', 'iron_ore']);
  assert.ok(f.bot.entity.position.floored().equals(pos));
});

test('回程居中时空气被替换，零预算不能开挖新方块', async t => {
  const f = fixture(t);
  const promise = f.run('terrain_step', { direction: 'east', mode: 'flat',
    prospect_from: { x: 0, y: 64, z: 0 }, target_block: 'stone',
    max_clear_blocks: 0, max_target_blocks: 0, max_place_blocks: 0 });
  const result = await f.drive(promise, { onTick: tick => { if (tick === 0) f.set('stone', 1, 64, 0); } });
  assert.equal(result.error?.code, 'PROSPECT_CHANGED');
  assert.equal(f.digs.length, 0);
});

test('原地面入口是薄雪时可以回到入口，拒绝厚雪和细雪，回程不挖不放', async t => {
  for (const mode of ['ascend', 'flat']) {
    const f = fixture(t, { origin: new Vec3(133.34, 71, -11.5) });
    const from = { x: 133, y: 71, z: -12 };
    const dest = new Vec3(132, mode === 'ascend' ? 72 : 71, -12);
    const go = () => f.run('terrain_step', { mode, direction: 'west', prospect_from: from,
      target_block: 'stone', max_target_blocks: 0, max_clear_blocks: 0, max_place_blocks: 0 });
    f.set('grass_block', dest.x, dest.y - 1, dest.z);
    f.bot.world.setBlockStateId(dest, f.bot.registry.blocksByName.snow.maxStateId);
    assert.equal((await go()).error.code, 'PROSPECT_CHANGED');
    f.set('powder_snow', dest.x, dest.y, dest.z);
    assert.equal((await go()).error.code, 'PROSPECT_CHANGED');
    f.set('snow', dest.x, dest.y, dest.z);
    const result = await f.drive(go());
    assert.equal(result.success, true, JSON.stringify(result));
    assert.ok(f.bot.entity.position.floored().equals(dest));
    assert.equal(f.bot.blockAt(dest).name, 'snow');
    assert.equal(f.digs.length + f.placements.length, 0);
  }
});

test('从斜向走进负坐标树根格，松键后十帧仍在 0.2 格范围内', async t => {
  const target = new Vec3(-9.5, 64, 41.5);
  for (const dx of [-1.25, -0.97, -0.8, -0.52, -0.31]) {
    const f = fixture(t, { origin: target.offset(dx, 0, dx * 1.16) });
    for (let i = 0; i < 3; i++) await f.tick();
    const result = await f.drive(f.movement.terrainMove('Steve', target, { kind: 'walk' }));
    assert.equal(result.ok, true);
    for (let i = 0; i < 10; i++) {
      await f.tick();
      assert.ok(f.bot.entity.position.distanceTo(target) <= 0.2, String(dx));
    }
  }
});

test('井顶支撑工作台、箱子或沙子时，跳搭前不得先挖空支撑', async t => {
  const f = fixture(t);
  await f.tick();
  await f.tick();
  f.set('dirt', 0, 66, 0);
  f.set('grass_block', 0, 67, 0);
  for (const name of ['crafting_table', 'chest', 'sand']) {
    f.set(name, 0, 68, 0);
    const result = await f.drive(f.run('terrain_step', { direction: 'up' }));
    assert.equal(result.error?.code, 'PROTECTED_BLOCK');
    assert.equal(f.digs.length + f.placements.length, 0);
  }
});

test('从二格高支路退到阶梯，起跳未越过第一级时身体不能穿入台阶', async t => {
  const f = fixture(t, { origin: new Vec3(-143.5, 63, 3.56) });
  // 实机从 z=3 退回 z=2 后向北起跳。2.3 - 0.3 在浮点下略小于 2，
  // 本地物理可能允许下一帧穿过立面，服务端会反复把玩家退回半空。
  for (let i = -3; i <= 1; i++) {
    f.set('stone', -144, 62 + Math.max(0, -i), 2 + i);
    f.set('stone', -144, 66 - i, 2 + i);
  }
  for (const mode of ['flat', 'ascend']) {
    const start = { x: -144, y: 63, z: mode === 'flat' ? 3 : 2 };
    const result = await f.drive(f.run('terrain_step', { mode, direction: 'north', prospect_from: start,
      target_block: 'iron_ore', max_target_blocks: 0, max_clear_blocks: 0, max_place_blocks: 0 }), {
      onTick() {
        const { y, z } = f.bot.entity.position;
        if (y < 64) assert.ok(z >= 2.3 - 1e-6, `台阶碰撞 y=${y} z=${z}`);
      },
    });
    assert.equal(result.success, true, JSON.stringify(result));
  }
  assert.equal(f.bot.entity.onGround, true);
  assert.equal(f.bot.entity.position.y, 64);
});

test('低顶负坐标矿梯先离开身后矮顶再起跳，连续十阶均只跳一次', async t => {
  const f = fixture(t, { origin: new Vec3(-192.63, 59, 385.5) });
  for (let i = -1; i <= 10; i++) {
    const y = 59 + i, x = -193 + i;
    f.set('stone', x, y - 1, 385);
    f.set('stone', x, y + 3, 385);
  }
  const jumps = [];
  const push = f.bot.setControlState;
  f.bot.setControlState = (key, on) => {
    if (key === 'jump' && on) {
      jumps.push(f.bot.entity.position.x);
    }
    push(key, on);
  };
  for (let i = 0; i < 10; i++) {
    const start = { x: -193 + i, y: 59 + i, z: 385 };
    const r = await f.drive(f.run('terrain_step', { prospect_from: start, direction: 'east', mode: 'ascend',
      target_block: 'iron_ore', max_place_blocks: 0, max_target_blocks: 0, max_clear_blocks: 0 }));
    assert.ok(r.success, JSON.stringify(r));
    assert.equal(f.bot.entity.onGround, true);
    assert.equal(jumps.length, i + 1);
    assert.ok(jumps[i] >= start.x + 0.5 && jumps[i] < start.x + 1);
  }
  assert.equal(f.digs.length + f.placements.length, 0);
});

test('相邻铁矿共享同一段阶梯，不绕挖第二条通道，不超目标数量', async t => {
  const f = fixture(t);
  f.set('iron_ore', 2, 62, 0);
  f.set('iron_ore', 2, 62, 1);
  f.bot.findBlocks = () => [new Vec3(2, 62, 0)];
  for (const remaining of [1, 2]) {
    const scan = await f.run('inspect_prospect', { block_name: 'iron_ore', remaining, clear_budget: 5 });
    const steps = scan.data.route.steps;
    assert.equal(steps.flatMap(s => s.blocks).filter(b => b.name === 'iron_ore').length, remaining);
    if (remaining === 2) assert.equal(steps.at(-1).mode, 'flat');
  }
});

test('从前一次采矿的现存楼梯开侧道，楼梯受阻、材料变化或预算不足则放弃', async t => {
  const f = fixture(t);
  f.set('air', 1, 63, 0);
  f.set('air', 2, 63, 0);
  f.set('air', 2, 62, 0);
  const p = new Vec3(2, 62, 2);
  f.set('iron_ore', p.x, p.y, p.z);
  // 矿层上方的工作台及支撑不可动，排除从其它方向另开直梯。
  f.set('stone', 2, 64, 2);
  f.set('crafting_table', 2, 65, 2);
  f.bot.findBlocks = () => [p];
  const scan = clear_budget => f.run('inspect_prospect', { block_name: 'iron_ore', remaining: 1, clear_budget });
  const route = (await scan(3)).data.route;
  assert.deepEqual(route.steps.map(s => s.mode), ['descend', 'descend', 'flat', 'flat']);
  assert.deepEqual(route.steps.map(s => s.blocks.length), [0, 0, 2, 2]);
  assert.equal((await scan(2)).data.route, null);
  for (const name of ['chest', 'lava', 'water']) {
    f.set(name, 1, 63, 0);
    assert.equal((await scan(3)).data.route, null);
  }
  assert.equal(f.digs.length, 0);
});

test('探采前检查新增危险、工具、支撑及用量，拒绝错误目标', async t => {
  const f = fixture(t);
  f.bot.findBlocks = () => [new Vec3(1, 63, 0)];
  f.set('iron_ore', 1, 63, 0);
  const scan = { block_name: 'iron_ore', remaining: 1, clear_budget: 0 };
  assert.equal((await f.run('inspect_prospect', { ...scan, block_name: 'chest' })).data.supported, false);
  assert.equal((await f.run('inspect_prospect', { ...scan, tool_name: 'wooden_pickaxe' })).error.code, 'TOOL_MISSING');
  const request = { prospect_from: { x: 0, y: 64, z: 0 }, direction: 'east', mode: 'descend',
    target_block: 'iron_ore', max_target_blocks: 1, max_clear_blocks: 0 };
  for (const name of ['lava', 'water']) {
    f.set(name, 1, 63, 1);
    assert.equal((await f.run('inspect_prospect', scan)).data.route, null);
    assert.equal((await f.run('terrain_step', request)).error.code, 'PROSPECT_CHANGED');
  }
  f.set('stone', 1, 63, 1);
  for (const name of ['water', 'gravel', 'lily_of_the_valley', 'crafting_table']) {
    f.set('dirt', 1, 64, 0);
    f.set(name, 1, 65, 0);
    const r = await f.run('terrain_step', { ...request, max_clear_blocks: 1 });
    assert.equal(r.error.code, 'PROSPECT_CHANGED');
  }
  f.set('air', 1, 65, 0);
  f.set('chest', 1, 64, 0);
  assert.equal((await f.run('terrain_step', request)).error.code, 'PROSPECT_CHANGED');
  f.set('dirt', 1, 64, 0);
  assert.equal((await f.run('terrain_step', request)).error.code, 'PROSPECT_CHANGED');
  assert.equal(f.digs.length, 0);
});

test('探采浅沙层必须由上而下，不能掏空落沙或改变普通区域的挖掘权限', async t => {
  const f = fixture(t);
  f.set('sand', 1, 65, 0);
  f.set('sand', 1, 64, 0);
  f.set('sandstone', 1, 63, 0);
  const step = { mode: 'descend', direction: 'east' };
  assert.equal((await f.run('terrain_step', step)).error.code, 'PROTECTED_BLOCK');
  const prospect = { ...step, prospect_from: { x: 0, y: 64, z: 0 },
    target_block: 'iron_ore', max_target_blocks: 0, max_clear_blocks: 3, max_place_blocks: 0 };
  for (const name of ['sand', 'red_sand', 'water', 'cut_sandstone', 'chest']) {
    f.set(name, 1, 66, 0);
    assert.equal((await f.run('terrain_step', prospect)).error.code, 'PROSPECT_CHANGED');
  }
  assert.equal(f.digs.length, 0);
  f.set('air', 1, 66, 0);
  const r = await f.drive(f.run('terrain_step', prospect));
  assert.ok(r.success, JSON.stringify(r));
  assert.deepEqual(r.data.dugBlocks.map(b => b.position.y), [65, 64, 63]);
});

test('导航查询可以原地等同一任务，默认立即返回，取消不能作为到达', async t => {
  const f = fixture(t);
  let status = 'running';
  f.movement.getTask = id => id === 4 ? { taskId: id, status } : null;
  const check = args => f.run('get_movement_task', { task_id: 4, ...args });
  assert.equal((await check()).data.status, 'pending');
  const queued = check({ wait_seconds: 1 });
  setTimeout(() => { status = 'arrived'; }, 10);
  assert.equal((await queued).data.status, 'completed');
  status = 'cancelled';
  assert.equal((await check({ wait_seconds: 1 })).data.status, 'failed');
  assert.equal((await check({ task_id: 3 })).error.code, 'TASK_NOT_FOUND');
  assert.equal((await check({ wait_seconds: 11 })).success, false);
});

test('探路只返回可达站位，先看见的草，缺候选再向外扩展', async t => {
  const f = fixture(t);
  const origin = { x: 0, y: 64, z: 0 };
  f.set('short_grass', 11, 64, 0);
  f.bot.findBlocks = () => [new Vec3(11, 64, 0)];
  const match = await f.run('inspect_scout_route', { origin, block_name: 'short_grass' });
  assert.equal(match.data.observed.x, 11);
  assert.equal(match.data.waypoint.x, 9);
  const retry = await f.run('inspect_scout_route', { origin, block_name: 'short_grass', avoid: match.data.waypoint });
  const next = retry.data.waypoint;
  assert.equal(retry.data.observed, null);
  assert.ok(next.x <= 0.7 * Math.hypot(next.x, next.z));
  const noMatch = await f.run('inspect_scout_route', { origin });
  const { x, z } = noMatch.data.waypoint;
  assert.ok(Math.hypot(x, z) >= 9);
  assert.equal(noMatch.data.coverageComplete, false);
  assert.equal(f.bot.entity.position.x, 0.5);
  assert.equal(f.digs.length, 0);
});

test('树叶接住掉落原木时按实体核对支撑和首个命中，禁止穿墙及损坏玩家放置的叶子', async t => {
  const f = fixture(t, { origin: new Vec3(3.5, 88, 10.6455) });
  const position = { x: 3, y: 92, z: 11 };
  let item = 'spruce_log';
  const entity = { id: 158, isValid: true, position: new Vec3(3.56, 92, 11.42), getDroppedItem: () => ({ name: item }) };
  f.bot.entities[entity.id] = entity;
  const clear = () => f.run('clear_path', { position, log_entity_id: entity.id, max_blocks: 1 });
  f.set('spruce_leaves', 3, 91, 11);
  f.set('stone', 3, 90, 11);
  assert.equal((await clear()).data.cleared, 0);
  f.set('spruce_leaves', 3, 90, 11);
  item = 'stick';
  assert.equal((await clear()).data.cleared, 0);
  item = 'spruce_log';
  entity.position.y += 0.4;
  assert.equal((await clear()).data.cleared, 0);
  entity.position.y = 92;
  const leaf = f.bot.registry.blocksByName.spruce_leaves;
  const support = new Vec3(3, 91, 11);
  for (let id = leaf.minStateId; id <= leaf.maxStateId; id++) {
    f.bot.world.setBlockStateId(support, id);
    if (f.bot.blockAt(support).getProperties().persistent) break;
  }
  assert.equal((await clear()).data.cleared, 0);
  f.set('spruce_leaves', 3, 91, 11);
  assert.equal(f.digs.length, 0);
  for (const y of [90, 91]) {
    const result = await clear();
    assert.equal(result.data?.clearedBlocks[0]?.position.y, y, JSON.stringify(result));
  }
  assert.equal(f.digs.length, 2);
});

test('地表探路不会钻进有岩顶的洞室，在地下能沿原来方向折返见天', async t => {
  const f = fixture(t);
  const scout = origin => f.run('inspect_scout_route', { origin });
  for (let x = -32; x <= 31; x++) {
    for (let z = -16; z <= 15; z++) {
      if (x >= 2) f.set('stone', x, 68, z);
    }
  }
  const start = { x: -36, y: 64, z: 0 };
  const outside = await scout(start);
  assert.ok(!outside.data.waypoint || outside.data.waypoint.x < 2);
  for (let x = -4; x <= 1; x++) {
    for (let z = -16; z <= 15; z++) f.set('stone', x, 68, z);
  }
  const inside = await scout(start);
  assert.ok(inside.data.waypoint.x < -4);
  assert.equal(f.digs.length + f.placements.length, 0);
});

test('探索路点拒绝水面和无支撑格，普通坐标导航不受影响', async t => {
  const f = fixture(t);
  const goal = { x: 3, y: 64, z: 0, arrival_range: 0, wait_seconds: 0 };
  for (const floor of ['water', 'air', 'cactus']) {
    f.set(floor, 3, 63, 0);
    const r = await f.run('goto_position', { ...goal, dry_waypoint: true });
    assert.equal(r.error.code, 'UNSAFE_WAYPOINT');
    assert.ok(!f.bot.pathfinder.goal);
  }
  f.set('water', 3, 63, 0);
  assert.equal((await f.run('goto_position', goal)).data.status, 'pending');
});

test('荒地寻路绕开有仙人掌的近道，不把伤害方块作为落脚面', async t => {
  const f = fixture(t);
  const moves = f.bot.pathfinder.movements;
  const { GoalBlock } = require('mineflayer-pathfinder').goals;
  for (const name of ['powder_snow', 'campfire', 'soul_campfire', 'magma_block', 'cactus']) {
    f.set(name, 3, 64, 0);
    const block = moves.getBlock(f.bot.entity.position.floored(), 3, 0, 0);
    assert.equal(block.physical, false);
    assert.equal(block.safe, false);
  }
  const { result } = f.bot.pathfinder.getPathFromTo(moves, f.bot.entity.position,
    new GoalBlock(6, 64, 0), { optimizePath: false, timeout: 200, tickTimeout: 200 }).next().value;
  assert.equal(result.status, 'success');
  assert.ok(result.path.every(p => Math.abs(p.x - 3) + Math.abs(p.z) > 1));
  assert.equal(f.digs.length + f.placements.length, 0);
});

test('带薄雪的下坡遇到一次物理帧停顿，寻路器继续原目标且不挖放', async t => {
  const f = fixture(t);
  for (let x = 1; x <= 11; x++) {
    const y = x < 4 ? 64 : x < 8 ? 63 : 62;
    for (let h = y; h < 64; h++) f.set('air', x, h, 0);
    f.set('snow_block', x, y - 1, 0);
    f.set('snow', x, y, 0);
  }
  const goals = [], resets = [];
  f.bot.on('goal_updated', goal => { if (goal) goals.push(goal); });
  f.bot.on('path_reset', reason => resets.push(reason));
  const now = performance.now;
  let delay = 0;
  t.mock.method(performance, 'now', () => now() + delay);
  const result = await f.drive(f.run('goto_position', {
    x: 10, y: 62, z: 0, arrival_range: 0, dry_waypoint: true
  }), { onTick: i => { if (i === 20) delay = 4700; } });
  assert.equal(result.data?.status, 'completed', JSON.stringify(result));
  assert.equal(goals.length, 1);
  assert.deepEqual(resets, ['stuck']);
  assert.ok(f.bot.entity.position.floored().equals(new Vec3(10, 62, 0)));
  assert.equal(f.digs.length + f.placements.length, 0);
});

test('探索沿干燥岩坡下降两格，禁止三格、液体和非完整落点，结束恢复一级限制', async t => {
  const f = fixture(t), start = f.bot.entity.position.floored();
  const moves = f.bot.pathfinder.movements;
  const landing = () => moves.getLandingBlock(start, { x: 1, z: 0 });
  for (let x = 1; x <= 4; x++) for (const y of [62, 63]) f.set('air', x, y, 0);
  assert.equal(landing(), null);
  moves.setCanopyDescent(false, true);
  for (const name of ['air', 'water', 'powder_snow', 'cactus', 'oak_slab', 'crafting_table']) {
    f.set(name, 1, 61, 0);
    assert.equal(landing(), null, name);
  }
  f.set('water', 1, 62, 0);
  assert.equal(landing(), null);
  f.set('grass_block', 1, 61, 0);
  f.set('snow', 1, 62, 0);
  assert.equal(landing().position.y, 62);
  moves.setCanopyDescent(false);
  await f.tick();
  await f.tick();
  const result = await f.drive(f.run('goto_position', { x: 3, y: 62, z: 0, arrival_range: 0, dry_waypoint: true }));
  assert.equal(result.success, true, JSON.stringify(result));
  assert.equal(f.bot.entity.position.y, 62);
  assert.equal(landing(), null);
  assert.equal(f.digs.length + f.placements.length, 0);
});

test('只允许打掉相邻低一格的无碰撞草，脚边和脚下的支撑保持不变', async t => {
  const f = fixture(t);
  const mine = (name, x = 1, y = 63) => f.run('mine_block', { position: { x, y, z: 0 }, block_name: name });
  f.set('dirt', 1, 62, 0);
  for (const name of ['stone', 'grass_block', 'dirt']) {
    f.set(name, 1, 63, 0);
    assert.equal((await mine(name)).error.code, 'UNSAFE_TARGET');
  }
  f.set('short_grass', 1, 63, 0);
  f.bot.canSeeBlock = () => true;
  assert.equal((await mine('short_grass')).data?.blockRemoved, true);
  assert.equal((await mine('dirt', 1, 62)).error.code, 'UNSAFE_TARGET');
  const floor = f.bot.blockAt(new Vec3(0, 63, 0));
  assert.equal((await mine(floor.name, 0)).error.code, 'UNSAFE_TARGET');
  assert.equal(f.digs.length, 1);
  assert.equal(f.bot.blockAt(new Vec3(1, 62, 0)).name, 'dirt');
});

test('薄雪上能选打草站位，清雪须明示且复查层数，普通挖掘仍需合适工具', async t => {
  const f = fixture(t), position = { x: 1, y: 64, z: 0 };
  for (let x = -3; x <= 5; x++) for (let z = -4; z <= 4; z++) f.set('snow', x, 64, z);
  f.set('short_grass', 3, 64, 0);
  const options = await f.run('find_interaction_positions', { position: { ...position, x: 3 } });
  assert.ok(options.data.candidates.some(c => Math.floor(c.position.x) !== 3));
  const args = { block_name: 'snow', position };
  assert.equal((await f.run('mine_block', args)).error.code, 'TOOL_MISSING');
  const clear = { ...args, clear_snow_layer: true };
  f.bot.world.setBlockStateId(new Vec3(1, 64, 0), f.bot.registry.blocksByName.snow.maxStateId);
  assert.equal((await f.run('mine_block', clear)).error.code, 'BLOCK_CHANGED');
  assert.equal(f.digs.length, 0);
  f.set('snow', 1, 64, 0);
  f.bot.canSeeBlock = () => true;
  const r = await f.run('mine_block', clear);
  assert.equal(r.data?.blockRemoved, true, JSON.stringify(r));
  assert.equal(f.digs.length, 1);
});

test('雪坡可以踩无碰撞的薄雪，在只有六格的山脊上探路，不把厚雪或细雪当站位', async t => {
  const f = fixture(t);
  const { dryStand } = require('../src/tools/movement/routes');
  const p = new Vec3(6, 64, 0);
  for (let x = -10; x <= 12; x++) for (let z = -10; z <= 12; z++) {
    f.set('powder_snow', x, 63, z);
  }
  assert.equal(dryStand(f.bot, p), false);
  for (let x = 0; x <= 6; x++) {
    f.set('grass_block', x, 63, 0);
    f.set('snow', x, 64, 0);
  }
  f.bot.findBlocks = () => [];
  assert.equal(dryStand(f.bot, p), true);
  const result = await f.run('inspect_scout_route', { origin: { x: 0, y: 64, z: 0 }, trees: true });
  assert.deepEqual(result.data.waypoint, { x: 6, y: 64, z: 0 });
  f.bot.world.setBlockStateId(p, f.bot.registry.blocksByName.snow.maxStateId);
  assert.equal(dryStand(f.bot, p), false);
  f.set('powder_snow', 6, 64, 0);
  assert.equal(dryStand(f.bot, p), false);
  assert.equal(f.digs.length + f.placements.length, 0);
});

test('没有树木线索的雪原优先露出草地的方向，陡壁前沿山脚换视野', async t => {
  const f = fixture(t);
  f.bot.findBlocks = () => [];
  const scout = origin => f.run('inspect_scout_route', { origin, trees: true });
  for (let x = -10; x <= 12; x++) for (let z = -10; z <= 10; z++) {
    f.set('grass_block', x, 63, z);
    f.set('snow', x, 64, z);
  }
  f.set('air', -10, 64, 0);
  const first = await scout({ x: 0, y: 64, z: 0 });
  assert.deepEqual(first.data.waypoint, { x: -10, y: 64, z: 0 });
  assert.equal(first.data.observed, null);
  for (let x = -10; x < 0; x++) for (let z = -10; z <= 10; z++) {
    for (let y = 64; y < 76; y++) f.set('stone', x, y, z);
  }
  const along = await scout({ x: 128, y: 64, z: 0 });
  assert.equal(along.data.waypoint.x, 0);
  assert.equal(along.data.waypoint.y, 64);
  assert.ok(Math.abs(along.data.waypoint.z) >= 6);
  assert.equal(f.digs.length + f.placements.length, 0);
});

test('在没有树的荒地向远处草地分段前进，不能把草地当作已发现树干', async t => {
  const f = fixture(t);
  const dirt = new Vec3(27, 63, 0);
  for (let x = 12; x <= 31; x++) {
    for (let z = -8; z <= 8; z++) f.set('red_sand', x, 63, z);
  }
  f.set('grass_block', 27, 63, 0);
  f.set('oak_log', -10, 66, 0);
  f.set('oak_log', -10, 67, 0);
  f.bot.findBlocks = ({ matching }) => matching === f.bot.registry.blocksByName.grass_block.id
    ? [dirt] : [new Vec3(-10, 66, 0)];
  const result = await f.run('inspect_scout_route', { origin: { x: 0, y: 64, z: 0 }, trees: true });
  assert.ok(result.data.waypoint.x >= 18);
  assert.equal(result.data.observed, null);
  const away = await f.run('inspect_scout_route', { origin: { x: 45, y: 64, z: 0 }, trees: true });
  assert.ok(Math.hypot(away.data.waypoint.x - 45, away.data.waypoint.z) >= 50);
  assert.equal(away.data.observed, null);
  assert.equal(f.digs.length, 0);
  assert.deepEqual(f.bot.entity.position, new Vec3(0.5, 64, 0.5));
});

test('出生在无法安全下坡的树冠时，只接受通往完整原木列的连续树叶', async t => {
  const f = fixture(t, { origin: new Vec3(1.5, 70, 1.5) });
  for (let x = -9; x <= 10; x++) for (let z = -9; z <= 10; z++) {
    for (let y = 66; y < 70; y++) f.set('air', x, y, z);
    f.set('grass_block', x, 63, z);
  }
  for (let y = 64; y <= 69; y++) f.set('oak_log', 3, y, 1);
  f.set('oak_leaves', 1, 69, 1);
  f.set('oak_leaves', 2, 69, 1);
  f.set('oak_leaves', 3, 70, 1);
  f.bot.findBlocks = () => [new Vec3(3, 68, 1)];
  const r = await f.run('inspect_tree', {});
  assert.deepEqual(r.data.approach, { x: 3, y: 71, z: 1 });
  assert.deepEqual(r.data.crown.leaves, [{ name: 'oak_leaves', position: { x: 3, y: 70, z: 1 } }]);
  f.set('chest', 3, 70, 1);
  assert.equal((await f.run('inspect_tree', {})).data.crown, undefined);
  assert.equal(f.digs.length, 0);
});

test('低枝遮挡的云杉优先选择绕过苔石的直线进树路线', async t => {
  const f = fixture(t);
  f.set('podzol', 3, 63, 0);
  for (let y = 64; y <= 70; y++) f.set('spruce_log', 3, y, 0);
  f.set('mossy_cobblestone', 2, 64, 0);
  f.set('spruce_leaves', 3, 65, 1);
  f.set('dirt', 3, 63, 1);
  f.bot.findBlocks = () => [new Vec3(3, 65, 0)];
  const result = await f.run('inspect_tree', {});
  assert.ok(result.data.approach);
  assert.notEqual(result.data.approach.x, 2);
  assert.equal(f.digs.length, 0);
});
