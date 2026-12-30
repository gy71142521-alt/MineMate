const DEFAULT_AGENT = Object.freeze({
  enabled: true, url: 'http://127.0.0.1:8000', timeout: 150000,
  maxConcurrent: 2, requestsPerMinute: 20, playerCooldown: 3000
});
const INTENTS = new Set(['conversation', 'query_status', 'follow', 'goto', 'stop', 'unsupported', 'clarification']);

// 仅用于在没有自然语言请求时也探测后台接收 Skill；最终有效性由 Python 窗口判定。
function isReceiptFinish(text) {
  return typeof text === 'string' && new Set(['结束', '结束了', '结束接收', '结束等待', '停止接收', '不用等了', '不等了',
    '好了', '好啦', '丢完了', '我丢完了', '扔完了', '给完了', '放完了', '放好了', '就这些', '就这些了']).has(text.replace(/[\s\u200b-\u200f\u2060-\u206f\ufeff。！!，,.？?]/gu, ''));
}

function validIntent(data) {
  if (!data || !INTENTS.has(data.intent) || typeof data.reply !== 'string' || !data.reply.trim() || data.reply.length > 500) return false;
  if (Object.keys(data).some((key) => !['intent', 'arguments', 'reply'].includes(key))) return false;
  const args = data.arguments;
  if (!args || typeof args !== 'object' || Array.isArray(args)) return false;
  if (data.intent !== 'goto') return Object.keys(args).length === 0;
  return Object.keys(args).length === 3 && ['x', 'y', 'z'].every((key) => Number.isFinite(args[key])) &&
    Math.abs(args.x) <= 29999984 && Math.abs(args.z) <= 29999984 && args.y >= -2048 && args.y <= 2047;
}

function safeReply(reply) {
  const text = reply.replace(/[\u0000-\u001f\u007f§]/gu, ' ')
    .replace(/\bsk-[A-Za-z0-9_-]+/gu, '[已隐藏]').trim();
  // 前缀保证以 / 开头的模型文本也只会发送为普通聊天，不会变成游戏命令。
  return `MineMate：${text}`.slice(0, 240);
}

function messageBody(player, message, { generation }) {
  const body = { player, message };
  if (Number.isSafeInteger(generation) && generation >= 0) body.generation = generation;
  return JSON.stringify(body);
}

function progressReply(data) {
  if (!data || typeof data.enabled !== 'boolean' || typeof data.active !== 'boolean') throw new Error('invalid progress');
  if (!data.enabled) return '当前未启用任务运行时。';
  if (data.task === null) return '当前没有可查询的任务记录。';
  const task = data.task;
  const terminal = {
    completed: '最近的任务已完成', partial: '最近的任务只完成了一部分',
    waiting_player: '任务已暂停，等你补充材料或说明', paused: '任务已暂停',
    blocked: '任务受阻，等你进一步说明', failed: '最近的任务未完成', cancelled: '任务已取消'
  };
  if (!task || (!Object.hasOwn(terminal, task.status) && task.status !== 'running') ||
      !Number.isSafeInteger(task.verified_steps) || !Number.isSafeInteger(task.total_steps) ||
      task.verified_steps < 0 || task.total_steps < task.verified_steps || task.total_steps > 8) throw new Error('invalid progress');
  let reply;
  if (!data.active) {
    if (!terminal[task.status]) throw new Error('invalid terminal progress');
    reply = terminal[task.status];
  } else if (terminal[task.status]) {
    reply = `${terminal[task.status]}，正在收尾`;
  } else if (task.current_operation) {
    const op = task.current_operation;
    if (!['tool', 'skill'].includes(op.kind) || !/^[a-z][a-z0-9_]{0,63}$/.test(op.name)) throw new Error('invalid operation');
    reply = `正在执行${op.kind === 'skill' ? '技能' : '工具'} ${op.name}`;
  } else if (task.movement_pending === true) {
    reply = '正在等待移动任务结算';
  } else {
    const phases = { initializing: '正在读取游戏状态', planning: '正在规划任务',
      thinking: '正在确定下一步', verifying: '正在核对最终结果' };
    if (!phases[task.phase]) throw new Error('invalid phase');
    reply = phases[task.phase];
  }
  const hasSkillCounts = Object.hasOwn(task, 'verified_skill_steps') || Object.hasOwn(task, 'total_skill_steps');
  if (hasSkillCounts) {
    if (!Number.isSafeInteger(task.verified_skill_steps) || !Number.isSafeInteger(task.total_skill_steps) ||
        task.verified_skill_steps < 0 || task.total_skill_steps < task.verified_skill_steps ||
        task.total_skill_steps > task.total_steps || task.verified_skill_steps > task.verified_steps) throw new Error('invalid skill progress');
    if (task.total_skill_steps) reply += `；已核验 Skill 步骤 ${task.verified_skill_steps}/${task.total_skill_steps}`;
  } else if (task.verified_steps) {
    // Older Python versions do not distinguish Skill steps in the denominator.
    reply += `；已核验 Skill 步骤 ${task.verified_steps} 个`;
  }
  if (task.uncertain === true) reply += '；存在未确认的操作结果';
  return `${reply}。`;
}

