-- Each data stage can add recipes. Remember which names belonged to earlier mods
-- so we only set defaults on recipes Yuoki adds in this stage.
return function()
  local existing = {}
  for name in pairs(data.raw.recipe) do
    existing[name] = true
  end

  return function()
    for name, recipe in pairs(data.raw.recipe) do
      if not existing[name] and recipe.requester_paste_multiplier == nil then
        -- Factorio scales seconds by crafting speed and always requests at least one craft.
        recipe.requester_paste_multiplier = 1
      end
    end
  end
end
