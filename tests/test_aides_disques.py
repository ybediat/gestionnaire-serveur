"""Infobulles des boutons de l'onglet Disques (27/11/2026, demande de Yannis) :
chaque bouton dit ce qu'il fait — vérifié sur les libellés du code source."""
import os
import re

from modules.stockage_disques import aide_bouton


def _libelles():
    chemin = os.path.join(os.path.dirname(os.path.dirname(__file__)),
                          "modules", "stockage_disques.py")
    with open(chemin, encoding="utf-8") as f:
        source = f.read()
    # « self._bouton("Libellé" … » et le tableau des gestes (« ("Monter…", … »).
    libelles = set(re.findall(r'self\._bouton\(\s*f?"([^"{]+)', source))
    libelles |= set(re.findall(r'GESTE_\w+: \("([^"]+)"', source))
    return libelles


def test_chaque_bouton_a_son_infobulle():
    libelles = _libelles()
    assert len(libelles) > 15
    sans = sorted(l for l in libelles if not aide_bouton(l))
    assert not sans, sans


def test_libelles_variables_et_normalisation():
    assert aide_bouton("Explorer /mnt/films") == aide_bouton("Explorer")
    assert aide_bouton("Monter maintenant") != aide_bouton("Monter…")
    assert aide_bouton("Formater… ") == aide_bouton("Formater")
    assert aide_bouton("Inconnu") == ""