function createAgentClient(config = {}, { fetchImpl = fetch, clock = Date.now, logger = console, progressTimeout = 3000 } = {}) {
  const options = { ...DEFAULT_AGENT, ...config };
  const controllers = new Set();
  const steerControllers = new Set();
  const progressControllers = new Set();
  const cancelled = new WeakSet();
  let disposed = false;
  let windowStart = clock();
  let count = 0;
  const players = new Map();
  let nextProgressAt = 0;

  async function progress(player) {
    if (disposed) return null;
    if (!options.enabled) return { reply: '任务进度服务未启用。' };
    if (!/^[A-Za-z0-9_]{3,16}$/.test(player)) return null;
    if (progressControllers.size || clock() < nextProgressAt) return null;
    nextProgressAt = clock() + 1000;
    const controller = new AbortController();
    controller.player = player.toLowerCase();
    progressControllers.add(controller);
    const timer = setTimeout(() => controller.abort(), progressTimeout);
    try {
      const response = await fetchImpl(`${options.url}/api/agent/runtime/${encodeURIComponent(player)}`, {
        method: 'GET', signal: controller.signal, redirect: 'error'
      });
      let size = 0;
      const chunks = [];
      for await (const chunk of response.body) {
        size += chunk.length;
        if (size > 16384) { controller.abort(); throw new Error('oversized progress'); }
        chunks.push(Buffer.from(chunk));
      }
      if (disposed || cancelled.has(controller)) return null;
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      if (!response.ok || body.success !== true || body.error !== null) throw new Error('invalid progress');
      return { reply: safeReply(progressReply(body.data)) };
    } catch {
      if (disposed || cancelled.has(controller)) return null;
      logger.error('[Agent] 任务进度查询失败。');
      return { reply: '暂时查不到任务进度，请检查 Python 服务；查询不会取消当前任务。' };
    } finally {
      clearTimeout(timer);
      progressControllers.delete(controller);
    }
  }

  async function message(player, text, context = {}) {
    if (disposed || !options.enabled) return null;
    if (typeof text !== 'string' || text.length > 500 || !text.trim()) return { reply: '消息长度须为 1–500 个字符。' };
    // 聊天层已过滤；此处作为传输边界再次拒绝，防止其他调用方误把 Minecraft 命令发给模型。
    if (text.trimStart().startsWith('/')) return null;
    if (!/^[A-Za-z0-9_]{3,16}$/.test(player)) return null;
    const now = clock();
    if (now - windowStart >= 60000) { windowStart = now; count = 0; }
    for (const [name, expiry] of players) if (expiry <= now) players.delete(name);
    const name = player.toLowerCase();
    // 无队列，拒绝过量请求且不逐条回复，防止刷屏放大。
    if (controllers.size >= options.maxConcurrent || count >= options.requestsPerMinute || players.has(name) || players.size >= 512) return null;
    players.set(name, now + options.playerCooldown);
    count += 1;
    const controller = new AbortController();
    controller.player = name;
    controllers.add(controller);
    const timer = setTimeout(() => controller.abort(), options.timeout);
    try {
      const response = await fetchImpl(`${options.url}/api/agent/message`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: messageBody(player, text, context), signal: controller.signal,
        redirect: 'error'
      });
      // 有界读取响应，超时同时覆盖响应体；不信任上游提供的错误文本。
      let size = 0;
      const chunks = [];
      for await (const chunk of response.body) {
        size += chunk.length;
        if (size > 16384) { controller.abort(); throw new Error('invalid response'); }
        chunks.push(Buffer.from(chunk));
      }
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      if (cancelled.has(controller)) return null;
      const resumeErrors = {
        RESUME_INSPECTION_REQUIRED: '上次有操作结果没确认，我暂时不能直接重做。请先核对背包和现场，再明确告诉我剩下要做什么。',
        RESUME_NOT_READY: '现在还读不到完整游戏状态，等我进入游戏后再说“继续”。',
        RESUME_WORLD_CHANGED: '所在维度已经变了，请重新说明接下来要做什么。',
        RESUME_NOT_ALLOWED: '原任务已结束或还需要你说明，请明确告诉我下一步。',
        RESUME_NOT_FOUND: '没有可续做的任务记录，请明确告诉我接下来做什么。',
        RESUME_CHECKPOINT_INVALID: '原任务记录无法核对，请确认现场后重新告诉我目标。'
      };
      if (response.status === 409 && body.success === false && body.data === null &&
          body.error && Object.hasOwn(resumeErrors, body.error.code)) {
        logger.error(`[Agent] 任务未恢复 code=${body.error.code}`);
        return { reply: safeReply(resumeErrors[body.error.code]) };
      }
      if (!response.ok || body.success !== true || body.error !== null || !validIntent(body.data)) {
        logger.error('[Agent] 服务返回失败或无效响应。');
        return { reply: response.status === 429 ? '自然语言服务繁忙，请稍后再试。' : '自然语言服务暂不可用，请检查 Python 服务和模型配置；旧指令仍可使用。' };
      }
      return { ...body.data, reply: safeReply(body.data.reply) };
    } catch {
      if (disposed || cancelled.has(controller)) return null;
      logger.error('[Agent] 请求失败或超时，请检查 Python 服务。');
      return { reply: '自然语言服务连接失败或超时；旧指令仍可使用。' };
    } finally {
      clearTimeout(timer);
      controllers.delete(controller);
    }
  }

  function isActive(player) {
    const name = player.toLowerCase();
    for (const controller of controllers) if (controller.player === name) return true;
    return false;
  }

  async function steer(player, text, context = {}) {
    if (disposed || !options.enabled || (!isActive(player) && !isReceiptFinish(text))) return { accepted: false };
    if (typeof text !== 'string' || text.length > 500 || !text.trim()) return { accepted: false };
    if (!/^[A-Za-z0-9_]{3,16}$/.test(player)) return { accepted: false };
    const controller = new AbortController();
    controller.player = player.toLowerCase();
    steerControllers.add(controller);
    const timer = setTimeout(() => controller.abort(), 5000);
    try {
      const response = await fetchImpl(`${options.url}/api/agent/steer`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: messageBody(player, text, context),
        signal: controller.signal, redirect: 'error'
      });
      let size = 0;
      const chunks = [];
      for await (const chunk of response.body) {
        size += chunk.length;
        if (size > 4096) { controller.abort(); return { accepted: false, uncertain: true }; }
        chunks.push(Buffer.from(chunk));
      }
      if (disposed || cancelled.has(controller)) return { accepted: false };
      if (!response.ok) return { accepted: false, uncertain: true };
      const body = JSON.parse(Buffer.concat(chunks).toString('utf8'));
      if (body?.success !== true || typeof body?.data?.accepted !== 'boolean') return { accepted: false, uncertain: true };
      if (!body.data.accepted) return { accepted: false };
      const { id, status, persisted } = body.data;
      if (/^[a-f0-9]{32}$/.test(id) && status === 'accepted' && typeof persisted === 'boolean') {
        return { accepted: true, id, status, persisted };
      }
      return { accepted: true };
    } catch {
      if (disposed || cancelled.has(controller)) return { accepted: false };
      return { accepted: false, uncertain: true };
    } finally {
      clearTimeout(timer);
      steerControllers.delete(controller);
    }
  }

  function dispose() {
    disposed = true;
    cancelAll();
  }
  function cancel(player) {
    const name = player.toLowerCase();
    players.delete(name);
    for (const controller of [...controllers, ...steerControllers, ...progressControllers]) if (controller.player === name) {
      cancelled.add(controller); controller.abort();
    }
  }
  function cancelAll() {
    for (const controller of [...controllers, ...steerControllers, ...progressControllers]) {
      cancelled.add(controller); controller.abort();
    }
    players.clear();
  }
  return { message, dispose, cancel, cancelAll, isActive, steer, progress };
}

module.exports = { createAgentClient, DEFAULT_AGENT, validIntent, safeReply, isReceiptFinish, progressReply };
