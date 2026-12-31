const { Vec3 } = require('vec3');
const POSITION_TOLERANCE = 0.2;

// 逐格动作仍由现有移动控制器驱动。物理帧只推进一个在途动作，不另建寻路器。
function createTerrainMotion(bot) {
  let active = null;
  const release = () => {
    for (const key of ['forward', 'back', 'left', 'right', 'jump', 'sprint', 'sneak']) bot.setControlState(key, false);
    if ('jumpQueued' in bot) bot.jumpQueued = false;
  };
  function finish(ok, status, message) {
    const job = active;
    if (!job) return;
    active = null;
    clearTimeout(job.timer);
    clearTimeout(job.placeTimer);
    job.signal?.removeEventListener('abort', job.abort);
    try { release(); } catch { ok = false; status = 'failed'; }
    const result = { ok, status, message, position: bot.entity?.position?.clone(), target: job.target.clone(),
      onGround: bot.entity?.onGround === true, placed: job.placed === true };
    // 取消可以立即释放按键，但官方放置API仍可能在等待服务器回执；待其结算才释放工具锁。
    if (job.placePromise) job.placePromise.then(() => job.resolve(result), () => job.resolve(result));
    else job.resolve(result);
  }
  function place(job) {
    if (active !== job || job.placing) return;
    const p = bot.entity.position;
    if (!job.airborne || p.y < job.target.y + 0.01 || bot.entity.onGround === true) {
      finish(false, 'jump_window_missed', '已错过跳搭放置窗口，请调整延迟。'); return;
    }
    job.placing = true;
    job.placePromise = Promise.resolve().then(() => { if (active === job) return job.place(); });
    job.placePromise.then(() => { if (active === job) job.placed = true; }, () => {
      if (active === job) finish(false, 'placement_failed', '放置未确认，请检查脚下实际方块。');
    });
  }
  function start(kind, target, options = {}) {
    if (active) return Promise.resolve({ ok: false, status: 'busy', message: '正在执行逐格移动。' });
    if (options.signal?.aborted) return Promise.resolve({ ok: false, status: 'cancelled', message: '动作已取消。' });
    return new Promise(resolve => {
      const job = { kind, target, ...options, resolve, issued: false, airborne: false, placed: false, placing: false };
      active = job;
      job.abort = () => { if (active === job) finish(false, 'cancelled', '逐格动作已取消。'); };
      job.signal?.addEventListener('abort', job.abort, { once: true });
      job.timer = setTimeout(() => { if (active === job) finish(false, 'timeout', '未在时限内确认实际站位。'); }, options.timeoutMs ?? 5000);
    });
  }
  function tick() {
    const job = active;
    if (!job) return;
    try {
      const p = bot.entity.position;
      if (job.kind === 'pillar') {
        if (!job.issued) {
          if (bot.entity.onGround !== true) return;
          release();
          bot.setControlState('jump', true);
          job.issued = true;
          job.startedAt = performance.now();
          // 独立计时避免物理帧恰好晚到50ms而错过窗口；tick同样可触发，placing保证只发一次。
          job.placeTimer = setTimeout(() => place(job), job.delayMs);
          return;
        }
        bot.setControlState('jump', false);
        if (p.y > job.target.y - 0.95 && bot.entity.onGround === false) job.airborne = true;
        if (!job.placing && performance.now() - job.startedAt >= job.delayMs) {
          place(job);
        }
        if (job.placed && bot.entity.onGround === true && Math.abs(p.y - job.target.y) < 0.15) finish(true, 'arrived', '跳搭并落地已确认。');
        return;
      }
      const dx = job.target.x - p.x, dz = job.target.z - p.z;
      const horizontal = Math.hypot(dx, dz);
      const speed = Math.hypot(bot.entity.velocity?.x ?? 0, bot.entity.velocity?.z ?? 0);
      // 留出松开按键后的滑行余量，避免在容差边缘过早结算，下一帧又漂出去。
      if (horizontal + 3 * speed <= POSITION_TOLERANCE && Math.abs(p.y - job.target.y) < 0.15 &&
          bot.entity.onGround === true && speed <= 0.04) {
        finish(true, 'arrived', '逐格站位已确认。'); return;
      }
      if (!job.issued) {
        release();
        job.issued = true;
        // 下降时先让重力落地，随后与普通移动共用居中控制。
        if (job.kind !== 'drop') {
          const yaw = Math.atan2(-dx, -dz);
          job.turning = true;
          Promise.resolve(bot.look(yaw, 0, true)).then(() => { job.turning = false; }, () => {
            if (active === job) finish(false, 'failed', '转向失败。');
          });
        }
      }
      if (job.kind === 'drop' && bot.entity.onGround !== true) {
        bot.setControlState('forward', false); bot.setControlState('jump', false);
        return;
      }
      if (job.turning) return;
      // 上一格顶低，先走到台阶的立面再跳。贴边时棱面坐标的浮点误差会让
      // 本地物理提前穿进台阶，触发服务端位置纠正。脚越过台阶后再向前。
      const ascend = job.kind === 'ascend';
      const jump = ascend && !job.jumped && bot.entity.onGround === true &&
        Math.max(Math.abs(dx), Math.abs(dz)) <= 0.5 + (bot.entity.width ?? 0.6) / 2 + 1e-6 &&
        horizontal > POSITION_TOLERANCE;
      const rising = ascend && (jump || job.jumped) && p.y < job.target.y;
      // 进入0.2格容差后松开前进，靠自然阻力收敛；不用潜行减速。
      bot.setControlState('forward', !rising && horizontal > POSITION_TOLERANCE);
      const yaw = Math.atan2(-dx, -dz);
      if (horizontal > POSITION_TOLERANCE && !job.turning) {
        job.turning = true;
        Promise.resolve(bot.look(yaw, 0, true)).then(() => { job.turning = false; }, () => {
          if (active === job) finish(false, 'failed', '转向失败。');
        });
      }
      bot.setControlState('jump', jump);
      if (jump) job.jumped = true;
    } catch { finish(false, 'failed', '逐格物理控制失败。'); }
  }
  return {
    tick, busy: () => active !== null,
    cancel: () => finish(false, 'cancelled', '逐格动作已取消。'),
    move: (target, options) => start(options.kind ?? 'walk', new Vec3(target.x, target.y, target.z), options),
    pillar: (target, options) => start('pillar', new Vec3(target.x, target.y, target.z), options),
  };
}

module.exports = { createTerrainMotion };
