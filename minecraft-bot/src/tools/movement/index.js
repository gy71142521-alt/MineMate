const { EventEmitter } = require('node:events');
const { pathfinder, Movements, goals: { GoalFollow, GoalNear } } = require('mineflayer-pathfinder');
const { DEFAULT_PATHFINDING } = require('../../config');
const { createMotionControls } = require('./controls');

const LIMITS = Object.freeze({
  followRange: 3,
  nearRange: 2,
  ...DEFAULT_PATHFINDING,
  navigationTimeout: 60000,
  stuckTimeout: 15000,
  checkInterval: 1000,
  worldBorder: 29999984
});

// Pathfinder 2.4 在实体地面先比较支撑块 Y，在水中则直接返回落脚格。
// 统一用实际脚部坐标限制一级下坡，避免正常楼梯下不去或落入较深的水。
class SafeMovements extends Movements {
  getBlock(...args) {
    const block = super.getBlock(...args);
    if (this.cacti && block.name === 'cactus') this.cacti.add(block.position);
    return block;
  }

  getNeighbors(node) {
    // 复用本次寻路扩展已经读到的方块。仅仅不踩仙人掌仍会在斜穿时擦伤。
    this.cacti = new Set();
    try {
      const moves = super.getNeighbors(node);
      if (!this.cacti.size) return moves;
      for (const move of moves) {
        for (const p of this.cacti) {
          if (p.y >= move.y - 1 && p.y <= move.y + 1 &&
              Math.abs(p.x - move.x) + Math.abs(p.z - move.z) <= 1) {
            move.cost += 8;
            break;
          }
        }
      }
      return moves;
    } finally {
      this.cacti = null;
    }
  }

  setCanopyDescent(enabled, scouting = false) {
    this.maxDropDown = enabled ? 4 : scouting ? 3 : 2;
    this.canopyDescent = enabled;
    this.scouting = scouting;
  }

  getLandingBlock(node, direction) {
    const landing = super.getLandingBlock(node, direction);
    if (!landing || node.y - landing.position.y <= 1) return landing;
    if (landing.liquid || !landing.safe || node.y - landing.position.y > 3) return null;
    const from = this.getBlock(node, 0, -1, 0);
    const ground = this.getBlock(landing.position, 0, -1, 0);
    const terrain = /^(?:grass_block|dirt|coarse_dirt|rooted_dirt|podzol|stone|andesite|diorite|granite|snow_block)$/;
    const slope = this.scouting && node.y - landing.position.y === 2 && terrain.test(from.name) && terrain.test(ground.name);
    const canopy = this.canopyDescent && from.name?.endsWith('_leaves') &&
      /^(?:grass_block|dirt|coarse_dirt|rooted_dirt|podzol|stone|\w+_leaves)$/.test(ground.name);
    if (!slope && !canopy) return null;
    if (!ground.shapes?.some(s => s.length === 6 && s.every((v, i) => v === (i < 3 ? 0 : 1)))) return null;
    for (let y = landing.position.y; y <= node.y; y++) {
      const b = this.getBlock(node, direction.x, y - node.y, direction.z);
      const snow = slope && y === landing.position.y && b.name === 'snow' && b.shapes?.length === 0;
      if (!b.safe || b.liquid || !(snow || ['air', 'cave_air', 'short_grass', 'tall_grass'].includes(b.name))) return null;
    }
    return landing;
  }
}

function createSafeMovements(bot) {
  const movements = new SafeMovements(bot);
  movements.canDig = false;
  movements.scafoldingBlocks = [];
  movements.allow1by1towers = false;
  movements.exclusionAreasPlace.push(() => Infinity);
  movements.allowParkour = false;
  // Pathfinder 把完整碰撞体默认视为可落脚的平台。
  for (const name of ['cactus', 'magma_block', 'campfire', 'soul_campfire', 'powder_snow']) {
    const id = bot.registry.blocksByName[name]?.id;
    if (id !== undefined) {
      movements.fences.add(id);
      movements.blocksToAvoid.add(id);
    }
  }
  movements.allowFreeMotion = false;
  movements.canOpenDoors = false;
  movements.setCanopyDescent(false);
  movements.infiniteLiquidDropdownDistance = false;
  return movements;
}

