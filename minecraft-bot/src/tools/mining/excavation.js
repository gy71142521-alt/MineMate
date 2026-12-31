const { object, text, number, position, describe } = require('../schema');
const { ensure, vector, plainPosition, distance, state, ToolError } = require('../common');
const { jumpPlace, full, AIR } = require('../building/pillar');
const { createSliceOrder, SIDES, clamp } = require('./excavation-order');
const { sees } = require('./vein');
const { checkStep, desert, naturalLeaf } = require('./prospect');
const { soft, thinSnow } = require('../movement/routes');

const boundsSchema = object({ min: position, max: position });
const OFFSETS = { north: [0, 0, -1], south: [0, 0, 1], west: [-1, 0, 0], east: [1, 0, 0] };
const HAZARD = /water|lava|fire|portal|powder_snow|magma/;
const ALLOWED = /^(?:stone|cobblestone|deepslate|cobbled_deepslate|tuff|calcite|granite|diorite|andesite|dirt|coarse_dirt|rooted_dirt|grass_block|netherrack|end_stone|basalt|blackstone|ancient_debris|\w+_(?:ore|log|wood|leaves|stem|hyphae))$/;
const key = p => `${p.x},${p.y},${p.z}`;
const inside = (p, b) => ['x', 'y', 'z'].every(k => p[k] >= b.min[k] && p[k] <= b.max[k]);
const volume = b => ['x', 'y', 'z'].reduce((n, k) => n * (b.max[k] - b.min[k] + 1), 1);
function checkedBounds(b) {
  ensure(['x', 'y', 'z'].every(k => b.min[k] <= b.max[k]) && volume(b) <= 512,
    'REGION_TOO_LARGE', '区域各轴最小值不能大于最大值，体积最多512格。');
}
function read(ctx, p) {
  ctx.check();
  const minY = ctx.bot.game?.minY, height = ctx.bot.game?.height;
  ensure(Number.isFinite(minY) && Number.isFinite(height) && p.y >= minY && p.y < minY + height,
    'OUT_OF_RANGE', '目标超出当前维度高度。');
  const block = ctx.bot.blockAt(p);
  ensure(block, 'CHUNK_UNAVAILABLE', '区域中存在尚未加载的方块。');
  return block;
}
function points(bounds) {
  const out = [];
  for (let y = bounds.max.y; y >= bounds.min.y; y--)
    for (let z = bounds.min.z; z <= bounds.max.z; z++)
      for (let x = bounds.min.x; x <= bounds.max.x; x++) out.push(vector({ x, y, z }));
  return out;
}

