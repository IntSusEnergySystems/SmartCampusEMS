# =============================================================================
#  Smart Campus EMS — stratégie du site B49
# =============================================================================
#  Ce fichier est UN SCRIPT PYTHON ORDINAIRE, exécuté par l'EMS à chaque cycle.
#  Vous pouvez y écrire des fonctions, des classes, des constantes : la seule
#  obligation est de définir `step(ems)`.
#
#  OÙ L'ÉDITER
#    • sur le Pi :  nano ~/smartcampus/EMS/data/strategy.b49.py
#    • ou dans le navigateur : https://smartcampus.fsa.uliege.be/control/script.html
#      (éditeur, liste des composants, erreurs de compilation, console)
#    Ce fichier-ci (config/strategy.b49.sample.py) est le MODÈLE livré avec le
#    code : il est copié vers data/ au premier démarrage et n'est plus touché
#    ensuite — vos modifications ne sont jamais écrasées par un déploiement.
#
#  RÈGLES DU JEU (les 4 choses à retenir)
#    1. DÉCLARATIF — à chaque cycle le script décrit l'état COMPLET souhaité.
#       Un contrôle pour lequel il ne demande rien est relâché (l'EMS reprend
#       sa logique de base). Un script planté ne fige donc jamais une consigne.
#    2. LE MANUEL GAGNE TOUJOURS — un contrôle laissé en « Manuel » sur la page
#       /control/ ignore le script ; un avertissement est émis, rien d'autre.
#       Testez `if c.auto:` pour ne piloter que ce qui vous a été confié.
#    3. AUCUNE ENTRÉE/SORTIE — le script lit un instantané et enregistre des
#       intentions. Pas de Modbus, pas de fichier, pas de requête réseau ici :
#       c'est ce qui permet à l'EMS d'abandonner un cycle trop lent sans risque.
#    4. BUDGET DE TEMPS — `step()` doit rendre la main en quelques dizaines de
#       millisecondes (limite : strategy.timeout_s, 5 s par défaut).
#
#  API DISPONIBLE (référence complète : docs/ems_strategy.md)
#
#    Mesures — noms identiques à EMS/config/devices.b49.yaml et au monitoring
#      ems.read("sma_b49", "battery_soc")          -> float | None
#      ems.read("eem_b49", "p", default=0)         -> float
#      ems.age("sma_b49", "ac_power")              -> ancienneté en secondes
#      ems.has("sigen_b49", "vehicle_soc")         -> bool
#      ems.devices                                 -> tuple des appareils
#      ems.channels("sma_b49")                     -> tuple des canaux
#
#    Contrôles — (appareil, sous-ensemble), mêmes noms que dans le YAML
#      c = ems.control("sma_b49", "battery")
#      c.auto / c.pilot          qui pilote ce contrôle
#      c.measured / c.soc        dernière puissance mesurée / SoC
#      c.min / c.max / c.unit    bornes du curseur (mêmes que l'interface web)
#      c.charge(2000, target_soc=90)   c.discharge(1500)   c.limit(60)
#      c.power(-1500)            signé : >0 charge, <0 décharge, 0 = relâche
#                                (0 W sur les bornes DC Sigen — `zero: hold`)
#      c.action("wake")          actions sans valeur
#      c.release()               rendre la main explicitement
#
#    Prix day-ahead (€/MWh) — voir EMS/src/smartcampus_ems/signals/dayahead.py
#      ems.prices.available / .now / .next / .at(dt) / .today / .series
#      ems.prices.rank()               0 = créneau le moins cher des 24 h
#      ems.prices.cheapest(4)          4 créneaux les moins chers à venir
#      ems.prices.is_cheap() / .is_expensive()
#      ems.prices.stats                {"min","max","mean","count"}
#
#    Divers
#      ems.now                   datetime locale (heure du site)
#      ems.log("…")              journal systemd + console de l'éditeur web
#      ems.state                 dict conservé d'un cycle à l'autre
#      ems.interval              durée de cycle actuelle (s)
#      ems.set_interval(5)       demander un cycle plus rapide/lent (ce cycle)
#
#  CADENCE (« refresh rate »)
#    Le cycle par défaut vient de config/config.yaml (`poll_interval_s`, 60 s ;
#    `strategy.poll_interval_s` si la stratégie tourne). Le script peut le
#    changer à chaud :
#        ems.set_interval(5)     # 5 s tant que la condition dure
#    C'est DÉCLARATIF comme le reste : un cycle qui n'appelle pas set_interval()
#    revient à la cadence de base — un mode rapide s'arrête donc tout seul.
#    Les bornes sont strategy.min_interval_s / max_interval_s (2 s … 900 s).
#    ⚠ Accélérer accélère AUSSI les lectures Modbus des équipements ; la
#    publication de la télémétrie, elle, reste à sa propre cadence
#    (`telemetry_interval_s`) pour ne pas noyer la base de données.
# =============================================================================

# ---------------------------------------------------------------------------
#  Réglages de la stratégie — tout ce qu'on ajuste couramment, au même endroit.
# ---------------------------------------------------------------------------

# Mettre à True pour activer l'exemple de pilotage par les prix ci-dessous.
# Laissé à False dans le modèle livré : par défaut la stratégie n'agit sur
# RIEN, elle se contente d'observer et de journaliser.
PILOTAGE_PAR_LES_PRIX = False

