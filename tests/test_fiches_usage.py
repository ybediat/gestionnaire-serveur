"""tests/test_fiches_usage.py — invariants des fiches d'usage (brique 25).

Tests de DONNÉES (aucun Qt). Les garde-fous globaux de la brique 12/34 (un seul
sudo par commande, aucune commande interdite, complétude fake, légende sur une
ligne) couvrent déjà ces fiches via `tests/test_parcours.py`, puisqu'elles sont
chargées par `charger_tous_les_parcours`. Ici on verrouille ce qui est propre aux
fiches d'usage :

  * ce sont bien des parcours de catégorie « usage », courts et pédagogiques ;
  * chaque étape explique VRAIMENT quelque chose (explication substantielle) ;
  * aucune fiche n'apprend à changer le port SSH côté serveur — c'est une règle
    (l'encadré de `usage_box` : ça se fait côté box), pas une intention ;
  * `usage_box` tient le discours honnête sur le port SSH (« ce n'est pas une
    protection ») : le point où la tentation d'édulcorer est la plus forte.
"""
from __future__ import annotations

import re

from core.parcours import charger_parcours

# Identifiants des fiches d'usage (doivent être dans parcours.PARCOURS_IDS).
FICHES = [
    "usage_npm",
    "usage_pangolin",
    "usage_box",
    "usage_nextcloud",
    "usage_uptime_kuma",
    "usage_dockge",
    "perte_du_pc",          # brique 66 — jumelle PC de reprise_sinistre
]

_CHARGES = {fid: charger_parcours(fid) for fid in FICHES}


def _toutes_commandes(etape) -> list[str]:
    """Toute chaîne shell d'une étape (check, condition, vérif, commandes)."""
    textes = [etape.check, etape.condition, etape.verification]
    textes += [c.shell for c in etape.commandes]
    return [t for t in textes if t]


# ============================================================================
#                       CHARGEMENT & STRUCTURE
# ============================================================================
def test_toutes_les_fiches_se_chargent():
    for fid, charge in _CHARGES.items():
        assert charge is not None, f"la fiche {fid} doit se charger"


def test_ids_uniques_et_conformes():
    ids = [charge[0].parcours_id for charge in _CHARGES.values()]
    assert len(ids) == len(set(ids)), "identifiants de fiche en double"
    for fid, charge in _CHARGES.items():
        assert charge[0].parcours_id == fid


def test_categorie_usage():
    for fid, charge in _CHARGES.items():
        assert charge[0].categorie == "usage", f"{fid} n'est pas en catégorie usage"


def test_fiches_courtes():
    """Une fiche se lit en cinq minutes : 3 à 10 étapes (au-delà, c'est une install)."""
    for fid, charge in _CHARGES.items():
        n = len(charge[0].etapes)
        assert 3 <= n <= 10, f"{fid} : {n} étapes (attendu 3 à 10)"


# ============================================================================
#                       QUALITÉ PÉDAGOGIQUE
# ============================================================================
def test_chaque_etape_explique_vraiment():
    """Une fiche pédagogique dont une étape n'explique rien est un bug."""
    for fid, charge in _CHARGES.items():
        for etape in charge[0].etapes:
            assert etape.explication, f"{fid}/{etape.etape_id} : explication vide"
            assert len(etape.explication) > 200, (
                f"{fid}/{etape.etape_id} : explication trop courte "
                f"({len(etape.explication)} car., attendu > 200)"
            )


def test_usage_pangolin_explique_avant_de_donner_les_clics_sans_numero_de_brique():
    """La fiche Pangolin sépare les concepts du mode opératoire et ne dépend
    jamais de la position mouvante d'un parcours dans le catalogue."""
    parcours = _CHARGES["usage_pangolin"][0]
    sections = [etape.section for etape in parcours.etapes]
    dernier_concept = max(
        i for i, section in enumerate(sections)
        if section == "Comprendre la logique technique"
    )
    premier_clic = min(
        i for i, section in enumerate(sections)
        if section == "Cliquer dans Pangolin"
    )
    assert dernier_concept < premier_clic

    textes = [parcours.description]
    for etape in parcours.etapes:
        textes.extend((
            etape.titre,
            etape.essentiel,
            etape.explication,
            etape.aller_plus_loin,
            etape.aide_echec,
            etape.bilan,
        ))
        for bloc in etape.blocs:
            textes.extend((bloc.destination, bloc.explication, bloc.contenu))
    assert not re.search(
        r"\b(?:brique|parcours)\s+n?[°o]?\s*\d+",
        "\n".join(textes),
        flags=re.IGNORECASE,
    )


