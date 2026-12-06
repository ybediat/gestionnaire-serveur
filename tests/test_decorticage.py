"""Tests de core/decorticage.py et du dictionnaire parcours/decorticage.py (13/10/2026).

Logique pure, sans Qt : découpage d'une commande, choix de l'explication selon
le programme, explication des lignes d'un fichier, et garde-fous anti-dérive
(une explication propre qui ne correspond plus à rien dans sa commande ou son
fichier est un texte mort).
"""
from __future__ import annotations

import re

import pytest

from core.decorticage import (
    decortiquer,
    decouper_commande,
    expliquer_lignes,
    langage_du_fichier,
    mots_expliques,
)
from core.parcours import charger_parcours, commande_ecrire_fichier_sudo, pages_fiche
from parcours.decorticage import LIGNES, MOTS


def _explication(shell: str, mot: str, **kw) -> str:
    return next(e for m, e in decortiquer(shell, **kw) if m == mot)


# ── Découpage ───────────────────────────────────────────────────────────────
@pytest.mark.parametrize("shell", [
    "sudo apt-get -y upgrade",
    "cd /opt/dockge && sudo docker compose up -d",
    "sudo ufw allow 443/tcp comment 'NPM HTTPS'",
    "sudo sh -c 'for r in a b; do echo \"$r\"; done'",
    "echo 'jamais refermée",
    "  deux  blancs\tet tabulation ",
])
def test_le_decoupage_ne_perd_rien(shell):
    assert "".join(decouper_commande(shell)) == shell


def test_un_script_entre_apostrophes_reste_d_un_seul_tenant():
    morceaux = [m for m in decouper_commande("sudo sh -c 'a; b && c'") if not m.isspace()]
    assert morceaux == ["sudo", "sh", "-c", "'a; b && c'"]


# ── Explication selon le programme ──────────────────────────────────────────
def test_une_option_depend_de_son_programme():
    """`-d` n'a pas le même sens pour `install` et pour `docker compose up`."""
    assert "dossier" in _explication("sudo install -m 0755 -d /x", "-d")
    assert "arrière-plan" in _explication("sudo docker compose up -d", "-d")


def test_le_programme_change_apres_un_operateur():
    d = dict(decortiquer("cd /opt/x && sudo docker compose up -d"))
    assert d["&&"] and d["cd"] and d["compose"]


def test_un_argument_s_explique_par_sa_place():
    """`docker` après `usermod -aG` est un groupe ; `curl` après
    `apt-get install` est un paquet, pas le programme qui télécharge."""
    assert "groupe" in _explication('sudo usermod -aG docker "$USER"', "docker")
    assert "outil" in _explication("sudo apt-get install -y curl", "curl")
    assert "paquet" in _explication("sudo apt-get install -y inconnu", "inconnu")


def test_les_explications_propres_l_emportent():
    propres = (("-y", "Explication propre."),)
    assert _explication("sudo apt-get -y upgrade", "-y", propres=propres) == "Explication propre."


def test_formes_reconnues_sans_dictionnaire():
    assert "443" in _explication("sudo ufw allow 443/tcp", "443/tcp", mots={})
    assert "variable" in _explication("A=1 sh x", "A=1", mots={})
    assert "script" in _explication("sudo sh -c 'x'", "'x'", mots={})


def test_mots_expliques_sans_doublon_ni_blanc():
    couples = mots_expliques(decortiquer("sudo apt-get update && sudo apt-get upgrade"))
    assert ("sudo", MOTS["sudo"]) in couples
    assert len([c for c in couples if c[0] == "sudo"]) == 1
    assert all(m.strip() for m, _ in couples)


# ── Lignes de fichier ───────────────────────────────────────────────────────
def test_ligne_de_port_limitee_au_serveur():
    lignes = dict(expliquer_lignes("ports:\n  - 127.0.0.1:5001:5001\n  - 80:80\n"))
    assert "que sur le serveur" in lignes["  - 127.0.0.1:5001:5001"]
    assert "toutes" in lignes["  - 80:80"]


def test_les_regles_s_additionnent_et_l_annotation_propre_l_emporte():
    lignes = dict(expliquer_lignes("  - /var/run/docker.sock:/var/run/docker.sock:ro\n"))
    texte = lignes["  - /var/run/docker.sock:/var/run/docker.sock:ro"]
    assert "socket Docker" in texte and "lecture seule" in texte
    propre = dict(expliquer_lignes("image: x\n", annotations=(("image:", "À moi."),)))
    assert propre["image: x"] == "À moi."


def test_langage_du_fichier():
    assert langage_du_fichier("/opt/stacks/x/compose.yaml") == "yaml"
    assert langage_du_fichier("/etc/fail2ban/jail.local") == "ini"
    assert langage_du_fichier("/etc/x") == ""


# ── Le dictionnaire lui-même ────────────────────────────────────────────────
def test_dictionnaire_bien_forme():
    for cle, texte in MOTS.items():
        assert cle == cle.strip() and "  " not in cle, cle
        assert texte.strip() and "\n" not in texte, cle
    for motif, texte in LIGNES:
        re.compile(motif)
        assert texte.strip() and "\n" not in texte, motif


# ── Écriture de fichier et fiche en lecture ─────────────────────────────────
def test_ecrire_un_fichier_garde_chemin_et_contenu_a_part():
    cmd = commande_ecrire_fichier_sudo("/etc/x.conf", "a = 1\n", annotations=(("a", "A."),))
    assert cmd.fichier == "/etc/x.conf" and cmd.contenu_fichier == "a = 1\n"
    assert cmd.annotations == (("a", "A."),)
    assert cmd.shell.startswith("sudo sh -c ")
    assert cmd.legende  # une légende par défaut, jamais vide


def test_la_fiche_montre_le_fichier_en_clair():
    from parcours.base_saine import get_parcours
    pages = dict(pages_fiche(get_parcours()))
    page = next(corps for titre, corps in pages.items() if "fail2ban" in titre)
    assert "Fichier écrit : `/etc/fail2ban/jail.local`" in page
    assert "backend = systemd" in page
    assert "cat >" not in page


# ── Garde-fous anti-dérive sur tous les parcours chargés ───────────────────
def _commandes_de_tous_les_parcours():
    from parcours import PARCOURS_IDS
    for pid in PARCOURS_IDS:
        charge = charger_parcours(pid)
        if charge is None:
            continue
        parcours = charge[0]
        for etape in parcours.etapes:
            for cmd in etape.commandes:
                yield parcours.parcours_id, etape, cmd


def test_chaque_mot_propre_figure_dans_sa_commande():
    for pid, etape, cmd in _commandes_de_tous_les_parcours():
        mots = {m for m in decouper_commande(cmd.shell) if not m.isspace()}
        for mot, _ in cmd.decortique:
            assert mot in mots, f"{pid}/{etape.etape_id} : « {mot} » absent de la commande"


def test_chaque_annotation_figure_dans_son_fichier():
    for pid, etape, cmd in _commandes_de_tous_les_parcours():
        for fragment, _ in cmd.annotations:
            assert fragment in cmd.contenu_fichier, (
                f"{pid}/{etape.etape_id} : « {fragment} » absent de {cmd.fichier}"
            )


def test_un_script_lisible_n_est_donne_qu_a_une_commande():
    for pid, etape, cmd in _commandes_de_tous_les_parcours():
        if cmd.lisible:
            assert not cmd.fichier, f"{pid}/{etape.etape_id} : fichier ET script lisible"