function inspectRegion(ctx, a) {
  // 同一个只读入口也用于批次后的独立复查；不依赖作业游标或上批done。
  if (a.bounds) {
    ensure(!a.position && a.radius === undefined && a.max_volume === undefined, 'INVALID_ARGUMENT', 'bounds复查不能与种子扩张参数混用。');
    ensure(!a.block_name || ctx.bot.registry.blocksByName[a.block_name], 'UNKNOWN_BLOCK', '目标方块名称未注册。');
    checkedBounds(a.bounds);
    const cells = points(a.bounds);
    ensure(cells.every(p => distance(ctx.bot.entity.position, p) <= 24), 'OUT_OF_RANGE', '复查区域须全部位于当前24格内。');
    const solids = cells.map(p => ({ name: read(ctx, p).name, position: plainPosition(p) })).filter(b => !AIR.has(b.name));
    return state('completed', { bounds: a.bounds, volume: cells.length, solidCount: solids.length,
      remaining: solids, targetCount: a.block_name ? solids.filter(b => b.name === a.block_name).length : null,
      complete: true, discovery: 'fixed_bounds_recheck' });
  }
  ensure(a.position && a.block_name, 'INVALID_ARGUMENT', '识别需要position与block_name；复查需要bounds。');
  const seed = vector(a.position), radius = a.radius ?? 8, maximum = a.max_volume ?? 256;
  ensure(distance(ctx.bot.entity.position, seed) <= 16, 'OUT_OF_RANGE', '种子须位于Bot周围16格内。');
  ensure(ctx.bot.registry.blocksByName[a.block_name], 'UNKNOWN_BLOCK', '目标方块名称未注册。');
  ensure(read(ctx, seed).name === a.block_name, 'BLOCK_CHANGED', '种子方块与指定名称不同。');
  let bounds = { min: plainPosition(seed), max: plainPosition(seed) }, complete = true, reason = null;
  const cache = new Map([[key(seed), read(ctx, seed)]]);
  const get = p => { const k = key(p); if (!cache.has(k)) cache.set(k, read(ctx, p)); return cache.get(k); };
  // 按用户定义扩张整个包围盒的外壳；包含对角邻接，也可能合入外壳上的其它同类矿石。
  for (let round = 0; round <= radius * 6 + 1; round++) {
    const next = structuredClone(bounds);
    for (let y = bounds.min.y - 1; y <= bounds.max.y + 1; y++)
      for (let z = bounds.min.z - 1; z <= bounds.max.z + 1; z++)
        for (let x = bounds.min.x - 1; x <= bounds.max.x + 1; x++) {
          const p = vector({ x, y, z });
          if (inside(p, bounds)) continue;
          if (Math.max(Math.abs(x - seed.x), Math.abs(y - seed.y), Math.abs(z - seed.z)) > radius) {
            complete = false; reason = 'RADIUS_LIMIT'; continue;
          }
          if (cache.size >= 4096 && !cache.has(key(p))) { complete = false; reason = 'SCAN_LIMIT'; continue; }
          if (get(p).name !== a.block_name) continue;
          for (const k of ['x', 'y', 'z']) { next.min[k] = Math.min(next.min[k], p[k]); next.max[k] = Math.max(next.max[k], p[k]); }
        }
    if (volume(next) > maximum) { complete = false; reason = 'VOLUME_LIMIT'; break; }
    if (JSON.stringify(next) === JSON.stringify(bounds)) break;
    bounds = next;
  }
  const blocks = points(bounds).map(p => ({ name: get(p).name, position: plainPosition(p) }));
  const targets = blocks.filter(b => b.name === a.block_name);
  return state('completed', { bounds, volume: volume(bounds), targetCount: targets.length, targets,
    solidCount: blocks.filter(b => !AIR.has(b.name)).length, scanned: cache.size, complete, reason,
    discovery: 'loaded_bounding_shell', note: '读取已加载方块，包括埋藏目标；不等于视觉识别。' });
}

function allowed(ctx, p, prospect = false) {
  const block = read(ctx, p);
  ensure(AIR.has(block.name) || ALLOWED.test(block.name) || (prospect && (desert.test(block.name) || thinSnow(block))),
    'PROTECTED_BLOCK', '区域推进只挖普通岩土、原木树叶和矿石，不挖功能方块或未知材质。');
  return block;
}
function support(ctx, p) {
  const b = read(ctx, p);
  ensure(full(b) && !HAZARD.test(b.name), 'NO_SUPPORT', '目标脚下没有可靠的一格支撑。');
}
async function move(ctx, p, kind = 'walk') {
  ensure(typeof ctx.movement?.terrainMove === 'function', 'NOT_READY', '逐格控制器尚未就绪。');
  const r = await ctx.step(() => ctx.movement.terrainMove(ctx.username, p.offset(0.5, 0, 0.5), { kind, signal: ctx.signal }));
  if (!r.ok) {
    const actual = ctx.bot.entity.position, target = p.offset(0.5, 0, 0.5);
    const point = v => `${v.x.toFixed(3)},${v.y.toFixed(3)},${v.z.toFixed(3)}`;
    const detail = `${r.message ?? '未确认移动完成。'} mode=${kind} target=(${point(target)}) actual=(${point(actual)}) horizontal_error=${Math.hypot(actual.x - target.x, actual.z - target.z).toFixed(3)} onGround=${ctx.bot.entity.onGround === true}`;
    ctx.logger?.error(`[Movement] 逐格失败 status=${r.status ?? 'unknown'} ${detail}`);
    ensure(false, 'TERRAIN_MOVE_FAILED', detail);
  }
}
async function clear(ctx, p, digBlock, descent, dug, toolName, beforeDig, afterDig, prospect = false) {
  const b = allowed(ctx, p, prospect);
  if (AIR.has(b.name)) return;
  beforeDig?.(p, b);
  ctx.logger?.log(`[Excavation] 挖掘 ${b.name} @ ${p.x} ${p.y} ${p.z}`);
  const snow = prospect && thinSnow(b);
  const r = await digBlock(ctx, { position: plainPosition(p), block_name: b.name, ...(toolName ? { tool_name: toolName } : {}) },
    { terrainDescent: descent, digFace: snow ? null : 'raycast', clearSnow: snow,
      visible: block => (!prospect || !block.name.endsWith('_leaves') || naturalLeaf(block)) &&
        sees(ctx.bot, q => ctx.bot.blockAt(q), ctx.bot.entity.position, p) });
  ensure(r.status === 'completed' && r.blockRemoved === true, 'DIG_UNCONFIRMED', '方块移除未确认，请查询实际状态。');
  dug.push({ name: b.name, position: plainPosition(p) });
  afterDig?.(p);
}

