if mods["space-age"] then
  local rocket_capacity = data.raw["utility-constants"].default.default_rocket_lift_weight
  for _, name in ipairs({ "y_greensign", "ypfw_trader_sign", "y_rwtechsign", "ye_science_blue" }) do
    data.raw.item[name].weight = rocket_capacity / 10000
  end

  -- Keep the original weights of the three products that lighter Techanic Signs would otherwise change.
  data.raw.item["y-heg"].weight = 151.662 * kg
  data.raw.item["y-weapon-ztt"].weight = 96.331 * kg
  data.raw.item.y_alien_solar2.weight = 380.823 * kg

  -- Factorio would calculate weights above a full rocket load from these recipes.
  for _, name in ipairs({
    "y-obninsk-reactor",
    "y_obninsk_mc",
    "y_steam_turbine_mc",
    "y_steam_turbine_gr",
    "y_boiler4_mc",
    "y_boiler4_tech",
    "y_mc_dirtwasher",
    "y_mc_e2_mining_drill",
    "y_mc_underground_drill",
    "ye_science_ultimate",
    "y_trade_ultimate",
    "yi_equip_generator_a",
    "yi_equip_roboport",
    "yi_pld_equipment",
    "yi_armor_gray",
    "yi_armor_red",
    "yi_armor_gold",
    "yi_walker_a",
    "yi_walker_c",
  }) do
    local item = data.raw.item[name] or data.raw.armor[name]
    item.weight = rocket_capacity
  end
end
