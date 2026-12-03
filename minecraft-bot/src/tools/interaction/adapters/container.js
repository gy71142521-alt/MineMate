const { inspectContainerWindow } = require('../containers');
module.exports = {
  type: 'container',
  matches: (block) => ['chest', 'trapped_chest', 'barrel'].includes(block.name),
  open: (bot, block) => bot.openContainer(block),
  inspect: (window, ctx, block) => inspectContainerWindow(ctx.bot, block, window)
};