async function terrainStep(ctx, a, deps) {
  const { yaw, pitch } = ctx.bot.entity;
  try {
    return await performTerrainStep(ctx, a, deps);
  } finally {
    // 挖掘/前进/跳搭均会转头；整步结束恢复进入时的水平朝向和俯仰角。
    // 已取消或生命周期失效时不发送迟到的转头操作。
    if (!ctx.signal.aborted && Number.isFinite(yaw) && Number.isFinite(pitch)) {
      ctx.check();
      await ctx.step(() => ctx.bot.look(yaw, pitch, true));
    }
  }
}

async function performTerrainStep(ctx, a, deps) {
  const { digBlock } = deps;
  if (a.prospect_from) {
    for (let i = 0; i < 12 && !ctx.bot.entity.onGround; i++) await ctx.pause(50);
  }
  const start = ctx.bot.entity.position.floored();
  if (a.prospect_from) {
    ensure(start.equals(vector(a.prospect_from)) && OFFSETS[a.direction] && ['descend', 'flat', 'ascend'].includes(a.mode)
      && a.target_block && Number.isInteger(a.max_target_blocks) && Number.isInteger(a.max_clear_blocks),
    'PROSPECT_CHANGED', '探采需要从指定格按阶梯路线走，且必须有方块预算。');
  }
  ctx.logger?.log(`[Excavation] 单步 direction=${a.direction} mode=${a.mode ?? 'auto'} start=${start.x},${start.y},${start.z}`);
  const dug = deps.record?.dug ?? [], placed = deps.record?.placed ?? [];
  ensure(ctx.bot.entity.onGround === true, 'NOT_GROUNDED', '逐格推进需要先站稳。');
  if (a.direction === 'up') {
    for (const dy of [2, 3]) allowed(ctx, start.offset(0, dy, 0));
    // 挖掉井顶后，上面一格可能正是工作台、箱子或落沙。提前拒绝，
    // 不等下一格才发现挖空了它的支撑。井顶原本是空气时不影响跳搭。
    if (!AIR.has(read(ctx, start.offset(0, 3, 0)).name)) allowed(ctx, start.offset(0, 4, 0));
    await move(ctx, start); // 起跳前以实际物理帧确认居中及站稳。
    // 1.8格高的玩家完整起跳略高于3格，延迟放置前不能先碰头。
    for (const dy of [2, 3]) await clear(ctx, start.offset(0, dy, 0), digBlock, false, dug, a.tool_name, deps.beforeDig, deps.afterDig);
    deps.beforePlace?.();
    const args = { block_name: a.scaffold_block ?? 'cobblestone', place_delay_ms: a.place_delay_ms };
    let r;
    try {
      r = await jumpPlace(ctx, args);
    } catch (error) {
      // jumpPlace 只在未发送放置时抛出此错误。砍高树偶遇物理帧停顿，
      // 落回原格后允许重跳一次，不重放上面的清障，也不重试 uncertain。
      if (!(error instanceof ToolError) || error.code !== 'JUMP_WINDOW_MISSED' ||
          !args.block_name.endsWith('_log') || (args.place_delay_ms ?? 300) !== 300) throw error;
      ctx.check();
      for (let i = 0; i < 8 && !ctx.bot.entity.onGround; i++) await ctx.pause(50);
      ctx.check();
      if (!ctx.bot.entity.onGround || !ctx.bot.entity.position.floored().equals(start) ||
          !AIR.has(read(ctx, start).name)) throw error;
      ctx.logger?.log('[Movement] 跳搭未发送放置，已落回原格，重新检查支撑和材料后再跳一次。');
      r = await jumpPlace(ctx, args);
    }
    placed.push(...(r.placedBlocks ?? []));
    return { ...r, start: plainPosition(start), dugBlocks: dug, placedBlocks: placed };
  }
  let target, cells, mode = a.mode ?? 'auto';
  if (a.direction === 'down') {
    target = start.offset(0, -1, 0); cells = [target]; mode = 'drop';
  } else {
    const direction = OFFSETS[a.direction];
    ensure(direction, 'INVALID_ARGUMENT', '方向必须为东西南北、up或down。');
    const front = start.offset(...direction);
    if (mode === 'auto') {
      const headEmpty = AIR.has(read(ctx, front.offset(0, 1, 0)).name);
      const feetEmpty = AIR.has(read(ctx, front).name);
      if (headEmpty && feetEmpty) {
        // N1=N2=0优先向前走，不因最终目标Y不同而先挖前方地面。
        // 一格深沟槽允许自然下落；使用低一格的真实落点核验，不能继续等待原高度。
        mode = full(read(ctx, front.offset(0, -1, 0))) ? 'flat' : 'descend';
        ctx.logger?.log(`[Excavation] N1=0 N2=0 action=walk landing_y=${start.y + (mode === 'descend' ? -1 : 0)}`);
      } else {
        mode = a.target_y > start.y && full(read(ctx, front)) ? 'ascend'
          : a.target_y < start.y ? 'descend' : 'flat';
      }
    }
    target = front.offset(0, mode === 'ascend' ? 1 : mode === 'descend' ? -1 : 0, 0);
    cells = mode === 'ascend' ? [start.offset(0, 2, 0), target.offset(0, 1, 0), target]
      : mode === 'descend' ? [front.offset(0, 1, 0), front, target] : [target.offset(0, 1, 0), target];
  }
  support(ctx, target.offset(0, -1, 0));
  // 探采入口允许踩在单层积雪上。返回同一格时保留积雪，厚雪和细雪不适用。
  if (a.prospect_from && thinSnow(read(ctx, target))) cells = cells.filter(p => !p.equals(target));
  if (a.prospect_from && mode === 'ascend') {
    ensure(a.max_target_blocks === 0 && a.max_clear_blocks === 0 && cells.every(p =>
      soft.test(read(ctx, p).name)),
    'PROSPECT_CHANGED', '上行路线被挡，不能在回程挖掘。');
  } else if (a.prospect_from) {
    const actual = checkStep(ctx.bot, target, mode, a.target_block);
    ensure(!a.tool_name || !actual?.some(b => b.name === 'snow'), 'PROSPECT_CHANGED', '指定工具时不额外空手清雪。');
    ensure(actual && actual.filter(b => b.name === a.target_block).length === a.max_target_blocks &&
      actual.filter(b => b.name !== a.target_block).length === a.max_clear_blocks, 'PROSPECT_CHANGED', '阶梯、支撑或挖掘用量发生变化。');
  }
  // 草与蕨没有碰撞体，穿过时保留植物。不得将其当作挖掘目标、空气或支撑。
  if (a.direction !== 'down') cells = cells.filter(p => !/^(short_grass|tall_grass|fern|large_fern)$/.test(read(ctx, p).name));
  // 居中或挖上一格时方块可能被替换；不允许用旧的清障预算开挖新目标。
  const expected = cells.map(p => allowed(ctx, p, !!a.prospect_from).name);
  await move(ctx, start); // 每步从方块中心开始。
  for (const [i, p] of cells.entries()) {
    support(ctx, target.offset(0, -1, 0));
    if (a.prospect_from) {
      ensure(read(ctx, p).name === expected[i], 'PROSPECT_CHANGED', '探采途中方块变化，停止开挖。');
      ensure(!/^(red_)?sand$/.test(read(ctx, p.offset(0, 1, 0)).name),
        'PROSPECT_CHANGED', '上方出现落沙风险，停止开挖。');
    }
    await clear(ctx, p, digBlock, mode === 'drop' || mode === 'descend', dug, a.tool_name,
      deps.beforeDig, deps.afterDig, !!a.prospect_from);
  }
  await move(ctx, target, mode === 'ascend' ? 'ascend' : mode === 'drop' ? 'drop' : 'walk');
  return state('completed', { start: plainPosition(start), position: plainPosition(ctx.bot.entity.position),
    direction: a.direction, mode, dugBlocks: dug, placedBlocks: placed });
}

