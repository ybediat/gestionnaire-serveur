"""tests/test_vpn.py — invariants du parcours « Accès distant / VPN » (brique 27).
Tests de DONNÉES (aucun Qt).

Les garde-fous globaux (un seul sudo par commande, aucune commande interdite,
complétude fake, légende sur une ligne, liens de lexique valides) couvrent déjà ce
parcours via `tests/test_parcours.py`, paramétré sur `charger_tous_les_parcours()`
dès que ses étapes sont intégrées à « acces_services ». Ici on verrouille ce qui est
propre à la 27 : le message pédagogique (les deux types de VPN), le fait qu'un seul
port UDP soit ouvert, que 51821 ne soit jamais publié par le pare-feu, que SSH ne
soit jamais refermé, l'absence de secret en dur, et la cohérence du fake à état.
"""
from __future__ import annotations

import re

from core.parcours import charger_parcours, substituer_jetons, voies_de

_charge = charger_parcours("acces_services")
assert _charge is not None, "le parcours acces_services fusionné doit se charger"
PARCOURS, FAKE_ETAT, FAKE_CHECKS = _charge
_ETAPES = {e.etape_id: e for e in PARCOURS.etapes}

_JETONS = {
    "__USER__": "yannis",
    "__HOST__": "192.168.1.50",
    "__STACKS_DIR__": "/opt/stacks",
    "__BACKUP_DIR__": "/srv/backups",
    "__ALEA__": "deadbeefdeadbeef",
}


def _shells(etape) -> list[str]:
    return [c.shell for c in etape.commandes]


def _heredocs(etape) -> list[str]:
    return [s for s in _shells(etape) if "cat > " in s and "EOF" in s]


_TOUS_SHELLS = [s for e in PARCOURS.etapes for s in _shells(e)]
# Depuis le parcours à voies (12/10/2026), les étapes WireGuard sont celles de la
# voie « vpn » (partagées avec « modulaire »). La voie « VPN seul » ne doit ouvrir
# QUE le tunnel : on vérifie ses étapes à elle, tronc commun compris.
_VOIE_VPN = [e for e in PARCOURS.etapes if not voies_de(e) or "vpn" in voies_de(e)]
_SHELLS_VOIE_VPN = [s for e in _VOIE_VPN for s in _shells(e)]
_TOUS_HEREDOCS = [h for e in PARCOURS.etapes for h in _heredocs(e)]


# ============================================================================
#                          CHARGEMENT ET STRUCTURE
# ============================================================================
def test_le_parcours_se_charge_avec_des_ids_uniques():
    ids = [e.etape_id for e in PARCOURS.etapes]
    assert len(ids) == len(set(ids)), "des étapes partagent le même etape_id"
    vpn = [e.etape_id for e in _VOIE_VPN]
    for eid in ("comprendre_vpn", "prerequis", "deployer", "securiser_admin", "pare_feu",
                "box", "premier_client", "verification", "alternatives", "refermer_ports",
                "bilan_vpn"):
        assert eid in vpn, eid


def test_categorie_installation():
    assert PARCOURS.categorie == "installation"


def test_seules_trois_etapes_ont_des_commandes():
    """La voie VPN est surtout pédagogique : seules prérequis, déploiement et
    pare-feu exécutent quelque chose — plus, si une autre voie était installée,
    l'arrêt de celle-ci."""
    avec_commandes = {e.etape_id for e in _VOIE_VPN if e.commandes}
    assert avec_commandes == {"quitter_pangolin", "prerequis", "deployer", "pare_feu"}


def test_les_etapes_manuelles_nont_aucune_commande():
    for etape in PARCOURS.etapes:
        if etape.type == "manuelle":
            assert etape.commandes == (), f"{etape.etape_id} : manuelle mais a des commandes"


# ============================================================================
#                       MESSAGE PÉDAGOGIQUE (le cœur de la 27)
# ============================================================================
def test_explications_suffisamment_developpees():
    for etape in PARCOURS.etapes:
        assert len(etape.explication) > 300, (
            f"{etape.etape_id} : explication trop courte ({len(etape.explication)} car.)"
        )