# ============================================================================
#         AUCUN CHANGEMENT DE PORT SSH / sshd_config CÔTÉ SERVEUR
# ============================================================================
def test_aucune_commande_ne_touche_sshd_config_ni_le_port_ssh():
    """Le changement de port SSH se fait côté box, jamais côté serveur (règle 25)."""
    interdits = [r"sshd_config", r"\bPort\s+\d+", r"\bsshd\b"]
    for fid, charge in _CHARGES.items():
        for etape in charge[0].etapes:
            for cmd in _toutes_commandes(etape):
                for motif in interdits:
                    assert not re.search(motif, cmd), (
                        f"{fid}/{etape.etape_id} : commande touchant SSH « {cmd} »"
                    )


# ============================================================================
#         usage_box : DISCOURS HONNÊTE SUR LE PORT SSH (NE PAS ÉDULCORER)
# ============================================================================
def test_usage_box_dit_que_le_port_ssh_ne_protege_pas():
    parcours = _CHARGES["usage_box"][0]
    etape = next(
        (e for e in parcours.etapes if "ssh" in e.etape_id and "port" in e.etape_id),
        None,
    )
    assert etape is not None, "l'étape « port SSH » de usage_box est introuvable"
    texte = (etape.essentiel + " " + etape.explication).lower()
    assert "ce n'est pas une protection" in texte or "n'est pas une protection" in texte, (
        "usage_box doit dire clairement que le port non standard n'est PAS une "
        "protection (discours honnête imposé par la brique 25)"
    )


# ============================================================================
#         usage_box : ddclient S'INSTALLE, N'ÉCRIT PAS SA CONFIG
# ============================================================================
def test_usage_box_ddclient_ninstalle_que_le_paquet():
    """L'étape ddclient (déplacée du catalogue) installe le paquet mais n'écrit
    aucun secret DDNS : /etc/ddclient.conf reste manuel, hors de l'appli (règle 25).
    L'exemple DuckDNS vit dans l'explication (texte pédagogique), jamais dans une
    commande exécutée."""
    parcours = _CHARGES["usage_box"][0]
    etape = next(
        (e for e in parcours.etapes if e.etape_id == "installer_ddclient"), None
    )
    assert etape is not None, "l'étape ddclient de usage_box est introuvable"
    for cmd in _toutes_commandes(etape):
        assert "ddclient.conf" not in cmd, (
            "l'appli ne doit pas écrire /etc/ddclient.conf — la config reste manuelle"
        )
        assert "login=" not in cmd and "password=" not in cmd, (
            "aucun identifiant DDNS ne doit passer par une commande exécutée"
        )


# ============================================================================
#   usage_dockge : RETIRER UNE APPLICATION EST UNE CHECKLIST (brique 65)
# ============================================================================
def test_usage_dockge_explique_le_retrait_complet():
    """L'appli ne PEUT PAS automatiser une désinstallation (`rm -r` et
    `down -v` lui sont interdits hors du test de restauration) : la fiche est
    donc le seul endroit où la méthode existe. Une trace qui disparaît de la
    liste, c'est un port resté ouvert ou une sauvegarde qui échoue chaque nuit
    sans que personne ne sache pourquoi.
    """
    etape = next(
        e for e in _CHARGES["usage_dockge"][0].etapes
        if e.etape_id == "retirer_une_stack"
    )
    assert etape.type == "manuelle"
    assert etape.commandes == (), "l'appli ne joue jamais une désinstallation"
    texte = " ".join([etape.essentiel, etape.explication, etape.bilan])
    for trace in ("volume", "image", "NPM", "pare-feu", "DNS", "Uptime Kuma",
                  "sauvegarde", "Mes applications"):
        assert trace in texte, f"trace absente de la checklist : {trace}"


def test_usage_dockge_bloc_de_verification_est_en_lecture_seule():
    """Le bloc à coller sert à CONSTATER ce qui reste, jamais à supprimer :
    une commande d'écriture ici serait exécutée par un débutant sans filet."""
    etape = next(
        e for e in _CHARGES["usage_dockge"][0].etapes
        if e.etape_id == "retirer_une_stack"
    )
    lecture_seule = {"docker volume ls", "docker images", "docker network ls"}
    assert etape.blocs, "le bloc d'inventaire a disparu"
    contenu = "\n".join(b.contenu for b in etape.blocs)
    for ligne in [l.strip() for l in contenu.splitlines() if l.strip()]:
        assert ligne in lecture_seule, f"commande non lecture-seule : « {ligne} »"
