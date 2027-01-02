"""tests/test_tor.py — invariants du parcours « Contribuer à Tor » (brique 28).
Tests de DONNÉES (aucun Qt).

Les garde-fous globaux (un seul sudo par commande, aucune commande interdite,
complétude fake, légende sur une ligne, liens de lexique valides) couvrent déjà ce
parcours via `tests/test_parcours.py`, paramétré sur `charger_tous_les_parcours()`
dès que « tor_relais » est dans `PARCOURS_IDS`. Ici on verrouille ce qui est propre
à la 28 :

- LE TEST CENTRAL : tout `torrc` produit refuse le rôle de sortie, et aucune
  directive `ExitPolicy accept` n'existe nulle part dans le fichier du parcours ;
- toutes les étapes sont optionnelles ; les étapes 4 à 8 requièrent `risques` ;
- l'étape `risques` est sensible et énonce les coûts réels ;
- l'étape `vpn_vs_tor` garde la phrase-clé contre le contresens le plus fréquent ;
- `ContactInfo` et `RelayBandwidthRate` présents (pas de relais sans limite) ;
- cohérence du fake à état.
"""
from __future__ import annotations

import re
from pathlib import Path

from core.parcours import charger_parcours, substituer_jetons

_charge = charger_parcours("tor_relais")
assert _charge is not None, "le parcours tor_relais doit se charger"
PARCOURS, FAKE_ETAT, FAKE_CHECKS = _charge
_ETAPES = {e.etape_id: e for e in PARCOURS.etapes}

_SOURCE = (Path(__file__).resolve().parent.parent / "parcours" / "tor_relais.py").read_text(
    encoding="utf-8"
)

_JETONS = {
    "__USER__": "yannis",
    "__HOST__": "192.168.1.50",
    "__STACKS_DIR__": "/opt/stacks",
    "__BACKUP_DIR__": "/srv/backups",
    "__ALEA__": "deadbeefdeadbeef",
}


def _shells(etape) -> list[str]:
    return [c.shell for c in etape.commandes]


_TOUS_SHELLS = [s for e in PARCOURS.etapes for s in _shells(e)]
# Les commandes d'écriture d'un torrc portent le contenu du fichier en clair.
# On les reconnaît au contenu (ExitRelay) : le `compose.yaml` mentionne aussi
# « /torrc » (le montage du volume) mais jamais les directives Tor.
_TORRCS = [s for s in _TOUS_SHELLS if "cat > " in s and "ExitRelay" in s]


# ============================================================================
#                          CHARGEMENT ET STRUCTURE
# ============================================================================
def test_le_parcours_se_charge_avec_des_ids_uniques():
    ids = [e.etape_id for e in PARCOURS.etapes]
    assert len(ids) == len(set(ids)), "des étapes partagent le même etape_id"
    assert len(ids) == 9, "les 9 étapes attendues (brique 28 + Snowflake, 17/08/2026)"


def test_categorie_installation():
    assert PARCOURS.categorie == "installation"


def test_toutes_les_etapes_sont_optionnelles():
    for etape in PARCOURS.etapes:
        assert etape.optionnelle is True, f"{etape.etape_id} devrait être optionnelle"


def test_etapes_de_deploiement_et_suite_requierent_risques():
    for eid in ("pont", "relais", "snowflake", "pare_feu_box", "verifier", "bilan"):
        assert _ETAPES[eid].requiert == ("risques",), (
            f"{eid} doit porter requiert=('risques',)"
        )


def test_les_etapes_manuelles_nont_aucune_commande():
    for etape in PARCOURS.etapes:
        if etape.type == "manuelle":
            assert etape.commandes == (), f"{etape.etape_id} : manuelle mais a des commandes"


# ============================================================================
#                          IMAGE ÉPINGLÉE
# ============================================================================
_IMAGES_LATEST_ASSUMEES = {
    "thetorproject/obfs4-bridge:latest",
    "containers.torproject.org/tpo/anti-censorship/pluggable-transports/snowflake:latest",
}