const validPosition = (p) => [p?.x, p?.y, p?.z].every(Number.isFinite);
const distance = (a, b) => Math.hypot(a.x - b.x, a.y - b.y, a.z - b.z);
const sameName = (a, b) => a.toLowerCase() === b.toLowerCase();
let nextTaskId = 0;

// Pathfinder 2.4 在返回 partial 路径时会把仍在 A* 队列中的节点
// 原地转换到方块中心。精确站位比较水平脚部格，垂直高度仍需相等。
class FootGoal extends GoalNear {
  isEnd(node) {
    if (this.rangeSq !== 0) return super.isEnd(node);
    return Math.floor(node.x) === this.x && node.y === this.y && Math.floor(node.z) === this.z;
  }
}

// 所有移动工具复用同一实例；同步返回执行结果，异步结果通过 result 事件通知。
function createMovementController(bot, { ownerUsername = '', pathfinding = {}, logger = console } = {}) {
  const controller = new EventEmitter();
  const options = { ...DEFAULT_PATHFINDING, ...pathfinding };
  let task = null;
  let ready = false;
  let disposed = false;
  const history = new Map();

  function remember(current, status, message = null) {
    history.set(current.taskId, { taskId: current.taskId, type: current.type, username: current.username,
      target: current.target ? { ...current.target } : null, status, message,
      startedAt: current.startedAt, updatedAt: Date.now() });
    while (history.size > 128) history.delete(history.keys().next().value);
  }

  function result(ok, status, message, username, taskId = null) {
    return { ok, status, message, username, taskId };
  }

  function isCurrent(current) {
    return !disposed && current != null && task?.taskId === current.taskId;
  }

  function releaseControls() {
    let ok = true;
    try {
      if (bot.pathfinder) bot.pathfinder.setGoal(null);
    } catch {
      ok = false;
      logger.error('[Movement] 清除寻路目标失败。');
    }
    try {
      // 连接尚未完成时，Mineflayer 的物理插件可能还未注入。
      try {
        if (typeof bot.clearControlStates === 'function') bot.clearControlStates();
      } finally {
        // 4.39.0 的 clearControlStates 不清理起跳队列；取消目标时一并取消尚未发生的起跳。
        if ('jumpQueued' in bot) bot.jumpQueued = false;
      }
    } catch {
      ok = false;
      logger.error('[Movement] 释放移动控制失败。');
    }
    return ok;
  }

  function forgetTask() {
    const previous = task;
    // 必须先清除任务再触发插件事件，避免同步的 goal_updated 误判任务。
    task = null;
    if (previous) {
      if (previous.canopyDescent || previous.scouting) bot.pathfinder?.movements?.setCanopyDescent?.(false);
      clearInterval(previous.timer);
      remember(previous, 'cancelled', '移动任务已取消或被替换。');
    }
    return previous;
  }

  function cancel(preserveModes = false) {
    forgetTask();
    let ok = true;
    try { controls.reset(preserveModes); }
    catch { ok = false; logger.error('[Movement] 清理移动模式失败。'); }
    const released = releaseControls();
    try { controls.configure(); if (preserveModes && released && ok) controls.applyModes(); }
    catch { ok = false; logger.error('[Movement] 恢复寻路速度配置失败。'); }
    if (!released || !ok) {
      // 清理失败不能恢复持续模式；尽最大可能释放剩余按键。
      try { controls.reset(); controls.configure(); bot.clearControlStates?.(); }
      catch { logger.error('[Movement] 移动控制未能完全释放，请检查 Bot 状态。'); }
    }
    return released && ok;
  }

  function finish(current, ok, status, message) {
    if (!isCurrent(current)) return;
    if (!cancel(ok)) {
      ok = false;
      status = 'failed';
      message = '移动任务已结束，但清理寻路控制失败，请检查终端日志。';
    }
    logger.log(`[Movement] ${message}`);
    remember(current, status, message);
    controller.emit('result', result(ok, status, message, current.username, current.taskId));
  }

  function finishAfterEvent(current, ok, status, message) {
    // 插件在 path_update / goal_reached 发出后仍会更新路径，避免重入收尾被覆盖。
    queueMicrotask(() => finish(current, ok, status, message));
  }

  function checkAccess(username, needsReady = true) {
    if (typeof username !== 'string' || !username) {
      return result(false, 'invalid', '缺少移动指令发送者。', username);
    }
    if (ownerUsername && !sameName(username, ownerUsername)) {
      return result(false, 'forbidden', '只有配置的主人可以控制移动。', username);
    }
    if (disposed || (needsReady && (!ready || !validPosition(bot.entity?.position)))) {
      return result(false, 'not_ready', '移动系统尚未就绪，请等待 Bot 进入世界。', username);
    }
    return null;
  }

  function watch(current) {
    if (!isCurrent(current)) return;
    const position = bot.entity?.position;
    if (!validPosition(position)) {
      finish(current, false, 'failed', '无法读取 Bot 位置，已停止移动。');
      return;
    }
    const now = Date.now();
    if (current.type === 'follow') {
      const entity = bot.players?.[current.username]?.entity;
      if (entity !== current.entity || !validPosition(entity?.position)) {
        finish(current, false, 'lost_target', '跟随的玩家实体已不可见，已停止移动。');
        return;
      }
      const gap = distance(position, entity.position);
      if (gap > options.maxDistance) {
        finish(current, false, 'out_of_range', `玩家超出本次跟随范围（${options.maxDistance} 格），已停止移动。`);
        return;
      }
      // 动态跟随在目标附近等待是正常状态，不应误判为卡住。
      if (gap <= LIMITS.followRange + 1) current.lastProgressAt = now;
    }
    // 跟随没有总时限；60 秒只限制单次坐标导航。
    if (current.type === 'goto' && now - current.startedAt >= LIMITS.navigationTimeout) {
      finish(current, false, 'timeout', '前往坐标超过 60 秒，已停止；目标可能过远或无法到达。');
      return;
    }
    if (distance(position, current.checkpoint) >= 0.5) {
      current.checkpoint = { x: position.x, y: position.y, z: position.z };
      current.lastProgressAt = now;
    }
    if (now - current.lastProgressAt >= LIMITS.stuckTimeout) {
      finish(current, false, 'stuck', '连续 15 秒没有移动进展，已停止；请检查障碍或未加载的区块。');
    }
  }

  function start(username, type, goal, extra, message) {
    if (!cancel(true)) return result(false, 'failed', '无法取消原移动目标，请检查终端日志。', username);
    const current = {
      taskId: ++nextTaskId,
      username, type, goal, ...extra,
      startedAt: Date.now(), lastProgressAt: Date.now(),
      checkpoint: { x: bot.entity.position.x, y: bot.entity.position.y, z: bot.entity.position.z }
    };
    task = current;
    if (current.type === 'goto' && goal.rangeSq === 0) current.startDistance = distance(current.target, current.checkpoint);
    remember(current, 'running');
    try {
      if (current.canopyDescent || current.scouting) bot.pathfinder.movements.setCanopyDescent(current.canopyDescent, current.scouting);
      bot.pathfinder.setGoal(goal, type === 'follow');
      controls.applyModes();
      current.timer = setInterval(() => watch(current), LIMITS.checkInterval);
      current.timer.unref();
      logger.log(`[Movement] ${message}`);
      return result(true, type, message, username, current.taskId);
    } catch {
      cancel();
      remember(current, 'failed', '设置移动目标失败。');
      logger.error('[Movement] 设置移动目标失败。');
      return result(false, 'failed', '设置移动目标失败，已取消移动。', username);
    }
  }

  function follow(username) {
    const denied = checkAccess(username);
    if (denied) return denied;
    const entity = bot.players?.[username]?.entity;
    if (!validPosition(entity?.position)) {
      return result(false, 'missing_player', '看不到你的游戏实体，请靠近 Bot 并确认处于同一维度。', username);
    }
    if (distance(bot.entity.position, entity.position) > options.maxDistance) {
      return result(false, 'out_of_range', `玩家超出本次跟随范围（${options.maxDistance} 格），请先靠近 Bot。`, username);
    }
    return start(username, 'follow', new GoalFollow(entity, LIMITS.followRange), { entity }, "好，我跟着你。");
  }

  function goTo(username, x, y, z, navigation = {}) {
    const denied = checkAccess(username);
    if (denied) return denied;
    if (![x, y, z].every(Number.isFinite)) {
      return result(false, 'invalid', '坐标必须是三个有效数字，例如：前往 100 65 200。', username);
    }
    const arrivalRange = navigation?.arrivalRange ?? LIMITS.nearRange;
    if (!Number.isFinite(arrivalRange) || arrivalRange < 0 || arrivalRange > LIMITS.nearRange) {
      return result(false, 'invalid', '到达半径须为 0～2 格；0 表示进入指定脚部方块。', username);
    }
    const target = { x: Math.floor(x), y: Math.floor(y), z: Math.floor(z) };
    const minY = bot.game?.minY;
    const height = bot.game?.height;
    if (!Number.isFinite(minY) || !Number.isFinite(height) || height < 2) {
      return result(false, 'not_ready', '当前维度高度尚未就绪，请稍后再试。', username);
    }
    // 为脚部与头部保留两格空间，兼容旧版世界和不同维度的高度。
    const maxY = minY + height - 2;
    if (Math.abs(target.x) > LIMITS.worldBorder || Math.abs(target.z) > LIMITS.worldBorder || target.y < minY || target.y > maxY) {
      return result(false, 'out_of_range', `坐标超出范围：X/Z 须在 ±${LIMITS.worldBorder} 内，脚部 Y 须在 ${minY}–${maxY} 内。`, username);
    }
    if (distance(bot.entity.position, target) > options.maxDistance) {
      return result(false, 'out_of_range', `目标超出本次导航范围（${options.maxDistance} 格），请缩短距离或调整 PATHFINDER_MAX_DISTANCE。`, username);
    }
    const canopyDescent = navigation.canopyDescent === true && target.y < bot.entity.position.y &&
      bot.blockAt(bot.entity.position.floored().offset(0, -1, 0))?.name.endsWith('_leaves');
    const scouting = navigation.dryWaypoint === true && arrivalRange === 0;
    return start(username, 'goto', new FootGoal(target.x, target.y, target.z, arrivalRange), { target, canopyDescent, scouting }, "好，我过去。");
  }

  function stop(username) {
    const denied = checkAccess(username, false);
    if (denied) return denied;
    const taskId = task?.taskId ?? null;
    const ok = cancel();
    logger.log('[Movement] 已取消当前移动任务');
    return result(ok, ok ? 'stopped' : 'failed', ok ? '已停止移动' : '停止移动时发生错误，请检查终端日志。', username, taskId);
  }

  function setMode(username, name, enabled) {
    const denied = checkAccess(username);
    if (denied) return denied;
    if (typeof enabled !== 'boolean') return result(false, 'invalid', '移动模式 enabled 必须为布尔值。', username);
    const motion = controls.setMode(name, enabled);
    return { ...result(!!motion, motion ? 'mode_changed' : 'failed', motion ? '移动模式已更新。' : '移动模式设置失败。', username), motion };
  }

  function initialize() {
    if (disposed) return;
    ready = false;
    if (!cancel()) return;
    try {
      bot.pathfinder.setMovements(createSafeMovements(bot));
      controls.configure();
      bot.pathfinder.thinkTimeout = options.thinkTimeout;
      bot.pathfinder.searchRadius = options.searchRadius;
      ready = true;
      logger.log('[Movement] 寻路已就绪：禁止挖掘、放置方块和搭柱');
    } catch {
      logger.error('[Movement] 寻路初始化失败，移动指令已禁用；请检查游戏版本兼容性。');
    }
  }

  function onPathUpdate(update) {
    if (!task || bot.pathfinder.goal !== task.goal) return;
    // 发布版搜索结果的 context.goal 标识原搜索目标；迟到的旧搜索结果不能绑定到新任务。
    if (update.context?.goal && update.context.goal !== task.goal) return;
    if (update.status === 'noPath') {
      finishAfterEvent(task, false, 'no_path', '在本次搜索范围内未找到安全可达路径，已停止移动；可调整搜索范围，不会挖掘或搭路。');
    } else if (update.status === 'timeout') {
      finishAfterEvent(task, false, 'timeout', `路径计算超过 ${options.thinkTimeout} 毫秒，已停止；本次搜索超时不代表目标一定不可达。`);
    }
    // partial 是分片计算的正常状态，不能当作失败，也不能延长任务总时限。
  }

  function onGoalReached(goal) {
    if (!task || task.type !== 'goto' || task.goal !== goal) return;
    const { x, y, z } = task.target;
    finishAfterEvent(task, true, 'arrived', "到了。");
  }

  function onGoalUpdated(goal) {
    if (!task || task.goal === goal) return;
    const previous = forgetTask();
    try { controls.reset(); bot.clearControlStates(); controls.configure(); }
    catch { logger.error('[Movement] 外部目标替换后清理移动模式失败。'); }
    logger.log('[Movement] 原移动目标已被其他操作替换');
    controller.emit('result', result(false, 'cancelled', '原移动目标已被其他操作替换。', previous.username, previous.taskId));
  }

  function onPathReset(reason) {
    // Pathfinder 在 stuck 后会自行清理按键，并在下一物理帧从当前位置重算。
    // 仅限探路或已走到精确站位最后两格，不另发导航或续期原任务。
    if (reason === 'stuck' && task?.startDistance != null && !task.replanned &&
        bot.pathfinder.goal === task.goal && validPosition(bot.entity?.position)) {
      const remaining = distance(task.target, bot.entity.position);
      if ((task.scouting || remaining <= 2) && task.startDistance - remaining >= 2) {
        task.replanned = true;
        logger.log(`[Movement] 行进受阻，从当前站位重算一次 task=${task.taskId}`);
        return;
      }
    }
    if (task && ['stuck', 'dig_error', 'place_error', 'no_scaffolding_blocks'].includes(reason)) {
      finishAfterEvent(task, false, 'failed', '寻路执行受阻，已停止；请检查地形后重新发出指令。');
    }
  }

  function onEntityGone(entity) {
    if (task?.type === 'follow' && task.entity === entity) {
      finishAfterEvent(task, false, 'lost_target', '跟随的玩家实体已不可见，已停止移动。');
    }
  }

  function onPlayerLeft(player) {
    if (task?.type === 'follow' && sameName(task.username, player.username)) {
      finishAfterEvent(task, false, 'lost_target', '跟随的玩家已离开游戏，已停止移动。');
    }
  }

  function pause() {
    ready = false;
    cancel();
  }

  const listeners = {
    spawn: initialize, death: pause, respawn: pause,
    path_update: onPathUpdate, goal_reached: onGoalReached,
    goal_updated: onGoalUpdated, path_reset: onPathReset,
    entityGone: onEntityGone, playerLeft: onPlayerLeft,
    kicked: dispose, end: dispose
  };

  function dispose() {
    if (disposed) return;
    disposed = true;
    ready = false;
    cancel();
    controls.dispose();
    for (const [event, handler] of Object.entries(listeners)) bot.removeListener(event, handler);
    controller.removeAllListeners();
  }

  Object.assign(controller, {
    follow, goTo, stop, dispose,
    setSprint: (username, enabled) => setMode(username, 'sprint', enabled),
    setSneak: (username, enabled) => setMode(username, 'sneak', enabled),
    jump: (username, { signal } = {}) => {
      const denied = checkAccess(username);
      return denied ? Promise.resolve(denied) : controls.startJump(username, signal);
    },
    terrainMove: (username, target, options = {}) => {
      const denied = checkAccess(username);
      if (denied || task || controls.state().jumping) return Promise.resolve(denied ?? result(false, 'busy', '请先停止当前移动。', username));
      return controls.terrain.move(target, options);
    },
    jumpPlace: (username, target, options = {}) => {
      const denied = checkAccess(username);
      if (denied || task || controls.state().jumping) return Promise.resolve(denied ?? result(false, 'busy', '请先停止当前移动。', username));
      return controls.terrain.pillar(target, options);
    },
    getMotionState: () => controls.state(),
    // 查询副本；停止后仍保留终态，不把 idle 误认为成功到达。
    getTask: (taskId) => history.has(taskId) ? structuredClone(history.get(taskId)) : null,
    getState: () => ({ type: task?.type ?? 'idle', username: task?.username ?? null, taskId: task?.taskId ?? null })
  });
  bot.loadPlugin(pathfinder);
  const controls = createMotionControls(bot, {
    isReady: () => ready && !disposed && validPosition(bot.entity?.position), logger,
    fail: (message) => { if (task) finish(task, false, 'failed', message); else cancel(); }
  });
  for (const [event, handler] of Object.entries(listeners)) bot.on(event, handler);
  return controller;
}

module.exports = { createMovementController, createSafeMovements, LIMITS };
