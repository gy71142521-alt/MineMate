const { object, number, describe } = require('../schema');
const { ensure, state } = require('../common');

module.exports = function registerMovementQueries(registry) {
  registry.register({ name: 'get_movement_task', description: '按 task_id 查询原移动任务，不启动新导航。arrived 才是到达，cancelled/失败不可视为成功。记录最多保留 128 项。', mutates: false,
    parameters: object({
      task_id: describe(number(1, Number.MAX_SAFE_INTEGER, true), 'goto_position 或 follow 返回的移动任务 ID；不能猜。'),
      wait_seconds: describe(number(0, 10), '可选，原任务仍在运行时最多等 0～10 秒。默认立即查询，长距离导航建议用 8 秒。'),
    }, ['task_id']),
    async execute(ctx, a) {
      const { movement } = ctx;
      let task = movement.getTask(a.task_id);
      const until = Date.now() + (a.wait_seconds ?? 0) * 1000;
      for (let i = 0; i < 100 && task?.status === 'running'; i++) {
        const remaining = until - Date.now();
        if (remaining <= 0) break;
        await ctx.pause(Math.min(100, remaining));
        ctx.check();
        task = movement.getTask(a.task_id);
      }
      ensure(task, 'TASK_NOT_FOUND', '移动任务记录不存在或已过期。');
      return state(task.status === 'running' ? 'pending' : task.status === 'arrived' ? 'completed' : 'failed', { movement: task });
    }
  });
};
