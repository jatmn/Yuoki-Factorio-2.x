-- luacheck: globals script game prototypes helpers yi
-- Run as a local scenario with Yuoki and optional official expansion mods enabled.
require("__Yuoki__/lib/yi-tools")

local failures = {}
local generators = {}
local wall_surface
local wall_shocks = {}
local function check(name, fn)
  local surface = game.create_surface("test-" .. name, { width = 64, height = 64 })
  surface.request_to_generate_chunks({ 0, 0 }, 1)
  surface.force_generate_chunk_requests()
  local ok, err = pcall(fn, surface)
  if not ok then
    failures[#failures + 1] = name .. ": " .. tostring(err)
  end
  game.delete_surface(surface)
end

local function create(surface, name, x, y)
  return assert(surface.create_entity({ name = name, position = { x or 0, y or 0 }, force = "player" }))
end

script.on_init(function()
  local quality = prototypes.quality.legendary and "legendary" or "normal"
  check("ground", function(surface)
    local ground = surface.create_entity({
      name = "item-on-ground",
      position = { 0, 0 },
      stack = { name = "y-slag", count = 10, quality = quality },
    })
    yi.lib.migration.global_replace_item("y-slag", "stone")
    assert(ground.valid and ground.stack.name == "stone" and ground.stack.count == 10)
    assert(ground.stack.quality.name == quality)
  end)
  check("belt", function(surface)
    local belt = create(surface, "transport-belt")
    local line = belt.get_transport_line(1)
    for _, position in ipairs({ 0.1, 0.35, 0.6, 0.85 }) do
      assert(line.insert_at(position, { name = "y-slag", count = 1, quality = quality }))
    end
    local positions = {}
    for i = 1, #line do
      positions[i] = line.get_item_position(i)
    end
    yi.lib.migration.global_replace_item("y-slag", "stone")
    assert(#line == 4)
    for i = 1, #line do
      assert(line[i].name == "stone" and line[i].quality.name == quality)
      assert(line.get_item_position(i) == positions[i])
    end
  end)
  check("inventory", function(surface)
    local chest = create(surface, "steel-chest")
    local inventory = chest.get_inventory(defines.inventory.chest)
    inventory.insert({ name = "y-slag", count = 10, quality = quality })
    yi.lib.migration.global_replace_item("y-slag", "stone")
    assert(inventory.get_item_count({ name = "stone", quality = quality }) == 10)
    assert(inventory.get_item_count({ name = "y-slag", quality = quality }) == 0)
  end)
  for _, name in ipairs({ "car", "spidertron", "character-corpse" }) do
    check(name .. "-inventory", function(surface)
      local entity = create(surface, name == "character-corpse" and "character" or name)
      local inventory = name == "character-corpse" and entity.get_main_inventory()
        or entity.get_inventory(name == "car" and defines.inventory.car_trunk or defines.inventory.spider_trunk)
      inventory[1].set_stack({ name = "y-slag", count = 100 })
      inventory[2].set_stack({ name = "y-slag", count = 73, quality = quality })
      inventory[3].set_stack({ name = "iron-plate", count = 7, quality = quality })
      if name == "character-corpse" then
        entity.die()
        entity = assert(surface.find_entities_filtered({ type = "character-corpse" })[1])
        inventory = assert(entity.get_inventory(defines.inventory.character_corpse))
      end
      if inventory.supports_filters() then
        inventory.set_filter(2, { name = "y-slag", quality = quality, comparator = "=" })
      end
      yi.lib.migration.bulk_replace({ ["y-slag"] = "stone" })
      local expected = quality == "normal" and { normal = 173 } or { normal = 100, [quality] = 73 }
      for q, count in pairs(expected) do
        assert(inventory.get_item_count({ name = "y-slag", quality = q }) == 0)
        local total = inventory.get_item_count({ name = "stone", quality = q })
        for _, ground in pairs(surface.find_entities_filtered({ type = "item-entity" })) do
          assert(ground.stack.name == "stone")
          if ground.stack.quality.name == q then
            total = total + ground.stack.count
          end
        end
        assert(total == count)
      end
      if inventory.supports_filters() then
        local filter = inventory.get_filter(2)
        assert(filter.name == "stone" and filter.quality == quality)
      end
      yi.lib.migration.bulk_replace({ stone = "wooden-chest" })
      for q, count in pairs(expected) do
        local total = inventory.get_item_count({ name = "wooden-chest", quality = q })
        for _, ground in pairs(surface.find_entities_filtered({ type = "item-entity" })) do
          assert(ground.stack.name == "wooden-chest")
          if ground.stack.quality.name == q then
            total = total + ground.stack.count
          end
        end
        assert(total == count)
        assert(inventory.get_item_count({ name = "stone", quality = q }) == 0)
      end
      assert(inventory.get_item_count({ name = "iron-plate", quality = quality }) == 7)
    end)
  end
  check("smaller-stacks", function(surface)
    local chest = create(surface, "steel-chest")
    chest.get_inventory(defines.inventory.chest)[1].set_stack({ name = "y-slag", count = 100, quality = quality })
    yi.lib.migration.global_replace_item("y-slag", "wooden-chest")
    local total = chest.get_item_count({ name = "wooden-chest", quality = quality })
    for _, entity in pairs(surface.find_entities_filtered({ type = "item-entity" })) do
      assert(entity.stack.name == "wooden-chest" and entity.stack.quality.name == quality)
      total = total + entity.stack.count
    end
    assert(total == 100)
  end)
  check("inserter", function(surface)
    local inserter = create(surface, "inserter")
    inserter.set_filter(1, { name = "y-slag", quality = quality, comparator = ">=" })
    inserter.held_stack.set_stack({ name = "y-slag", count = 1, quality = quality })
    yi.lib.migration.global_replace_item("y-slag", "stone")
    local filter = inserter.get_filter(1)
    assert(filter.name == "stone" and filter.quality == quality and filter.comparator == "≥")
    assert(inserter.held_stack.name == "stone" and inserter.held_stack.quality.name == quality)
  end)
  check("requests", function(surface)
    local chest = create(surface, "requester-chest")
    local sections = chest.get_logistic_sections()
    local section = sections.get_section(1) or sections.add_section()
    section.set_slot(
      1,
      { value = { type = "item", name = "y-slag", quality = quality, comparator = "=" }, min = 50, max = 100 }
    )
    yi.lib.migration.global_replace_item("y-slag", "stone")
    local filter = section.get_slot(1)
    assert(filter.value.name == "stone" and filter.value.quality == quality)
    assert(filter.min == 50 and filter.max == 100)
  end)
  check("requester-paste", function(surface)
    local assembler = create(surface, "assembling-machine-3")
    local chest = create(surface, "requester-chest", 4, 0)
    local function paste(recipe)
      assembler.set_recipe(recipe)
      chest.copy_settings(assembler)
      local requests = {}
      for _, filter in pairs(chest.get_logistic_sections().get_section(1).filters) do
        requests[filter.value.name] = filter.min
      end
      return requests
    end

    local crusher = paste("y-crusher")
    assert(crusher["iron-gear-wheel"] == 15 and crusher["copper-plate"] == 5 and crusher["assembling-machine-1"] == 5)
    local ammo = paste("y-ammo-acid-2")
    assert(ammo["y-bullet-case"] == 5 and ammo["copper-plate"] == 3, "request at least one craft")
    assert(paste("iron-gear-wheel")["iron-plate"] == 150, "preserve vanilla requests")
  end)
  check("storage", function(surface)
    local chest = create(surface, "storage-chest")
    chest.storage_filter = { name = "y-slag", quality = quality }
    yi.lib.migration.global_replace_item("y-slag", "stone")
    assert(chest.storage_filter.name.name == "stone" and chest.storage_filter.quality.name == quality)
  end)
  check("splitters", function(surface)
    local splitter = create(surface, "splitter")
    for _, replace in ipairs({ yi.lib.migration.global_replace_item, yi.lib.migration.fix_splitters }) do
      splitter.splitter_filter = { name = "y-slag", quality = quality, comparator = ">=" }
      splitter.splitter_output_priority = "right"
      replace("y-slag", "stone")
      local filter = splitter.splitter_filter
      assert(filter.name == "stone" and filter.quality == quality and filter.comparator == "≥")
      assert(splitter.splitter_output_priority == "right")
    end
  end)
  check("signals", function(surface)
    local combinator = create(surface, "constant-combinator")
    local control = combinator.get_or_create_control_behavior()
    local section = control.get_section(1) or control.add_section()
    for i, signal in ipairs({ { "virtual", "signal-A" }, { "fluid", "water" }, { "item", "iron-plate" } }) do
      section.set_slot(
        i,
        { value = { type = signal[1], name = signal[2], quality = "normal", comparator = "=" }, min = i * 10 }
      )
    end
    local before = helpers.table_to_json(section.filters)
    yi.lib.migration.bulk_replace({ ["y-slag"] = "stone" })
    assert(helpers.table_to_json(section.filters) == before)
  end)
  check("fluids", function(surface)
    local pipe = create(surface, "pipe")
    local other = create(surface, "pipe", 1)
    assert(pipe.get_fluid_segment_id(1) == other.get_fluid_segment_id(1))
    local amount = pipe.set_fluid_segment_fluid(1, { name = "water", amount = 150, temperature = 25 })
    yi.lib.migration.global_replace_fluid("water", "crude-oil")
    local fluid = pipe.get_fluid_segment_fluid(1)
    assert(fluid.name == "crude-oil" and fluid.amount == amount and fluid.temperature == 25)
    assert(other.get_fluid_segment_fluid(1).name == "crude-oil")
  end)
  check("filtered-fluids", function(surface)
    local pump = create(surface, "pump", 10)
    assert(pump.set_fluid_filter(1, "water"))
    assert(pump.set_fluid(1, { name = "water", amount = 40, temperature = 25 }) == 40)
    local pipes = { create(surface, "pipe"), create(surface, "pipe", 1), create(surface, "pipe", 2) }
    assert(pipes[1].set_fluid_filter(1, "water"))
    assert(pipes[3].set_fluid_filter(1, "water"))
    assert(pipes[2].set_fluid_segment_fluid(1, { name = "water", amount = 150, temperature = 25 }) == 150)
    local target = create(surface, "pipe", 3)
    assert(target.set_fluid_filter(1, "crude-oil"))
    assert(target.set_fluid_segment_fluid(1, { name = "crude-oil", amount = 40, temperature = 25 }) == 40)
    assert(pipes[2].get_fluid_segment_fluid(1).amount == 150)
    yi.lib.migration.global_replace_fluid("water", "crude-oil")
    local fluid = pump.get_fluid(1)
    assert(pump.get_fluid_filter(1).name == "crude-oil")
    assert(fluid.name == "crude-oil" and fluid.amount == 40 and fluid.temperature == 25)
    for _, pipe in ipairs(pipes) do
      fluid = pipe.get_fluid_segment_fluid(1)
      assert(fluid.name == "crude-oil" and fluid.amount == 190 and fluid.temperature == 25)
      assert(pipe.get_fluid_segment_id(1) == pipes[1].get_fluid_segment_id(1))
    end
    assert(pipes[1].get_fluid_filter(1).name == "crude-oil")
    assert(pipes[3].get_fluid_filter(1).name == "crude-oil")
    assert(target.get_fluid_segment_id(1) == pipes[1].get_fluid_segment_id(1))
  end)
  for _, name in ipairs({ "pump", "pipe" }) do
    check("empty-fluid-filter-" .. name, function(surface)
      local empty = create(surface, name)
      assert(empty.set_fluid_filter(1, "water"))
      assert(not empty.get_fluid(1))
      local boiler = create(surface, "boiler", 10)
      assert(not boiler.get_fluid_segment_fluid(1))
      local source = create(surface, "pipe", -10)
      assert(source.set_fluid_segment_fluid(1, { name = "water", amount = 30, temperature = 25 }) == 30)
      local target
      if name == "pipe" then
        target = create(surface, "pipe", 1)
        assert(target.set_fluid_filter(1, "crude-oil"))
        assert(target.set_fluid_segment_fluid(1, { name = "crude-oil", amount = 40, temperature = 25 }) == 40)
        assert(not empty.get_fluid_segment_fluid(1))
      end
      yi.lib.migration.global_replace_fluid("water", "crude-oil")
      assert(empty.get_fluid_filter(1).name == "crude-oil")
      assert(boiler.get_fluid_segment_filter(1).name == "water")
      assert(not boiler.get_fluid_segment_fluid(1))
      local fluid = source.get_fluid_segment_fluid(1)
      assert(fluid.name == "crude-oil" and fluid.amount == 30 and fluid.temperature == 25)
      if target then
        assert(empty.get_fluid_segment_id(1) == target.get_fluid_segment_id(1))
        assert(empty.add_fluid_segment_fluid(1, { name = "crude-oil", amount = 20, temperature = 25 }) == 20)
        fluid = target.get_fluid_segment_fluid(1)
        assert(fluid.name == "crude-oil" and fluid.amount == 60 and fluid.temperature == 25)
      else
        assert(empty.add_fluid(1, { name = "crude-oil", amount = 40, temperature = 25 }) == 40)
        assert(empty.get_fluid(1).amount == 40)
      end
    end)
  end
  check("fixed-fluid-filter", function(surface)
    local pipe = create(surface, "pipe", -10)
    assert(pipe.set_fluid_segment_fluid(1, { name = "water", amount = 30, temperature = 25 }) == 30)
    local pump = create(surface, "pump")
    assert(pump.set_fluid_filter(1, "water"))
    assert(pump.set_fluid(1, { name = "water", amount = 40, temperature = 25 }) == 40)
    local boiler = create(surface, "boiler", 10)
    assert(boiler.set_fluid_segment_fluid(1, { name = "water", amount = 80, temperature = 25 }) == 80)
    local empty = create(surface, "pipe", -15)
    assert(empty.set_fluid_filter(1, "water"))
    local ok = pcall(yi.lib.migration.global_replace_fluid, "water", "crude-oil")
    assert(not ok)
    assert(empty.get_fluid_filter(1).name == "water" and not empty.get_fluid_segment_fluid(1))
    assert(pipe.get_fluid_segment_fluid(1).name == "water" and pipe.get_fluid_segment_fluid(1).amount == 30)
    assert(pump.get_fluid_filter(1).name == "water")
    assert(pump.get_fluid(1).name == "water" and pump.get_fluid(1).amount == 40)
    assert(boiler.get_fluid_segment_filter(1).name == "water")
    assert(boiler.get_fluid_segment_fluid(1).name == "water" and boiler.get_fluid_segment_fluid(1).amount == 80)
  end)
  check("prototypes", function()
    assert(settings.startup["yuoki-prod-mod-behaviour"])
    assert(prototypes.entity.y_hppump.module_inventory_size == 1)
    local expected = { normal = 1, uncommon = 1.15, rare = 1.25, epic = 1.35, legendary = 1.45 }
    for _, name in ipairs({
      "y_crusher2",
      "y_formpress2",
      "y-dirtwasher",
      "y_mc_dirtwasher",
      "y-alien-infuser",
      "y-atomic-constructor",
      "y-atomic-quantum-composer",
    }) do
      for q, multiplier in pairs(expected) do
        if prototypes.quality[q] then
          assert(
            math.abs(prototypes.entity[name].energy_usage_quality_multiplier[q] - multiplier) < 0.0001,
            name .. " " .. q
          )
        end
      end
    end
  end)
  if script.active_mods["space-age"] then
    check("rocket cargo", function(surface)
      local silo = create(surface, "rocket-silo")
      local cargo = silo.get_inventory(defines.inventory.rocket_silo_rocket)
      for name, item in pairs(prototypes.item) do
        if prototypes.get_history(item.type, name).created == "Yuoki" then
          assert(cargo.insert({ name = name, count = 1 }) == 1, name .. " does not fit in a rocket")
          cargo.clear()
        end
      end
      for _, name in ipairs({ "y_greensign", "ypfw_trader_sign", "y_rwtechsign", "ye_science_blue" }) do
        assert(cargo.insert({ name = name, count = 10001 }) == 10000, name .. " should ship 10,000 per rocket")
        cargo.clear()
      end
      assert(cargo.insert({ name = "y-obninsk-reactor", count = 2 }) == 1, "one reactor per rocket")
      cargo.clear()
      assert(cargo.insert({ name = "y-res1", count = 2 }) == 2, "lighter items can share a rocket")
    end)
  end
  check("quality integration", function(surface)
    -- Quality additions follow the Quality mod, independently of Space Age.
    local has_quality = script.active_mods["quality"] ~= nil
    local module = prototypes.item["y-quality-module-1"]
    assert((module ~= nil) == has_quality, "YI quality module")
    local machines = { "y-alien-infuser", "y-atomic-constructor", "y-atomic-quantum-composer" }
    for _, name in ipairs(machines) do
      assert((prototypes.entity[name].allowed_effects.quality == true) == has_quality, name .. " quality effect")
    end
    if has_quality then
      -- The module must be a craftable quality module that the machines accept.
      assert(module.type == "module" and module.category == "quality", "YI quality module type")
      assert((module.module_effects.quality or 0) > 0, "YI quality module effect")
      assert(game.forces.player.recipes["y-quality-module-1"].enabled, "YI quality module recipe")
      for i, name in ipairs(machines) do
        local machine = create(surface, name, (i - 2) * 12, 12)
        local modules = machine.get_module_inventory()
        assert(modules and modules.insert({ name = module.name }) == 1, name .. " accepts YI quality module")
      end
      local beacon = prototypes.entity.yi_beacon
      assert(
        beacon.get_supply_area_distance("legendary") > beacon.get_supply_area_distance("normal"),
        "yi_beacon quality supply area"
      )
      local normal = surface.create_entity({ name = "yi_beacon", position = { 0, 0 }, force = "player" })
      local legendary =
        surface.create_entity({ name = "yi_beacon", position = { 10, 0 }, force = "player", quality = "legendary" })
      assert(#legendary.get_module_inventory() > #normal.get_module_inventory(), "yi_beacon quality module slots")
    end
  end)
  check("cimota rotation", function(surface)
    -- A Cimota without a recipe keeps the direction it was built with.
    local east = defines.direction.east
    local cimota = surface.create_entity({
      name = "y-atomic-constructor",
      position = { 0.5, 0.5 },
      direction = east,
      force = "player",
    })
    assert(cimota and not cimota.get_recipe() and cimota.direction == east, "recipe-less Cimota keeps its direction")
  end)
  check("water mixer pipe connections", function(surface)
    local mixer = surface.create_entity({
      name = "y_water_mixer",
      position = { 0.5, 0.5 },
      direction = defines.direction.north,
      force = "player",
    })
    assert(mixer, "expected y_water_mixer")
    local east = create(surface, "pipe", 2.5, 0.5)
    local west = create(surface, "pipe", -1.5, 0.5)
    local south = create(surface, "pipe", 0.5, 2.5)
    local north = create(surface, "pipe", 0.5, -1.5)
    -- Runtime fluid storage indices can differ from the order in the prototype.
    assert(mixer.fluids_count == 2, "expected one mixer input and one output")
    local neighbours = {}
    for index = 1, mixer.fluids_count do
      local box = mixer.get_fluid_box_prototype(index)
      neighbours[box.production_type] = mixer.get_fluid_box_neighbours(index)
    end
    local outputs, inputs = neighbours.output, neighbours.input
    assert(outputs and #outputs == 2, "water mixer output box must connect east and west")
    assert(inputs and #inputs == 2, "water mixer input box must connect south and north")
    local out_units = { [outputs[1].entity.unit_number] = true, [outputs[2].entity.unit_number] = true }
    local in_units = { [inputs[1].entity.unit_number] = true, [inputs[2].entity.unit_number] = true }
    assert(out_units[east.unit_number] and out_units[west.unit_number], "output ports must face east and west")
    assert(in_units[south.unit_number] and in_units[north.unit_number], "input ports must face south and north")
  end)
  wall_surface = game.create_surface("test-vitduo-shock", {
    seed = 42,
    default_enable_all_autoplace_controls = false,
  })
  wall_surface.request_to_generate_chunks({ 0, 0 }, 1)
  wall_surface.force_generate_chunk_requests()
  for _, lethal in ipairs({ false, true }) do
    local y = lethal and 12 or 0
    local wall = create(wall_surface, "y-wall-forcefield", 0, y)
    local attacker = assert(wall_surface.create_entity({ name = "small-biter", position = { -2, y }, force = "enemy" }))
    if lethal then
      attacker.health = 5
    end
    attacker.commandable.set_command({
      type = defines.command.attack,
      target = wall,
      distraction = defines.distraction.none,
    })
    wall_shocks[#wall_shocks + 1] = {
      wall = wall,
      attacker = attacker,
      lethal = lethal,
      hits = 0,
      beam_ticks = 0,
    }
  end

  local surface = game.create_surface("generator-test", { width = 512, height = 128 })
  surface.request_to_generate_chunks({ 0, 0 }, 4)
  surface.force_generate_chunk_requests()
  local cases = {
    { "y-steam-turbine", "steam", 100, 165 },
    { "y-obninsk-turbine", "steam", 150, 165 },
    { "y-notfall-generator-s2", "steam", 100, 165 },
    { "y_steam_turbine_mc", "steam", 100, 165 },
    { "y_steam_turbine_gr", "steam", 100, 165 },
    { "y-seg", "y-mechanical-force", 70, 150 },
    { "y-seg-p", "y-mechanical-force", 70, 150 },
    { "y-meg-s", "y-mechanical-force", 50, 150 },
    { "y-beg", "y-mechanical-force", 70, 150 },
    { "y-heg", "y-mechanical-force", 70, 150 },
  }
  for i, case in ipairs(cases) do
    local name, fluid, minimum, hot = table.unpack(case)
    local x = (i - 5) * 30
    local generator = create(surface, name, x)
    create(surface, "substation", x + 5)
    local load = create(surface, "electric-energy-interface", x + 5, 5)
    load.power_production = 0
    load.power_usage = 10000000
    load.electric_buffer_size = 10000000
    generators[#generators + 1] = {
      entity = generator,
      initial = generator.set_fluid(1, { name = fluid, amount = 200, temperature = minimum - 1 }),
      fluid = fluid,
      hot = hot,
      energy = 0,
    }
  end
end)

script.on_event(defines.events.on_entity_damaged, function(event)
  for _, test in ipairs(wall_shocks) do
    if event.entity == test.attacker and event.cause == test.wall and event.final_damage_amount > 0 then
      test.hits = test.hits + 1
    end
  end
end, { { filter = "damage-type", type = "electric" } })

script.on_event(defines.events.on_tick, function(event)
  if event.tick < 120 then
    for _, test in ipairs(wall_shocks) do
      local beam_count = wall_surface.count_entities_filtered({
        name = "electric-beam-no-sound",
        position = test.wall.position,
        radius = 5,
      })
      -- In the lethal case, count only the beam ticks after the attacker dies.
      if beam_count > 0 and (not test.lethal or not test.attacker.valid) then
        test.beam_ticks = test.beam_ticks + 1
      end
    end
  end
  for _, test in ipairs(generators) do
    test.energy = test.energy + test.entity.energy_generated_last_tick
  end
  if event.tick == 120 then
    for _, test in ipairs(wall_shocks) do
      local label = test.lethal and "Vitduo lethal shock" or "Vitduo nonlethal shock"
      if test.hits ~= 1 or test.attacker.valid == test.lethal then
        failures[#failures + 1] = label .. " did not produce the expected outcome with a single electric hit"
      end
      if test.beam_ticks < 10 then
        failures[#failures + 1] = label .. " beam was present for only " .. test.beam_ticks .. " ticks"
      end
    end
    game.delete_surface(wall_surface)

    for _, test in ipairs(generators) do
      if test.energy ~= 0 or test.entity.get_fluid(1).amount ~= test.initial then
        failures[#failures + 1] = test.entity.name .. " consumed fluid below its minimum"
      end
      test.entity.set_fluid(1, { name = test.fluid, amount = 200, temperature = test.hot })
      test.energy = 0
    end
  elseif event.tick == 240 then
    for _, test in ipairs(generators) do
      if test.energy <= 0 then
        failures[#failures + 1] = test.entity.name .. " did not generate above its minimum"
      end
    end
    for _, failure in ipairs(failures) do
      log("FAIL " .. failure)
    end
    log("YUOKI REGRESSION FAILURES: " .. #failures)
    script.finish_test(#failures == 0)
  end
end)
