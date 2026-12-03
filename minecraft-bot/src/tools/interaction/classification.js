// 仓库规则，不是物品价值排序。明确例外优先，再使用当前版本registry属性。
const CATEGORIES = Object.freeze(['minerals', 'equipment', 'tools', 'brewing', 'enchanting', 'food', 'biomass', 'misc', 'blocks']);
const explicit = {
  minerals: new Set(['coal', 'charcoal', 'diamond', 'emerald', 'netherite_ingot', 'netherite_scrap', 'ancient_debris',
    'amethyst_shard', 'amethyst_block', 'budding_amethyst', 'flint', 'quartz', 'nether_quartz_ore', 'nether_gold_ore', 'gilded_blackstone']),
  equipment: new Set(['shield', 'trident', 'mace', 'bow', 'crossbow', 'arrow', 'spectral_arrow', 'tipped_arrow', 'fishing_rod', 'elytra']),
  tools: new Set(['flint_and_steel', 'torch', 'soul_torch', 'redstone_torch', 'compass', 'recovery_compass', 'clock', 'saddle', 'ender_eye', 'shears', 'brush', 'lead', 'name_tag', 'carrot_on_a_stick', 'warped_fungus_on_a_stick']),
  brewing: new Set(['potion', 'splash_potion', 'lingering_potion', 'glass_bottle', 'blaze_rod', 'blaze_powder',
    'nether_wart', 'redstone', 'redstone_block', 'redstone_ore', 'deepslate_redstone_ore', 'gunpowder',
    'glowstone_dust', 'fermented_spider_eye', 'spider_eye', 'ghast_tear', 'magma_cream', 'phantom_membrane',
    'rabbit_foot', 'dragon_breath', 'glistering_melon_slice', 'breeze_rod']),
  enchanting: new Set(['enchanted_book', 'book', 'writable_book', 'written_book', 'lapis_lazuli', 'lapis_block', 'lapis_ore', 'deepslate_lapis_ore']),
};

function classifyItem(registry, name) {
  const bare = name.replace(/^minecraft:/, '');
  const vanilla = !bare.includes(':');
  if (vanilla) {
    for (const [category, names] of Object.entries(explicit)) if (names.has(bare)) return { category, basis: 'warehouse_rule' };
    if (/^(?:(?:raw_)?(?:iron|gold|copper)(?:_ingot|_nugget|_block|_ore)?|deepslate_(?:iron|gold|copper|diamond|emerald|coal)_ore|(?:diamond|emerald|coal)_block|(?:diamond|emerald|coal)_ore|(?:smooth_|chiseled_)?quartz_(?:block|bricks|pillar))$/.test(bare)) return { category: 'minerals', basis: 'warehouse_rule' };
    if (/_(?:helmet|chestplate|leggings|boots|sword|pickaxe|shovel|axe|hoe)$/.test(bare)) return { category: 'equipment', basis: 'warehouse_rule' };
    if (/(?:^|_)bucket$|_horse_armor$/.test(bare)) return { category: 'tools', basis: 'warehouse_rule' };
  }
  const item = registry?.itemsByName?.[name];
  if (item?.enchantCategories?.some(c => ['armor', 'weapon', 'mining', 'head_armor', 'chest_armor', 'leg_armor', 'foot_armor'].includes(c))) return { category: 'equipment', basis: 'runtime_enchant_category' };
  if (registry?.foodsByName?.[name]) return { category: 'food', basis: 'runtime_food' };
  const block = registry?.blocksByName?.[name];
  if (vanilla && (/_(?:sapling|seeds|fungus|roots|tulip)$/.test(bare) || ['wheat_seeds', 'sugar_cane', 'bamboo', 'kelp', 'dried_kelp', 'vine', 'lily_pad', 'moss_block', 'azalea', 'flowering_azalea', 'dandelion', 'poppy', 'blue_orchid', 'allium', 'azure_bluet', 'oxeye_daisy', 'cornflower', 'lily_of_the_valley', 'wither_rose', 'sunflower', 'lilac', 'rose_bush', 'peony', 'torchflower', 'pitcher_plant', 'pink_petals', 'closed_eyeblossom', 'open_eyeblossom'].includes(bare) || /flower|plant/.test(block?.material ?? ''))) return { category: 'biomass', basis: 'runtime_plant_or_rule' };
  return { category: block ? 'blocks' : 'misc', basis: block ? 'runtime_block' : 'fallback' };
}

function classifySlots(registry, items) {
  const slotCounts = Object.fromEntries(CATEGORIES.map(c => [c, 0]));
  const classified = items.map(item => { const info = classifyItem(registry, item.name); slotCounts[info.category]++; return { ...item, ...info }; });
  const occupied = classified.length;
  const dominant = CATEGORIES.reduce((best, c) => slotCounts[c] > slotCounts[best] ? c : best, CATEGORIES[0]);
  return { items: classified, classification: { rulesVersion: 1, categories: [...CATEGORIES], slotCounts,
    occupiedSlots: occupied, dominantRatio: occupied ? slotCounts[dominant] / occupied : 0,
    inferredCategory: !occupied ? 'unclassified' : slotCounts[dominant] * 2 > occupied ? dominant : 'mixed' } };
}

module.exports = { CATEGORIES, classifyItem, classifySlots };