def test_distinction_vpn_acces_distant_vs_commercial():
    """L'idée reçue à casser : ce VPN n'est pas un NordVPN."""
    txt = _ETAPES["comprendre_vpn"].explication
    assert "VPN d'accès distant" in txt
    assert "commercial" in txt.lower()
    # Le point clé : l'IP publique n'est pas changée, aucun anonymat.
    assert "inchangée" in txt
    for terme in ("NordVPN", "Proton VPN"):
        assert terme in txt


def test_les_trois_modes_d_exposition_sont_presentes():
    txt = _ETAPES["decider_acces"].explication
    for mot in ("Public", "Privé"):
        assert mot in txt, f"mode « {mot} » absent de l'étape de choix"


def test_cgnat_explique_sans_faux_test_automatique():
    """La détection CGNAT est guidée (comparaison manuelle), pas un check qui mentirait."""
    prereq = _ETAPES["prerequis"]
    assert "100.64" in prereq.explication            # le signe à repérer soi-même
    # La condition choisit seulement la branche sans Pangolin ; elle ne prétend
    # pas décider du CGNAT.
    assert "100.64" not in (prereq.condition or "")
    for shell in _shells(prereq):
        assert "100.64" not in shell


# ============================================================================
#                       PARE-FEU : UN SEUL PORT, JAMAIS 51821
# ============================================================================
def test_seul_51820_udp_est_ouvert():
    ouvertures = [s for s in _SHELLS_VOIE_VPN if re.search(r"ufw allow \d", s)]
    assert ouvertures == ["sudo ufw allow 51820/udp comment 'WireGuard VPN'"], ouvertures


def test_51821_jamais_publie_par_le_pare_feu():
    for shell in _TOUS_SHELLS:
        assert not re.search(r"ufw allow[^\n]*51821", shell), (
            f"l'interface d'admin ne doit jamais être ouverte : {shell}"
        )


def test_51821_n_ecoute_que_sur_le_serveur():
    """L'admin de wg-easy crée des accès permanents au réseau : comme Dockge,
    elle n'écoute que sur 127.0.0.1 et s'ouvre par le tunnel SSH de l'appli.
    Seul le tunnel (51820/udp) est publié sur toutes les adresses."""
    compose = _heredocs(_ETAPES["deployer"])[0]
    assert '"127.0.0.1:51821:51821/tcp"' in compose
    assert '"51821:51821/tcp"' not in compose
    assert '"51820:51820/udp"' in compose


def test_l_admin_ne_s_ouvre_jamais_par_l_ip_lan():
    """`http://__HOST_LAN__:51821` ne répondrait pas : on passe par l'appli."""
    for etape in PARCOURS.etapes:
        textes = " ".join(filter(None, [etape.essentiel, etape.explication,
                                        etape.aller_plus_loin, etape.bilan]))
        assert "__HOST_LAN__:51821" not in textes, etape.etape_id


# ============================================================================
#                       SSH : JAMAIS REFERMÉ, JAMAIS MODIFIÉ
# ============================================================================
def test_aucune_commande_ne_touche_a_ssh():
    for etape in PARCOURS.etapes:
        textes = [etape.check, etape.condition, etape.verification] + _shells(etape)
        for texte in [t for t in textes if t]:
            assert not re.search(r"\bssh(d)?\b", texte), (
                f"{etape.etape_id} : une commande touche à SSH « {texte} »"
            )


def test_l_etape_de_fermeture_epargne_explicitement_ssh():
    etape = _ETAPES["refermer_ports"]
    # SSH est cité pour dire qu'on n'y touche PAS (cordon de survie).
    assert "SSH" in etape.explication
    assert "cordon de survie" in etape.explication
    # L'étape est manuelle et n'exécute rien : aucune fermeture automatique.
    assert etape.type == "manuelle"
    assert etape.commandes == ()
    # Contrôle de la box, valable pour toutes les voies : tronc commun.
    assert not voies_de(etape)