async function batch(ctx, a, deps, job) {
  checkedBounds(a.bounds);
  ensure(points(a.bounds).every(p => distance(ctx.bot.entity.position, p) <= 24), 'OUT_OF_RANGE', '区域须全部位于当前24格范围内。');
  const dug = [], placed = [], maximum = a.max_blocks ?? 8, maxSteps = a.max_steps ?? 24;
  const observedAir = new Map();
  const rememberAir = p => { if (inside(p, a.bounds)) observedAir.set(key(p), p); };
  const checkCleared = () => {
    for (const p of observedAir.values()) ensure(AIR.has(read(ctx, p).name), 'REGION_CHANGED',
      '本次调用中已确认清空的位置重新出现方块，请检查当前区域；后续新批次会重新读取方块。');
  };
  const budgets = budgetChecks(a, dug, placed);
  const beforeDig = (p, b) => {
    checkCleared();
    ensure(dug.length < maximum, 'BATCH_BLOCK_LIMIT', '本批挖掘数量已达到上限。');
    budgets.beforeDig(p, b);
  };
  let steps = 0, error = null;
  let entryReached = false;
  const entryTarget = a.entry_position ? vector(a.entry_position) : null;
  const targetHistory = [];
  const scan = () => points(a.bounds).filter(p => !AIR.has(read(ctx, p).name));
  const advance = async goal => {
    const own = ctx.bot.entity.position.floored();
    const axis = a.axis_order === 'zx' ? ['z', 'x'] : ['x', 'z'];
    const dim = axis.find(k => own[k] !== goal[k]);
    if (dim) {
      const direction = dim === 'x' ? (own.x < goal.x ? 'east' : 'west') : (own.z < goal.z ? 'south' : 'north');
      await act({ direction, mode: 'auto', target_y: goal.y });
    } else if (own.y < goal.y) await act({ direction: 'up' });
    else if (own.y > goal.y) await act({ direction: 'down' });
    else return true;
    return false;
  };
  const act = async args => {
    ensure(steps < maxSteps, 'BATCH_STEP_LIMIT', '本批推进次数已达到上限。');
    steps++;
    const r = await terrainStep(ctx, { ...args, scaffold_block: a.scaffold_block, tool_name: a.tool_name, place_delay_ms: a.place_delay_ms },
      { ...deps, beforeDig, beforePlace: budgets.beforePlace, afterDig: rememberAir, record: { dug, placed } });
    ensure(r.status === 'completed', 'UNCONFIRMED_RESULT', '逐格动作结果不确定。');
    // 本工具明确放下的垫块属于已知副作用，不误判成外部补放。
    for (const block of r.placedBlocks ?? []) observedAir.delete(key(block.position));
    checkCleared();
  };
  try {
    ensure(!job.uncertain, 'UNCONFIRMED_RESULT', '上批结果不确定，请先核对实际状态并停止原作业后重新开始。');
    ensure(!a.entry_position || a.phase === 'enter', 'INVALID_ARGUMENT', 'entry_position仅用于phase=enter。');
    if (a.phase === 'enter') {
      ensure(entryTarget && inside(entryTarget, a.bounds), 'INVALID_ARGUMENT', '进入坐标必须是包围盒内的整数脚部坐标。');
      ctx.logger?.log(`[Excavation] 进入区域 target=${entryTarget.x},${entryTarget.y},${entryTarget.z}`);
      // 先按直角路线清障到目标XZ，再补齐高度；不提前执行区域队列。
      while (!ctx.bot.entity.position.floored().equals(entryTarget)) await advance(entryTarget);
      await move(ctx, entryTarget);
      entryReached = ctx.bot.entity.onGround === true && ctx.bot.entity.position.floored().equals(entryTarget);
      ensure(entryReached, 'REGION_ENTRY_UNCONFIRMED', '尚未确认Bot已站稳进入指定方块。');
      ctx.logger?.log(`[Excavation] 已进入区域 position=${entryTarget.x},${entryTarget.y},${entryTarget.z}`);
    } else {
      if (a.phase === 'excavate') {
        ensure(inside(ctx.bot.entity.position.floored(), a.bounds), 'REGION_ENTRY_REQUIRED', '须先准确进入包围盒内，再开始区域挖掘。');
        ctx.logger?.log('[Excavation] 开始盒内区域挖掘');
      }
      // 新调用重新核对固定队列，允许玩家在两批之间补放已挖过的位置。
      // 只重置游标，保留进入面和蛇形顺序，避免按Bot当前位置重排。
      const previousCursor = job.cursor;
      job.cursor = 0;
      while (job.cursor < job.order.length && AIR.has(read(ctx, job.order[job.cursor].position).name)) {
        rememberAir(job.order[job.cursor].position); job.cursor++;
      }
      if (job.cursor < previousCursor) {
        job.preparedSlice = Math.min(job.preparedSlice, job.order[job.cursor].slice);
        job.staging = null; job.loggedCursor = -1;
      }
      while (dug.length < maximum) {
        checkCleared();
        // 只跳过已经读到空气的目标；不按当前位置重新排序，也不在移动后更换目标。
        while (job.cursor < job.order.length && AIR.has(read(ctx, job.order[job.cursor].position).name)) {
          rememberAir(job.order[job.cursor].position); job.cursor++;
        }
        if (job.cursor >= job.order.length) {
          checkCleared();
          break;
        }
        const entry = job.order[job.cursor], target = entry.position;
        if (job.loggedCursor !== job.cursor) {
          ctx.logger?.log(`[Excavation] 固定目标 slice=${entry.slice + 1}/${job.slices} row=${entry.row + 1} order=${job.cursor + 1}/${job.order.length} position=${target.x},${target.y},${target.z}`);
          job.loggedCursor = job.cursor;
        }
        if (!targetHistory.length || key(targetHistory.at(-1).position) !== key(target)) {
          targetHistory.push({ position: plainPosition(target), slice: entry.slice + 1, order: job.cursor + 1 });
        }
        // 当前片清完后进入它的底层空通道，再开始后一片，不越片抢挖更近的矿石。
        if (entry.slice > job.preparedSlice) {
          if (!job.staging || job.staging.slice !== entry.slice) {
            const p = { y: a.bounds.min.y };
            p[job.depthAxis] = job.depthStart + (entry.slice - 1) * job.depthSign;
            p[job.widthAxis] = clamp(Math.floor(ctx.bot.entity.position[job.widthAxis]), a.bounds.min[job.widthAxis], a.bounds.max[job.widthAxis]);
            job.staging = { slice: entry.slice, position: vector(p) };
          }
          if (!await advance(job.staging.position)) continue;
          job.preparedSlice = entry.slice;
          job.staging = null;
        }
        allowed(ctx, target);
        const own = ctx.bot.entity.position.floored();
        const nearLower = Math.max(Math.abs(own.x - target.x), Math.abs(own.z - target.z)) <= 1 && target.y < own.y;
        if (!nearLower && distance(ctx.bot.entity.position.offset(0, 1.5, 0), target.offset(0.5, 0.5, 0.5)) <= 4.5 &&
            sees(ctx.bot, q => ctx.bot.blockAt(q), ctx.bot.entity.position, target)) {
          await clear(ctx, target, deps.digBlock, false, dug, a.tool_name, beforeDig, rememberAir);
          job.cursor++;
          continue;
        }
        const goal = target.offset(0, 1, 0);
        if (own.x === goal.x && own.z === goal.z && own.y === goal.y) { await act({ direction: 'down' }); continue; }
        if (!await advance(goal)) continue;
        throw new ToolError('NO_PROGRESS', '未找到本批下一步动作。');
      }
      checkCleared(); // 包含恰好达到max_blocks时的最后一次世界变化。
    }
  } catch (e) {
    ctx.check();
    if (!(e instanceof ToolError)) throw e;
    error = { code: e.code, message: e.message };
  }
  const remaining = scan();
  const uncertain = error?.code === 'DIG_UNCONFIRMED' || error?.code === 'UNCONFIRMED_RESULT';
  job.uncertain ||= uncertain;
  while (job.cursor < job.order.length && AIR.has(read(ctx, job.order[job.cursor].position).name)) job.cursor++;
  ctx.logger?.log(`[Excavation] 本批结束 dug=${dug.length} placed=${placed.length} remaining=${remaining.length} error=${error?.code ?? 'none'}`);
  return state(uncertain ? 'uncertain' : 'completed', {
    bounds: a.bounds, done: remaining.length === 0, remaining: remaining.length, steps,
    phase: a.phase ?? 'legacy', entryReached, entryPosition: entryTarget ? plainPosition(entryTarget) : null,
    dugBlocks: dug, placedBlocks: placed, position: plainPosition(ctx.bot.entity.position), error,
    // completed仅表示本批调用结算；done才代表指定区域已清空。
    completion_scope: 'excavation_batch', pickupVerified: false,
    sequence: { pattern: 'front_slice_serpentine', entrySide: job.entrySide, widthStart: job.widthStart,
      cursor: job.cursor, total: job.order.length, slices: job.slices,
      nextTarget: job.cursor < job.order.length ? plainPosition(job.order[job.cursor].position) : null },
    targetHistory,
  });
}

