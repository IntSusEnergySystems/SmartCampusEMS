# =============================================================================
#  Smart Campus EMS — stratégie du site B52
# =============================================================================
#  Un script par site. La référence complète de l'API, les règles du jeu et de
#  nombreux exemples commentés sont dans le modèle B49 :
#      EMS/config/strategy.b49.sample.py
#  et dans la documentation :
#      docs/ems_strategy.md
#
#  B52 est l'installation principale : 5 bornes DC Sigen, la batterie
#  Sigenstack, 3 onduleurs SolarEdge et deux compteurs TGBT. Les contrôles
#  disponibles (voir EMS/config/devices.b52.yaml et la page /controlb52/) :
#
#      ems.control("sigen_b52_dc_152", "ev")   … _153 … _156   bornes DC
#      ems.control("sigen_b52_stack", "ess")                   batterie ESS
#      ems.control("solaredge_b52_inv_1", "pv") … _2 … _3      limite PV
#
#  ⚠ Eniris (SmartgridOne) pilote la batterie Sigenstack et les onduleurs PV :
#    désactivez son contrôle sur l'appareil visé avant de le passer en
#    « Automatique », sinon la consigne est écrasée en quelques secondes.
#    Les bornes DC Sigen ne sont pas pilotées par Eniris.
#
#  Ce modèle se contente d'OBSERVER : il ne demande aucune consigne, donc tout
#  contrôle qui lui serait confié est relâché. C'est le point de départ sûr.
# =============================================================================

# Journaliser au plus une ligne toutes les N secondes (le cycle peut être court)
PERIODE_JOURNAL_S = 300

# Les bornes DC du site, pour les exemples ci-dessous.
BORNES_DC = [
    "sigen_b52_dc_152",
    "sigen_b52_dc_153",
    "sigen_b52_dc_154",
    "sigen_b52_dc_155",
    "sigen_b52_dc_156",
]


def setup(ems):
    ems.log("stratégie B52 chargée (observation seule)")


def step(ems):
    """Observation : rien n'est piloté sur B52 dans ce modèle."""
    dernier = ems.state.get("dernier_journal")
    maintenant = ems.now.timestamp()
    if dernier is not None and maintenant - dernier < PERIODE_JOURNAL_S:
        return
    ems.state["dernier_journal"] = maintenant

    pv = ems.read("eniris_b52", "pv")
    reseau = ems.read("eniris_b52", "grid")
    batterie = ems.read("eniris_b52", "battery")
    bornes = ems.read("eniris_b52", "charger_dc")
    prix = ems.prices.now

    def f(value, unit):
        return "—" if value is None else f"{value:.0f} {unit}"

    ems.log(
        f"PV={f(pv, 'W')} réseau={f(reseau, 'W')} batterie={f(batterie, 'W')} "
        f"bornes DC={f(bornes, 'W')} prix={f(prix, '€/MWh')}"
    )


# ---------------------------------------------------------------------------
#  EXEMPLES (décommenter et adapter — après avoir passé le contrôle visé en
#  « Automatique » sur /controlb52/, et désactivé Eniris dessus)
# ---------------------------------------------------------------------------
#
#  Écrêtage de l'injection : limiter les trois onduleurs PV quand le site
#  exporte plus que ce que l'on souhaite.
#
#     export = -(ems.read("eniris_b52", "grid", default=0.0))   # export > 0
#     if export > 100_000:
#         for i in (1, 2, 3):
#             pv = ems.control(f"solaredge_b52_inv_{i}", "pv")
#             if pv.auto:
#                 pv.limit(60)
#
#  Batterie : charger sur le surplus PV, s'arrêter à 90 % de SoC.
#
#     ess = ems.control("sigen_b52_stack", "ess")
#     surplus = -(ems.read("eniris_b52", "grid", default=0.0))
#     if ess.auto and surplus > 2000:
#         ess.charge(min(surplus, ess.max), target_soc=90)
#
#  Bornes DC : plafonner la puissance totale de charge des véhicules pour
#  rester sous un seuil d'appel réseau (répartition égale, simple à lire).
#
#     PLAFOND_W = 60_000
#     bornes = [ems.control(d, "ev") for d in BORNES_DC]
#     actives = [b for b in bornes if b.auto]
#     if actives:
#         part = PLAFOND_W // len(actives)
#         for b in actives:
#             b.charge(part)
