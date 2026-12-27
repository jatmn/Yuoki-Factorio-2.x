local set_requester_defaults = require("prototypes.recipe.requester_defaults")()

-- if space age
require("prototypes.integration.space-age.technology") -- Integraton - Space Age - Technology

-- Make smart inserter into a stack inserter
require("prototypes.integration.space-age.inserter") -- Integraton - Space Age - Inserters

require("prototypes.integration.bobores._all") -- Integraton - Bob's Ores
require("prototypes.integration.angels._all") -- Integraton - Angel's
require("prototypes.integration.krastorio2._all") -- Integraton - Krastorio 2 & Krastorio 2 Spaced Out
require("prototypes.integration.omnimatter._all") -- Integraton - Omnimatter
require("prototypes.integration.omnia._all") -- Integraton - Planet Omnia
require("prototypes.integration.factorio-tiberium._all") -- Integraton - Factorio & Conquer: Tiberian Dawn

-- Apply recipe eligibility after integrations have added their recipes and modules.
require("prototypes.y_prodmod_as_vanilla")

set_requester_defaults()