// 在副作用发生前执行预算，不用挖完后的统计代替权限控制。
function budgetChecks(a, dug, placed) {
  ensure(a.target_block || a.max_target_blocks === undefined, 'INVALID_ARGUMENT', '矿石预算需要target_block。');
  return {
    beforeDig(p, b) {
      const target = a.target_block && b.name === a.target_block;
      ensure(!target || !a.bounds || inside(p, a.bounds), 'ORE_OUTSIDE_IDENTIFIED_REGION', '不挖已识别区域外的同类矿石。');
      const used = dug.filter(e => target ? e.name === a.target_block : !a.target_block || e.name !== a.target_block).length;
      const limit = target ? a.max_target_blocks : a.max_clear_blocks;
      ensure(limit === undefined || used < limit, target ? 'TARGET_BLOCK_LIMIT' : 'CLEAR_BLOCK_LIMIT', '本项挖掘预算已用尽。');
    },
    beforePlace() { ensure(a.max_place_blocks === undefined || placed.length < a.max_place_blocks,
      'PLACE_BLOCK_LIMIT', '本项垫块预算已用尽。'); },
  };
}

const budgetSchema = {
  target_block: describe(text, '可选，区分矿石与通道预算的目标方块名称。'),
  max_target_blocks: describe(number(0, 32, true), '本次调用最多挖几块target_block；须同时提供target_block。'),
  max_clear_blocks: describe(number(0, 64, true), '本次调用最多挖几块非目标方块，含区域内填充和区域外通道。0禁止清障。'),
  max_place_blocks: describe(number(0, 16, true), '本次调用最多新增垫块数，0禁止放置。'),
};