def test_aucune_image_latest_ni_sans_tag():
    """Exception assumée, même logique que Glances (test_docker_apps.py) : ces deux
    images officielles du projet Tor ne publient aucun tag majeur flottant en amont,
    donc `:latest` est la seule façon de recevoir leurs correctifs. Ici l'échec est
    en plus SANS RISQUE pour l'utilisateur (un pont/relais/proxy cassé s'arrête de
    relayer, il ne laisse jamais passer de trafic dégradé), et ces outils sont en
    course permanente avec le fingerprinting des censeurs : rester à jour prime sur
    un tag figé."""
    images = re.findall(r"image:\s*(\S+)", "\n".join(_TOUS_SHELLS))
    assert images, "aucune image trouvée dans les composes"
    for image in images:
        assert ":" in image, f"image sans tag : {image}"
        if image in _IMAGES_LATEST_ASSUMEES:
            continue
        assert not image.endswith(":latest"), f"image en :latest : {image}"


# ============================================================================
#      SNOWFLAKE : STRUCTURELLEMENT SANS RÔLE DE SORTIE (PAS UN OUBLI)
# ============================================================================
def test_snowflake_nest_pas_pilote_par_un_torrc():
    """Contrairement au pont/relais, Snowflake ne fait pas circuler de trafic Tor
    déchiffré : pas de torrc, pas de notion d'ExitPolicy. On verrouille que son
    compose ne référence ni `tor`, ni une directive de politique de sortie —
    l'absence est structurelle, pas un oubli de la décision non négociable."""
    compose_snowflake = [
        s for s in _TOUS_SHELLS
        if "cat > " in s and "snowflake" in s and "compose.yaml" in s
    ]
    assert len(compose_snowflake) == 1, "un seul compose.yaml pour Snowflake"
    contenu = compose_snowflake[0]
    for motif in ("ExitPolicy", "ExitRelay", "BridgeRelay", "ServerTransportPlugin", "torrc"):
        assert motif not in contenu, f"« {motif} » n'a pas de sens dans le compose Snowflake"
    assert "snowflake" in contenu.lower()


# ============================================================================
#         LE TEST CENTRAL : LE NŒUD DE SORTIE EST REFUSÉ, MÉCANIQUEMENT
# ============================================================================
def test_chaque_torrc_refuse_le_role_de_sortie():
    assert len(_TORRCS) == 2, "un torrc pour le pont, un pour le relais"
    for torrc in _TORRCS:
        assert "ExitRelay 0" in torrc, "ExitRelay 0 manquant dans un torrc"
        assert "ExitPolicy reject *:*" in torrc, "ExitPolicy reject *:* manquant"
        assert "IPv6Exit 0" in torrc, "IPv6Exit 0 manquant"


def test_aucune_directive_exitpolicy_accept_nulle_part():
    """Garantie mécanique de la décision structurante : aucun accept, où que ce soit."""
    assert "ExitPolicy accept" not in _SOURCE, (
        "une directive `ExitPolicy accept` existe dans le fichier du parcours"
    )
    # Et les lignes de refus DOIVENT y figurer (ceinture et bretelles).
    assert "ExitRelay 0" in _SOURCE
    assert "ExitPolicy reject *:*" in _SOURCE


def test_aucun_noeud_de_sortie_installe():
    """Aucune commande n'active un rôle de sortie."""
    for shell in _TOUS_SHELLS:
        assert "ExitRelay 1" not in shell
        assert "ExitPolicy accept" not in shell


# ============================================================================
#                    RISQUES : ÉTAPE SENSIBLE ET COMPLÈTE
# ============================================================================
def test_risques_est_un_engagement_pas_une_confirmation():
    # « C'est fait » vaut accord ; pas de fenêtre de risque (02/01/2027).
    assert _ETAPES["risques"].sensible is False
    assert _ETAPES["risques"].type == "manuelle"


def test_risques_enonce_les_couts_reels():
    txt = _ETAPES["risques"].explication.lower()
    assert "bande passante" in txt
    assert "ip" in txt and ("publi" in txt or "consensus" in txt)  # IP publique / consensus
    assert "fournisseur d'accès" in txt
    # Le refus du nœud de sortie et sa raison.
    assert "sortie" in txt
    assert "adresse ip" in txt  # « porte votre adresse IP »