def test_plus_aucune_fermeture_ufw_a_conseiller():
    """Depuis que les interfaces d'admin n'écoutent que sur le serveur, il n'y a
    plus rien à refermer côté serveur : `refermer_ports` est un contrôle de la
    box. Aucune étape ne doit donc encore conseiller `ufw delete allow` /
    `ufw allow from` (règles qui, pour un port Docker, ne filtraient rien)."""
    for etape in PARCOURS.etapes:
        textes = " ".join(
            filter(None, [etape.explication, etape.essentiel, etape.aller_plus_loin,
                          etape.bilan] + _shells(etape))
        )
        assert "ufw delete allow" not in textes, etape.etape_id
        assert "ufw allow from" not in textes, etape.etape_id


def test_aucun_ufw_deny():
    for etape in PARCOURS.etapes:
        textes = [etape.explication, etape.essentiel, etape.aller_plus_loin,
                  etape.aide_echec, etape.bilan] + _shells(etape)
        for texte in [t for t in textes if t]:
            assert "ufw deny" not in texte, f"{etape.etape_id} : `ufw deny` interdit"


# ============================================================================
#                 SECRETS : AUCUN MOT DE PASSE DANS LE COMPOSE
# ============================================================================
def test_aucun_secret_dans_le_compose():
    """Solution retenue : mot de passe défini dans le navigateur (wg-easy v15),
    jamais dans un fichier ni une variable."""
    compose = _heredocs(_ETAPES["deployer"])[0]
    for interdit in ("PASSWORD", "PASSWORD_HASH", "WGUI_PASSWORD"):
        assert interdit not in compose, f"secret dans le compose : {interdit}"
    assert "__ALEA__" not in compose  # même pas un aléa : rien de secret ici


def test_image_epinglee_et_redemarrage():
    compose = _heredocs(_ETAPES["deployer"])[0]
    images = re.findall(r"image:\s*(\S+)", compose)
    assert images, "aucune image dans le compose"
    for image in images:
        assert ":" in image and not image.endswith(":latest"), f"image mal épinglée : {image}"
    assert "restart: unless-stopped" in compose


# ============================================================================
#             CROISEMENT AVEC LE CATALOGUE (brique 26) — pas de doublon
# ============================================================================
def test_wireguard_absent_du_catalogue_au_profit_de_ce_parcours():
    charge = charger_parcours("catalogue")
    assert charge is not None
    cat, _e, _c = charge
    assert "wireguard" not in [e.etape_id.lower() for e in cat.etapes]


def test_ancien_parcours_wireguard_nest_plus_dans_le_registre():
    from parcours import PARCOURS_IDS

    assert "vpn_wireguard" not in PARCOURS_IDS


# ============================================================================
#                       COHÉRENCE DU FAKE À ÉTAT
# ============================================================================
def test_marqueurs_fake_apparies():
    poses = {m for _rx, m in FAKE_ETAT} | {"authelia_ok"}  # action spéciale
    gardes = {m for _rx, m in FAKE_CHECKS}
    assert gardes <= poses, f"marqueurs gardés jamais posés : {gardes - poses}"


def test_aucun_check_ne_capte_une_commande_daction():
    """Un check à marqueur ne doit jamais court-circuiter une commande d'action."""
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


def test_le_deploiement_bascule_apres_up_d():
    """Avant l'action, l'étape est rouge ; après `up -d`, elle passe au vert."""
    from core.parcours_fake import FakeParcoursSsh

    fake = FakeParcoursSsh(fake_etat=FAKE_ETAT, fake_checks=FAKE_CHECKS)
    assert fake.run("test -f /opt/stacks/wg-easy/compose.yaml").exit_code == 1
    assert fake.run(
        "sudo docker compose -f /opt/stacks/wg-easy/compose.yaml up -d"
    ).exit_code == 0
    assert "wg_deploye" in fake.marqueurs()
    assert fake.run("test -f /opt/stacks/wg-easy/compose.yaml").exit_code == 0
