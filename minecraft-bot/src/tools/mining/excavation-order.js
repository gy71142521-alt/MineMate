const { vector } = require('../common');

const SIDES = ['north', 'south', 'west', 'east'];
const clamp = (n, low, high) => Math.max(low, Math.min(high, n));

// 固定包围盒、进入面与首行方向决定完整队列；Bot移动不能改变下一块。
function createSliceOrder(bounds, origin, entrySide = 'auto') {
  const { min, max } = bounds;
  if (entrySide === 'auto') {
    const centers = {
      north: [clamp(origin.x, min.x + 0.5, max.x + 0.5), min.z - 0.5],
      south: [clamp(origin.x, min.x + 0.5, max.x + 0.5), max.z + 1.5],
      west: [min.x - 0.5, clamp(origin.z, min.z + 0.5, max.z + 0.5)],
      east: [max.x + 1.5, clamp(origin.z, min.z + 0.5, max.z + 0.5)],
    };
    entrySide = [...SIDES].sort((a, b) => Math.hypot(origin.x - centers[a][0], origin.z - centers[a][1]) -
      Math.hypot(origin.x - centers[b][0], origin.z - centers[b][1]))[0];
  }
  const depthAxis = ['north', 'south'].includes(entrySide) ? 'z' : 'x';
  const widthAxis = depthAxis === 'z' ? 'x' : 'z';
  const depthSign = ['north', 'west'].includes(entrySide) ? 1 : -1;
  const depthStart = depthSign === 1 ? min[depthAxis] : max[depthAxis];
  const widthStart = Math.abs(origin[widthAxis] - min[widthAxis] - 0.5) <= Math.abs(origin[widthAxis] - max[widthAxis] - 0.5)
    ? 'min' : 'max';
  const height = max.y - min.y + 1, slices = max[depthAxis] - min[depthAxis] + 1;
  const order = [];
  for (let slice = 0; slice < slices; slice++) {
    for (let row = 0; row < height; row++) {
      // 奇数高度时下一片从另一端开始，偶数高度时从同端开始，衔接上一片的终点。
      const forward = ((slice * height + row) % 2 === 0) === (widthStart === 'min');
      for (let i = 0; i <= max[widthAxis] - min[widthAxis]; i++) {
        const p = { y: max.y - row };
        p[depthAxis] = depthStart + slice * depthSign;
        p[widthAxis] = forward ? min[widthAxis] + i : max[widthAxis] - i;
        order.push({ position: vector(p), slice, row });
      }
    }
  }
  return { order, entrySide, depthAxis, widthAxis, depthSign, depthStart, widthStart, slices };
}

module.exports = { createSliceOrder, SIDES, clamp };