module.exports = function registerExcavation(registry, deps) {
  // 仅保存有界作业顺序，不新建执行队列。停止/生命周期撤销后的generation禁止复用旧顺序。
  const jobs = new Map();
  function jobFor(ctx, a) {
    checkedBounds(a.bounds);
    ensure(points(a.bounds).every(p => distance(ctx.bot.entity.position, p) <= 24), 'OUT_OF_RANGE', '区域须全部位于当前24格范围内。');
    const epoch = registry.getState().generation, dimension = ctx.bot.game?.dimension;
    const now = Date.now();
    for (const [id, job] of jobs) if (job.epoch !== epoch || now - job.updatedAt > 600000) jobs.delete(id);
    const id = JSON.stringify([ctx.username.toLowerCase(), dimension,
      ...['min', 'max'].flatMap(end => ['x', 'y', 'z'].map(axis => a.bounds[end][axis]))]);
    let job = jobs.get(id);
    ensure(!job || !a.entry_side || a.entry_side === 'auto' || a.entry_side === job.entrySide,
      'ENTRY_SIDE_CONFLICT', '同一区域作业已固定进入面；先停止再改变方向。');
    if (!job) {
      if (jobs.size >= 32) jobs.delete(jobs.keys().next().value);
      job = { ...createSliceOrder(a.bounds, ctx.bot.entity.position, a.entry_side ?? 'auto'), epoch,
        cursor: 0, preparedSlice: 0, staging: null, uncertain: false, loggedCursor: -1 };
      jobs.set(id, job);
    }
    job.updatedAt = now;
    return job;
  }
  registry.register({ name: 'inspect_excavation_region', description: '从指定同类方块种子逐层检查包围盒外壳（含26邻接）并扩张，读取已加载埋藏方块。返回bounds、目标数、体积和complete；complete=false不能当整脉已识别。只读，不挖掘。', mutates: false,
    parameters: object({ bounds: describe(boundsSchema, '可选，只读复查固定区域；不能与position/radius/max_volume混用。'),
      position: describe(position, '已知种子方块的整数世界坐标。'),
      block_name: describe(text, '扩张包围盒时匹配的真实方块名称。'),
      radius: describe(number(1, 8, true), '相对种子的各轴最大距离，默认8格。'),
      max_volume: describe(number(1, 512, true), '允许识别的最大包围盒体积，默认256格。') }, []), execute: inspectRegion });
  registry.register({ name: 'terrain_step', description: '清障并准确推进一格，结束后恢复执行前的水平朝向及俯仰角。支持方向east/west/north/south/up/down。水平mode默认auto，根据target_y选择平移/升降；up清头顶后跳搭，需要scaffold_block。down专门允许挖脚下并落下一格，普通mine_block规则不变。返回实际位置及挖/放记录。',
    parameters: object({ direction: describe({ type: 'string', enum: [...Object.keys(OFFSETS), 'up', 'down'] }, '单步方向，up跳搭，down挖脚下下降。'),
      mode: describe({ type: 'string', enum: ['auto', 'flat', 'ascend', 'descend'] }, '默认auto：前方头/脚两格都是空气时先向前走，一格深槽可自然下落；其它情况参考target_y升降。flat明确保持高度。'),
      target_y: describe(number(-2048, 2047, true), 'auto模式参考的最终脚部高度。'),
      prospect_from: describe(position, '可选，矿物探采的原脚部格。平走或斜下复核天然岩土和两项挖掘预算，回程斜上只允许零预算。'),
      scaffold_block: describe(text, '跳搭使用的垫块，默认cobblestone。'), tool_name: describe(text, '可选的背包挖掘工具名称。'),
      ...budgetSchema,
      place_delay_ms: describe(number(300, 500, true), '跳搭延迟300～500毫秒，默认300。') }, ['direction']),
    timeoutMs: 20000, execute: (ctx, a) => {
      const dug = [], placed = [];
      return terrainStep(ctx, a, { ...deps, ...budgetChecks(a, dug, placed), record: { dug, placed } });
    } });
  registry.register({ name: 'excavate_region_batch', description: '明确授权挖空小长方体的一批动作：首次固定靠近Bot的进入面，从前向后逐片、片内自上而下蛇形挖掘，接近中锁定目标，同玩家同区域后续批次续接队列。片清空后进入其空通道再处理下一片。entry_side可显式指定；axis_order只控制接近路线。最多512格；返回sequence/targetHistory及done/remaining/error。completed只表示本批结算，未自动拾取。',
    parameters: object({ bounds: describe(boundsSchema, '明确授权的长方体，min和max均为包含端点的整数坐标，最多512格。'),
      phase: describe({ type: 'string', enum: ['enter', 'excavate'] }, 'enter先逐格清障并进入entry_position，不挖区域队列；excavate要求Bot已在盒内。省略保持旧直接挖掘接口。'),
      entry_position: describe(position, 'phase=enter必填，包围盒内的准确脚部方块坐标；到达时居中、站稳。'),
      max_blocks: describe(number(1, 16, true), '本批实际挖掘数量上限，包含通道，默认8。'),
      max_steps: describe(number(1, 32, true), '本批逐格推进次数上限，默认24。'),
      axis_order: describe({ type: 'string', enum: ['xz', 'zx'] }, '水平直角路线优先轴，默认xz。'),
      entry_side: describe({ type: 'string', enum: ['auto', ...SIDES] }, '首次作业进入面，默认auto取最近水平外侧面。north从小Z向大Z，south反向，west从小X向大X，east反向；后续批次保持不变。'),
      scaffold_block: describe(text, '需要升高时使用的垫块，默认cobblestone。'), tool_name: describe(text, '可选的背包挖掘工具名称。'),
      ...budgetSchema,
      place_delay_ms: describe(number(300, 500, true), '跳搭延迟300～500毫秒，默认300。') }, ['bounds']),
    // 保持小批操作，避免一次挖完整区域占用HTTP请求几分钟。
    timeoutMs: 20000, execute: (ctx, a) => batch(ctx, a, deps, jobFor(ctx, a)) });
};

module.exports.inspectRegion = inspectRegion;
module.exports.terrainStep = terrainStep;
