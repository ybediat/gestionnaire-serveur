"""tests/test_checks_vrais.py — Des vérifications qui disent vrai (12/10/2026).

Un `check` décide si une étape est « déjà faite ». Pour une étape qui déploie une
stack, « le fichier compose existe » ne suffit pas : un `up -d` raté ou une stack
arrêtée restaient au vert. Le check exige maintenant que les conteneurs tournent
(`core.parcours.stack_en_marche`) ; en contrepartie, rejouer l'étape ne doit
jamais écraser un fichier existant — ni le compose modifié depuis, ni surtout un
`.env` dont le secret (`__ALEA__`) est déjà connu de la base de données.
"""
from __future__ import annotations

import re

from core.parcours import charger_parcours, charger_tous_les_parcours, stack_en_marche


def _etapes_qui_deploient():
    for parcours, _, _ in charger_tous_les_parcours():
        for etape in parcours.etapes:
            shells = "\n".join(c.shell for c in etape.commandes)
            if re.search(r"__STACKS_DIR__/[\w.-]+/compose\.yaml up -d", shells) and "cat > " in shells:
                yield parcours.parcours_id, etape, shells


def test_stack_en_marche_compte_chaque_conteneur():
    check = stack_en_marche("nextcloud", "nextcloud", "nextcloud-db")
    assert check.startswith("test -f __STACKS_DIR__/nextcloud/compose.yaml && ")
    assert "{{.State.Running}}" in check
    assert "nextcloud nextcloud-db" in check
    assert check.endswith("-eq 2")
    assert check.count("sudo") == 1


def test_toute_etape_qui_deploie_verifie_que_ses_conteneurs_tournent():
    """Exception assumée : une étape qui réécrit volontairement un compose déjà
    vérifié par une étape précédente (historique Glances)."""
    for pid, etape, _ in _etapes_qui_deploient():
        if etape.etape_id == "glances_historique_serveur":
            continue
        assert etape.check and "{{.State.Running}}" in etape.check, f"{pid}/{etape.etape_id}"


def test_rejouer_une_etape_n_ecrase_aucun_fichier_existant():
    """Chaque écriture d'une étape à check « en marche » est protégée
    (`ecraser=False` → `if [ -e … ]; then exit 0; fi`)."""
    for pid, etape, _ in _etapes_qui_deploient():
        if "{{.State.Running}}" not in (etape.check or ""):
            continue
        for commande in etape.commandes:
            if "cat > " in commande.shell:
                assert "then exit 0; fi" in commande.shell, (
                    f"{pid}/{etape.etape_id} : {commande.shell[:80]}"
                )


def test_mises_a_jour_automatiques_lues_dans_la_configuration_effective():
    """L'ancien `grep -q '1'` passait avec `Unattended-Upgrade "0"`."""
    parcours, _, _ = charger_parcours("base_saine")
    etape = next(e for e in parcours.etapes if e.etape_id == "maj_auto")
    assert "apt-config dump" in etape.check
    assert 'Unattended-Upgrade \\"1\\";' in etape.check or 'Unattended-Upgrade "1";' in etape.check
    assert "Update-Package-Lists" in etape.check
    assert "unattended-upgrades" in etape.check and "ok installed" in etape.check
    assert "grep -q '1'" not in etape.check
