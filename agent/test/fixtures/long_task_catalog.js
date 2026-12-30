// Offline fixture data from the actual registered schemas, recipe reader and classification.
const path = require('node:path');
const { EventEmitter } = require('node:events');
const root = path.resolve(__dirname, '../../../minecraft-bot');
const registry = require(path.join(root, 'node_modules/prismarine-registry'))('1.21.1');
const { Recipe } = require(path.join(root, 'node_modules/prismarine-recipe'))(registry);
const { createToolSystem } = require(path.join(root, 'src/tools'));
const { classifyItem } = require(path.join(root, 'src/tools/interaction/classification'));
const definitions = new Map();
require(path.join(root, 'src/tools/crafting/recipes'))({ register: definition => definitions.set(definition.name, definition) });
const bot = { registry, inventory: { items: () => [] }, recipesAll: (type, metadata) => Recipe.find(type, metadata) };
const names = ['oak_log', 'oak_planks', 'crafting_table', 'stick', 'wooden_axe', 'coal', 'raw_iron', 'iron_ingot'];
const recipes = Object.fromEntries(['oak_planks', 'crafting_table', 'stick', 'wooden_axe'].map(item => [item,
  definitions.get('inspect_recipe').execute({ bot }, { item_name: item, count: 1, max_results: 16 }).recipes
    .filter(recipe => recipe.ingredients.every(ingredient => ['oak_log', 'oak_planks', 'stick'].includes(ingredient.name)))
]));
const tools = createToolSystem(new EventEmitter());
process.stdout.write(JSON.stringify({ version: '1.21.1', catalog: tools.list(), recipes,
  categories: Object.fromEntries(names.map(name => [name, classifyItem(registry, name).category])),
  rules: require(path.join(root, 'src/tools/crafting/data')) }));
tools.dispose();
