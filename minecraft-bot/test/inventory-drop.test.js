const test = require('node:test');
const assert = require('node:assert/strict');
const { once } = require('node:events');
const { Vec3 } = require('vec3');
const { fixture } = require('../test-support/physics');

test('真实寻路/物理模拟：满包水平向外丢弃恢复朝向，随后重新定位并走向掉落物拾取', async t => {
  const f = fixture(t), { bot, inventory } = f;
  const dirt = bot.registry.itemsByName.dirt.id;
  inventory.splice(0, inventory.length, ...Array.from({ length: 36 }, (_, i) => ({
    name: 'dirt', type: dirt, count: i === 0 ? 16 : 64, stackSize: 64, slot: i + 9,
  })));
  bot.inventory.emptySlotCount = () => 36 - inventory.filter(i => i.count > 0).length;
  bot.waitForTicks = async n => { for (let i = 0; i < n; i++) await once(bot, 'physicsTick'); };
  const original = bot.entity.position.clone();
  bot.entity.yaw = 0.8; bot.entity.pitch = 1.4;
  bot.entities[2] = { id: 2, isValid: true, position: new Vec3(3.5, 64, 0.5),
    getDroppedItem: () => ({ name: 'oak_log' }) };
  let tossed = 0;
  bot.toss = async (type, metadata, amount) => {
    tossed++;
    assert.equal(type, dirt); assert.equal(amount, 16);
    assert.equal(bot.entity.pitch, 0);
    assert.ok(Math.abs(bot.entity.yaw - Math.PI / 2) < 0.001);
    inventory[0].count -= amount; // 受控的服务端丢弃回执，位置由真实物理驱动。
  };
  const dropped = await f.drive(f.run('drop_item', {
    item_name: 'dirt', count: 16, if_full_for: 'oak_log', pickup_entity_id: 2,
  }));
  assert.equal(dropped.data.status, 'completed');
  assert.equal(dropped.data.orientationRestored, true);
  assert.equal(bot.entity.yaw, 0.8); assert.equal(bot.entity.pitch, 1.4);
  assert.ok(bot.entity.position.distanceTo(original) < 0.001);
  const collected = await f.drive(f.run('collect_item', { item_name: 'oak_log', entity_id: 2 }), {
    onTick: async () => {
      if (bot.entity.position.distanceTo(bot.entities[2].position) < 1.2 && inventory[0].count === 0) {
        Object.assign(inventory[0], { name: 'oak_log', type: bot.registry.itemsByName.oak_log.id, count: 1 });
        bot.entities[2].isValid = false; // 受控的服务端拾取回执。
      }
      await new Promise(resolve => setTimeout(resolve, 5));
    },
  });
  assert.equal(collected.data.status, 'completed');
  assert.equal(collected.data.collected, 1);
  assert.equal(tossed, 1);
  assert.ok(bot.entity.position.x > original.x + 1);
  assert.equal(bot.pathfinder.goal, null);
});
