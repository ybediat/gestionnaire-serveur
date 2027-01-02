"""tests/test_heberger_proches.py — invariants du parcours « Héberger pour ses
proches » (brique 29). Tests de DONNÉES (aucun Qt).

Les garde-fous globaux (un seul sudo par commande, aucune commande interdite,
complétude fake, légende sur une ligne, liens de lexique valides) couvrent déjà ce
parcours via `tests/test_parcours.py`, paramétré sur `charger_tous_les_parcours()`
dès que « heberger_proches » est dans `PARCOURS_IDS`. Ici on verrouille ce qui est
propre à la 29 :

- toutes les installations sont optionnelles et requièrent `responsabilites` ;
- INSCRIPTION FERMÉE garantie : aucune config n'ouvre les inscriptions, et les
  directives de fermeture attendues sont présentes ;
- `responsabilites` est sensible et énonce les responsabilités clés ;
- l'étape `comprendre` contient le point « Discord ne s'auto-héberge pas » ;
- `gotosocial` prévient du caractère définitif du domaine ;
- pas de mot de passe en dur (`__ALEA__`) ;
- TEST DE TON : les mises en garde « responsabilité » ne sont pas dupliquées dans
  les étapes d'installation (c'est ce qui empêche la dérive anxiogène) ;
- cohérence du fake à état.
"""
from __future__ import annotations

import re

from core.parcours import charger_parcours, substituer_jetons

_charge = charger_parcours("heberger_proches")
assert _charge is not None, "le parcours heberger_proches doit se charger"
PARCOURS, FAKE_ETAT, FAKE_CHECKS = _charge
_ETAPES = {e.etape_id: e for e in PARCOURS.etapes}

_INSTALLS = ("mumble", "gotosocial", "minecraft")

_JETONS = {
    "__USER__": "yannis",
    "__HOST__": "192.168.1.50",
    "__STACKS_DIR__": "/opt/stacks",
    "__BACKUP_DIR__": "/srv/backups",
    "__ALEA__": "deadbeefdeadbeef",
}


def _shells(etape) -> list[str]:
    return [c.shell for c in etape.commandes]


def _composes(etape) -> list[str]:
    """Le YAML des composes du parcours.

    Depuis le passage en parcours « avancé », les composes sont fournis en
    `BlocAColler` (l'utilisateur les colle dans Dockge), plus par heredoc. On lit
    donc les deux : le contenu des blocs, et — au cas où — un éventuel heredoc.
    """
    textes = [b.contenu for b in etape.blocs]
    textes += [s for s in _shells(etape) if "cat > " in s and "EOF" in s]
    return textes


_TOUS_SHELLS = [s for e in PARCOURS.etapes for s in _shells(e)]
_TOUS_COMPOSES = [c for e in PARCOURS.etapes for c in _composes(e)]


# ============================================================================
#                          CHARGEMENT ET STRUCTURE
# ============================================================================
def test_le_parcours_se_charge_avec_des_ids_uniques():
    ids = [e.etape_id for e in PARCOURS.etapes]
    assert len(ids) == len(set(ids)), "des étapes partagent le même etape_id"
    assert ids == [
        "comprendre", "prerequis", "responsabilites",
        "mumble_prep", "mumble", "gotosocial", "minecraft",
        "sauvegardes", "bilan",
    ]


def test_categorie_installation():
    assert PARCOURS.categorie == "installation"


def test_toutes_les_etapes_sont_optionnelles():
    for etape in PARCOURS.etapes:
        assert etape.optionnelle is True, f"{etape.etape_id} devrait être optionnelle"


def test_les_installations_requierent_responsabilites():
    for eid in _INSTALLS + ("sauvegardes",):
        assert _ETAPES[eid].requiert == ("responsabilites",), eid


def test_les_etapes_manuelles_nont_aucune_commande():
    for etape in PARCOURS.etapes:
        if etape.type == "manuelle":
            assert etape.commandes == (), f"{etape.etape_id} : manuelle mais a des commandes"


# ============================================================================
#            INSCRIPTION FERMÉE — LA DÉCISION STRUCTURANTE, TESTÉE
# ============================================================================
def test_gotosocial_ferme_les_inscriptions():
    compose = _composes(_ETAPES["gotosocial"])[0]
    assert "GTS_ACCOUNTS_REGISTRATION_OPEN=false" in compose


def test_minecraft_impose_la_liste_blanche():
    compose = _composes(_ETAPES["minecraft"])[0]
    assert "ENFORCE_WHITELIST=TRUE" in compose
    assert re.search(r"WHITELIST=\S", compose)