# ============================================================================
#              VPN vs TOR : LA PHRASE CONTRE LE CONTRESENS FRÉQUENT
# ============================================================================
def test_phrase_cle_contre_le_contresens():
    txt = _ETAPES["vpn_vs_tor"].explication
    assert "n'anonymise pas votre propre trafic" in txt, (
        "la phrase-clé (contresens le plus fréquent) ne doit pas disparaître"
    )


# ============================================================================
#            TORRC : CONTACT ET LIMITE DE BANDE PASSANTE OBLIGATOIRES
# ============================================================================
def test_contact_info_present():
    for torrc in _TORRCS:
        assert "ContactInfo" in torrc, "ContactInfo manquant dans un torrc"


def test_limite_de_bande_passante_par_defaut():
    for torrc in _TORRCS:
        assert "RelayBandwidthRate" in torrc, "pas de relais sans limite par défaut"


def test_le_pont_est_recommande_et_obfs4():
    torrc_pont = [t for t in _TORRCS if "BridgeRelay 1" in t]
    assert len(torrc_pont) == 1, "exactement un torrc de pont"
    assert "ServerTransportPlugin obfs4" in torrc_pont[0]


# ============================================================================
#          CROISEMENT AVEC LE CATALOGUE (brique 26) — pas de doublon
# ============================================================================
def test_tor_absent_du_catalogue_au_profit_de_ce_parcours():
    charge = charger_parcours("catalogue")
    assert charge is not None
    cat, _e, _c = charge
    assert "tor" not in [e.etape_id.lower() for e in cat.etapes]


# ============================================================================
#                       COHÉRENCE DU FAKE À ÉTAT
# ============================================================================
def test_marqueurs_fake_apparies():
    poses = {m for _rx, m in FAKE_ETAT}
    gardes = {m for _rx, m in FAKE_CHECKS}
    assert gardes <= poses, f"marqueurs gardés jamais posés : {gardes - poses}"


def test_aucun_check_ne_capte_une_commande_daction():
    actions = [substituer_jetons(s, _JETONS) for s in _TOUS_SHELLS]
    for motif, marqueur in FAKE_CHECKS:
        for cmd in actions:
            assert not re.search(motif, cmd), (
                f"FAKE_CHECKS « {motif} » ({marqueur}) capte l'action : {cmd[:70]}"
            )


def test_chaque_etape_se_deroule_jusqu_au_vert_en_fake():
    """Déroulé COMPLET en --fake : check initial → commandes → vérification finale.
    Attrape une commande d'action sans fixture (exit 127 → étape rouge)."""
    from core.parcours_fake import FakeParcoursSsh

    def sub(texte: str) -> str:
        return substituer_jetons(texte, _JETONS)

    for etape in PARCOURS.etapes:
        fake = FakeParcoursSsh(fake_etat=FAKE_ETAT, fake_checks=FAKE_CHECKS)
        if etape.check:
            fake.run(sub(etape.check))               # état initial (marqueur absent)
        for commande in etape.commandes:
            res = fake.run(sub(commande.shell))
            assert res.exit_code == 0, (
                f"{etape.etape_id} : commande sans réponse fake (exit "
                f"{res.exit_code}) « {sub(commande.shell)[:70]} »"
            )
        if etape.verification:
            code = fake.run(sub(etape.verification)).exit_code
            assert code == 0, (
                f"{etape.etape_id} : reste ROUGE en --fake "
                f"(vérification exit {code} après exécution des commandes)"
            )


def test_le_pont_bascule_apres_up_d():
    """Avant l'action, l'étape est rouge ; après `up -d`, elle passe au vert."""
    from core.parcours_fake import FakeParcoursSsh

    fake = FakeParcoursSsh(fake_etat=FAKE_ETAT, fake_checks=FAKE_CHECKS)
    assert fake.run("test -f /opt/stacks/tor-bridge/compose.yaml").exit_code == 1
    assert fake.run(
        "sudo docker compose -f /opt/stacks/tor-bridge/compose.yaml up -d"
    ).exit_code == 0
    assert "pont_deploye" in fake.marqueurs()
    assert fake.run("test -f /opt/stacks/tor-bridge/compose.yaml").exit_code == 0
