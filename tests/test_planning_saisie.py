"""Onglet Planning : une saisie pas encore installée ne se perd pas."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

pytest.importorskip("PySide6")

from modules.planificateur import PlanificateurPage


class _Champ:
    """Case, compteur ou texte : seule sa valeur compte ici."""

    def __init__(self, valeur):
        self.v = valeur

    def isChecked(self):
        return self.v

    value = text = isChecked

    def setChecked(self, valeur):
        self.v = valeur

    setValue = setText = setChecked


def _page(host="a"):
    page = SimpleNamespace(
        _config={"host": host}, _reglages_charges=None,
        _day_checks={1: _Champ(True), 2: _Champ(False)},
        _source_checks={"wiki": _Champ(False)},
        _hour_spin=_Champ(3), _minute_spin=_Champ(0), _kuma_url_input=_Champ(""))
    page._etat_champs = lambda: PlanificateurPage._etat_champs(page)
    page._reglages_charges = page._etat_champs()
    return page


def test_saisie_retrouvee_puis_remise():
    page = _page()
    assert PlanificateurPage._saisie_non_installee(page) == {}
    page._hour_spin.v, page._day_checks[2].v, page._source_checks["wiki"].v = 5, True, True
    saisie = PlanificateurPage._saisie_non_installee(page)
    assert saisie == {"heure": 5, ("jour", 2): True, ("source", "wiki"): True}
    neuve = _page()
    neuve._source_checks = {}          # application retirée entre-temps
    PlanificateurPage._remettre_saisie(neuve, saisie)
    assert neuve._hour_spin.v == 5 and neuve._day_checks[2].v is True


def test_saisie_d_un_autre_serveur_abandonnee():
    page = _page()
    page._hour_spin.v = 5
    page._config["host"] = "b"
    assert PlanificateurPage._saisie_non_installee(page) == {}
