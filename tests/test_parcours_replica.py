"""tests/test_parcours_replica.py — tests de la partie réplica du parcours « postgresql » et du moteur multi-cibles.

Depuis la fusion (13/08/2026), la réplication n'est plus un parcours à part
(`postgresql_replica`) : elle vit dans la partie 2 du parcours « postgresql ».
Ces tests vérifient le **moteur multi-cibles** (deux connexions SSH primaire/réplica)
sur ce parcours fusionné.
"""
from __future__ import annotations

import pytest

from core.parcours import DeroulementParcours, Etape, Parcours, charger_parcours
from core.parcours_fake import FakeParcoursSsh
from core.ssh import CommandResult


class DummyConfig:
    def get(self, key: str, default: str = "") -> str:
        defaults = {
            "stacks_dir": "/opt/stacks",
            "backup_dir": "/opt/backups",
        }
        return defaults.get(key, default)


class SshSync:
    def __init__(self, defaut: int = 0):
        self.defaut = defaut
        self.executees: list[tuple[str, str | None]] = []

    def run_async(self, cmd, on_done, timeout=60, input_data=None):
        self.executees.append((cmd, input_data))
        on_done(CommandResult(self.defaut, "", "", 0.0))


def test_charger_postgresql_avec_replica():
    # Depuis la fusion, la réplication vit dans le parcours « postgresql » (partie 2).
    res = charger_parcours("postgresql")
    assert res is not None
    parcours, fake_etat, fake_checks = res
    assert isinstance(parcours, Parcours)
    assert parcours.parcours_id == "postgresql"
    # + "postgres_backup" (brique 47) + "essai_tunnel_replica" (29/08/2026).
    assert len(parcours.etapes) == 22
    # La partie réplica est bien présente et multi-cible.
    ids = {e.etape_id for e in parcours.etapes}
    assert {"jalon_replica", "installer_tunnel", "bootstrap_pg_basebackup"} <= ids
    assert any(e.cible == "replica" for e in parcours.etapes)
    assert len(fake_etat) > 0
    assert len(fake_checks) > 0


def test_substitutions_multicibles():
    res = charger_parcours("postgresql")
    assert res is not None
    parcours, fake_etat, fake_checks = res

    config = DummyConfig()
    ssh_p = FakeParcoursSsh(fake_etat, fake_checks, config)
    ssh_r = FakeParcoursSsh(fake_etat, fake_checks, config)

    engine = DeroulementParcours(
        parcours,
        {"primaire": ssh_p, "replica": ssh_r},
        config,
        user={"primaire": "root", "replica": "root"},
        host={"primaire": "192.168.1.50", "replica": "192.168.1.51"},
    )

    etapes = {e.etape_id: e for e in parcours.etapes}

    def cmds(eid: str) -> str:
        return "\n".join(engine.commandes_affichees(etapes[eid]))

    # La réplication passe par un TUNNEL : pg_hba autorise `samenet` (la connexion
    # arrive par le réseau Docker interne), jamais l'IP réseau du réplica.
    hba = cmds("autoriser_replication_hba")
    assert "samenet" in hba
    assert "192.168.1.51" not in hba

    # Le tunnel systemd vise le PRIMAIRE (hôte substitué depuis la cible primaire).
    tunnel = cmds("installer_tunnel")
    assert "pgtunnel@192.168.1.50" in tunnel

    # Le clone passe par le tunnel local (127.0.0.1:15432), PAS par l'IP du
    # primaire, et reçoit le secret de réplication partagé (24 caractères) par
    # son ENTRÉE STANDARD, jamais dans la commande affichée (13/10/2026).
    boot = cmds("bootstrap_pg_basebackup")
    assert "127.0.0.1 -p 15432" in boot
    assert "192.168.1.50" not in boot
    secret = engine._replica_password
    assert len(secret) == 24
    assert secret not in boot
    commande = etapes["bootstrap_pg_basebackup"].commandes[0]
    _cmd, entree = engine._preparer(
        commande.shell, "bootstrap_pg_basebackup", commande.entree
    )
    assert entree is not None and entree.rstrip("\n").endswith(secret)


def test_deroulement_fake_multicibles():
    res = charger_parcours("postgresql")
    assert res is not None
    parcours, fake_etat, fake_checks = res

    config = DummyConfig()
    ssh_p = SshSync(defaut=0)
    ssh_r = SshSync(defaut=0)

    engine = DeroulementParcours(
        parcours,
        {"primaire": ssh_p, "replica": ssh_r},
        config,
        user={"primaire": "root", "replica": "root"},
        host={"primaire": "192.168.1.50", "replica": "192.168.1.51"},
    )

    # Avant vérification, toutes les étapes sont NON_VERIFIEE
    assert engine.etat("prerequis_docker").value == "non_verifiee"

    # Vérification initiale (synchronisée via SshSync)
    engine.verifier_tout()
    assert engine.etat("prerequis_docker").value in ("a_faire", "deja_fait")
    assert len(ssh_p.executees) > 0