# Puissance de charge de la batterie SMA quand l'électricité est bon marché (W)
P_CHARGE_W = 2000
# Puissance de décharge quand elle est chère (W)
P_DECHARGE_W = 2000
# Fenêtre SoC dans laquelle on accepte de manœuvrer la batterie (%)
SOC_MIN = 20
SOC_MAX = 90
# On considère « bon marché » le quart le moins cher des 24 h à venir.
QUANTILE_BON_MARCHE = 0.25
# Cadence rapide (s) demandée lorsqu'un événement mérite une réaction vive.
CADENCE_RAPIDE_S = 5


def setup(ems):
    """Appelé UNE FOIS à chaque (re)chargement du fichier.

    Pratique pour initialiser `ems.state` ou tracer la version chargée. Ici il
    n'y a ni mesure ni contrôle disponible : le cycle n'a pas commencé.
    """
    ems.state.setdefault("cycles", 0)
    ems.log("stratégie B49 chargée")


def step(ems):
    """Appelé à CHAQUE cycle de l'EMS. C'est le cœur de la stratégie."""
    ems.state["cycles"] = ems.state.get("cycles", 0) + 1

    # --- 1. Observer ------------------------------------------------------
    # Toujours vérifier qu'une mesure existe : un équipement peut être
    # injoignable, et `read` renvoie alors None (ou le `default` demandé).
    soc = ems.read("sma_b49", "battery_soc")
    pv = ems.read("sma_b49", "ac_power", default=0.0)
    reseau = ems.read("eem_b49", "p")
    prix = ems.prices.now

    # Une ligne de journal par cycle suffit à comprendre ce que fait l'EMS ;
    # elle apparaît dans `journalctl -u smartcampus-ems` et dans la console de
    # l'éditeur web.
    ems.log(
        f"SoC={_fmt(soc, '%')} PV={_fmt(pv, 'W')} "
        f"réseau={_fmt(reseau, 'W')} prix={_fmt(prix, '€/MWh')}"
    )

    if not PILOTAGE_PAR_LES_PRIX:
        # Mode observation : on ne demande aucune consigne, donc tout contrôle
        # confié à la stratégie est relâché et l'EMS reprend sa logique de base.
        return

    # --- 2. Décider -------------------------------------------------------
    batterie = ems.control("sma_b49", "battery")

    # Ne rien tenter sur un contrôle resté en pilotage manuel : la consigne
    # serait de toute façon ignorée (avec un avertissement).
    if not batterie.auto:
        return

    if soc is None or prix is None:
        # Données manquantes → on relâche plutôt que de piloter à l'aveugle.
        ems.log("SoC ou prix indisponible — batterie relâchée", level="warning")
        return

    if ems.prices.is_cheap(quantile=QUANTILE_BON_MARCHE) and soc < SOC_MAX:
        # Heure bon marché : on charge, avec arrêt automatique au SoC plafond.
        batterie.charge(P_CHARGE_W, target_soc=SOC_MAX, note="heure creuse")

    elif ems.prices.is_expensive(quantile=QUANTILE_BON_MARCHE) and soc > SOC_MIN:
        # Heure chère : on décharge, arrêt automatique au SoC plancher.
        batterie.discharge(P_DECHARGE_W, target_soc=SOC_MIN, note="heure pleine")
        # Un prix extrême mérite une surveillance plus fine : on accélère le
        # cycle tant que la situation dure (revient tout seul à la normale).
        if ems.prices.rank() is not None and ems.prices.rank() >= 22:
            ems.set_interval(CADENCE_RAPIDE_S)

    # Aucun `else` : ne rien demander = relâcher. C'est voulu.


# ---------------------------------------------------------------------------
#  Fonctions utilitaires — un script peut en contenir autant que nécessaire.
# ---------------------------------------------------------------------------

def _fmt(value, unit):
    """Affichage court et sûr d'une mesure éventuellement absente."""
    return "—" if value is None else f"{value:.0f} {unit}"


# ---------------------------------------------------------------------------
#  AUTRES EXEMPLES (décommenter et adapter)
# ---------------------------------------------------------------------------
#
#  Autoconsommation : charger la batterie avec le surplus PV uniquement.
#
#     def step(ems):
#         bat = ems.control("sma_b49", "battery")
#         if not bat.auto:
#             return
#         surplus = -(ems.read("eem_b49", "p", default=0.0))  # export > 0
#         if surplus > 200:
#             bat.charge(min(surplus, bat.max), target_soc=95)
#
#  Écrêtage : limiter le PV quand le réseau ne peut pas absorber l'injection.
#
#     pv = ems.control("sma_b49", "pv")
#     if pv.auto and ems.read("eem_b49", "p", default=0.0) < -4500:
#         pv.limit(50)
#
#  Véhicule : charger l'ID. Buzz seulement aux 6 heures les moins chères de la
#  nuit, en respectant la limite de 80 % au-delà de laquelle la charge
#  bidirectionnelle n'est plus contrôlable (docs/V2G_charging.md).
#
#     borne = ems.control("ambibox_b49")
#     soc_vehicule = ems.read("ambibox_b49", "vehicle_soc")
#     creux = ems.prices.cheapest(6, hours=14)
#     dans_un_creux = any(abs((ems.now - t).total_seconds()) < 1800 for t in creux)
#     if borne.auto and soc_vehicule is not None and soc_vehicule < 80 and dans_un_creux:
#         borne.charge(7000, target_soc=80)
#
#  Sigenergy : ESS et borne DC sont deux contrôles INDÉPENDANTS du même
#  appareil — ils peuvent être pilotés simultanément.
#
#     ems.control("sigen_b49", "ess").charge(2000)
#     ems.control("sigen_b49", "ev").discharge(5000)   # V2G