def test_mumble_est_protege_par_mot_de_passe():
    compose = _composes(_ETAPES["mumble"])[0]
    assert "serverpassword=__ALEA__" in compose


def test_aucune_inscription_ouverte_nulle_part():
    """Aucun compose n'active une inscription publique, quelle qu'en soit la forme."""
    ouvertures = (
        "REGISTRATION_OPEN=true",
        "registration_enabled: true",
        "enable_registration: true",
        "accounts-registration-open: true",
        "ENFORCE_WHITELIST=FALSE",
    )
    blob = "\n".join(_TOUS_COMPOSES)
    for motif in ouvertures:
        assert motif not in blob, f"inscription ouverte détectée : {motif}"


# ============================================================================
#                    RESPONSABILITÉS : ÉTAPE SENSIBLE ET COMPLÈTE
# ============================================================================
def test_responsabilites_est_un_engagement_pas_une_confirmation():
    # « C'est fait » vaut accord ; pas de fenêtre de risque (02/01/2027).
    assert _ETAPES["responsabilites"].sensible is False
    assert _ETAPES["responsabilites"].type == "manuelle"


def test_responsabilites_enonce_les_points_cles():
    txt = _ETAPES["responsabilites"].explication.lower()
    assert "données des autres" in txt or "leurs données" in txt
    assert "sauvegarde" in txt
    assert "domaine" in txt          # identité liée au domaine
    assert "modération" in txt
    assert "fédération" in txt


# ============================================================================
#                    MESSAGES PÉDAGOGIQUES SPÉCIFIQUES
# ============================================================================
def test_comprendre_mentionne_que_discord_ne_s_auto_heberge_pas():
    txt = _ETAPES["comprendre"].explication
    assert "Discord" in txt
    assert "s'auto-héberge" in txt or "s'auto-hébergent" in txt


def test_gotosocial_previent_du_domaine_definitif():
    txt = _ETAPES["gotosocial"].explication.lower()
    assert "définitiv" in txt or "migration" in txt
    assert "identité" in txt


def test_chaque_installation_repond_aux_quatre_questions():
    """À quoi ça sert / ce que ça remplace / ce que ça coûte / pourquoi s'en passer."""
    for eid in _INSTALLS:
        txt = _ETAPES[eid].explication.lower()
        assert "à quoi ça sert" in txt
        assert "remplace" in txt
        assert "coûte" in txt
        assert "s'en passer" in txt


# ============================================================================
#                 SECRETS : AUCUN MOT DE PASSE EN DUR
# ============================================================================
def test_aucun_mot_de_passe_en_dur():
    for ligne in "\n".join(_TOUS_COMPOSES).splitlines():
        if re.search(r"(?i)password=", ligne):
            assert "__ALEA__" in ligne, f"mot de passe en dur : {ligne.strip()}"


def test_images_epinglees_et_redemarrage():
    images = re.findall(r"image:\s*(\S+)", "\n".join(_TOUS_COMPOSES))
    assert images, "aucune image dans les composes"
    for image in images:
        assert ":" in image and not image.endswith(":latest"), f"image mal épinglée : {image}"
    blob = "\n".join(_TOUS_COMPOSES)
    assert blob.count("image:") == blob.count("restart: unless-stopped")


# ============================================================================
#         TEST DE TON — LES RESPONSABILITÉS NE SONT PAS DUPLIQUÉES
# ============================================================================
def test_les_mises_en_garde_restent_dans_l_etape_dediee():
    """Les mots-clés « responsabilité / juridique / signalement / hébergeur » ne
    doivent apparaître QUE dans `responsabilites` (et le bilan, qui recadre le
    passage au public). Ailleurs, le ton reste neutre — pas d'accumulation."""
    mots_lourds = ("juridique", "signalement", "illicite", "modération")
    exemptees = {"responsabilites", "bilan"}
    for etape in PARCOURS.etapes:
        if etape.etape_id in exemptees:
            continue
        textes = " ".join(filter(None, [
            etape.explication, etape.essentiel, etape.aller_plus_loin,
            etape.aide_echec, etape.bilan,
        ])).lower()
        for mot in mots_lourds:
            assert mot not in textes, (
                f"{etape.etape_id} : mise en garde « {mot} » hors de l'étape dédiée"
            )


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
        # Étapes « à coller » (manuelle + blocs) : l'utilisateur déploie dans Dockge,
        # rien ne s'exécute ni ne devient vert en --fake — on les saute, comme le
        # fait le catalogue pour Paperless.
        if etape.type == "manuelle" and etape.blocs:
            continue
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
