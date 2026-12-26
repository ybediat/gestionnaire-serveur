"""Tests de donnees du parcours PostgreSQL seul via Docker."""
from __future__ import annotations

import re

from core.parcours import charger_parcours

_charge = charger_parcours("postgresql")
assert _charge is not None, "le parcours postgresql doit se charger"
PARCOURS, FAKE_ETAT, FAKE_CHECKS = _charge
_ETAPES = {e.etape_id: e for e in PARCOURS.etapes}


def _shells(etape) -> list[str]:
    return [c.shell for c in etape.commandes]


def test_les_vingt_deux_etapes_attendues():
    assert [e.etape_id for e in PARCOURS.etapes] == [
        # Partie 1 — installation du primaire.
        "prerequis_docker",
        "deployer_postgres",
        "postgres_backup",
        "verifier_reglages_wal",
        # Acces distant par tunnel SSH (voir tests/test_postgresql_tunnel.py).
        "compte_tunnel",
        "cle_tunnel",
        "sshd_tunnel",
        "role_consultation",
        "essai_tunnel",
        # La couture, puis partie 2 — ajout d'un replica (second serveur).
        "jalon_replica",
        "preparer_tunnel_primaire",
        "creer_role_replication",
        "autoriser_replication_hba",
        "generer_cle_tunnel",
        "autoriser_cle_tunnel",
        # Sonde obligatoire AVANT le service : on n'automatise jamais une
        # authentification qu'on n'a pas vue reussir une fois (incident du
        # 29/08/2026 : cle refusee -> boucle de reconnexion -> ban fail2ban).
        "essai_tunnel_replica",
        "installer_tunnel",
        "preparer_dossier_replica",
        "bootstrap_pg_basebackup",
        "demarrer_replica",
        "verifier_streaming_replication",
        "verifier_etat_standby",
    ]


def test_replica_prepare_wal_sans_ouvrir_le_reseau():
    etape = _ETAPES["deployer_postgres"]
    blob = "\n".join(_shells(etape) + [etape.verification or ""])

    assert "wal_level=replica" in blob
    assert "max_wal_senders=10" in blob
    assert "max_replication_slots=10" in blob
    assert "wal_keep_size=512MB" in blob
    assert "ufw allow 5432" not in blob
    assert "pg_hba.conf" not in blob


def test_prerequis_avant_deploiement():
    ids = [e.etape_id for e in PARCOURS.etapes]
    assert ids.index("prerequis_docker") < ids.index("deployer_postgres")
    assert _ETAPES["deployer_postgres"].requiert == ("prerequis_docker",)


# ------------------------------- déclaration à l'install (brique 47) -------
def test_postgres_backup_declare_le_primaire_pas_le_replica():
    """N'exécute rien sur le serveur : effet 100 % local (backup_sources.json).
    Vise le conteneur PRIMAIRE — jamais le réplica, copie chaude en streaming."""
    from core.backup_sources import valider

    from parcours.postgresql import SPEC_BACKUP_POSTGRES_METIER

    etape = _ETAPES["postgres_backup"]
    assert etape.type == "speciale"
    assert etape.action_id == "declarer_backup_postgres_metier"
    assert etape.requiert == ("deployer_postgres",)
    assert etape.commandes == ()
    assert SPEC_BACKUP_POSTGRES_METIER.base.conteneur == "postgres-metier"
    # Le nom DOIT correspondre au `container_name:` réel du compose (écrit par
    # heredoc, donc présent dans une des commandes de l'étape d'install).
    blob = "\n".join(_shells(_ETAPES["deployer_postgres"]))
    assert "container_name: postgres-metier" in blob
    assert valider([SPEC_BACKUP_POSTGRES_METIER], []) == []


# Marqueurs poses par une ACTION de la page (`poser_marqueur`) et non par une
# commande : l'etape `cle_tunnel` est de type "speciale", elle n'execute rien sur
# le serveur en --fake. Meme dispositif que `cle_ok` du parcours « Base saine ».
_MARQUEURS_POSES_PAR_ACTION = {"tunnel_cle_ok"}


def test_marqueurs_fake_apparies():
    poses = {m for _rx, m in FAKE_ETAT} | _MARQUEURS_POSES_PAR_ACTION
    gardes = {m for _rx, m in FAKE_CHECKS}
    assert gardes <= poses, f"marqueurs gardes jamais poses : {gardes - poses}"


def test_les_marqueurs_daction_correspondent_a_une_etape_speciale():
    """Le garde-fou ci-dessus ne doit pas servir a excuser un marqueur oublie."""
    speciales = {e.action_id for e in PARCOURS.etapes if e.type == "speciale"}
    # "declarer_backup_postgres_metier" (brique 47) : aucun marqueur — effet
    # 100 % local (backup_sources.json), rien d'observable côté serveur, donc
    # aucun `check` distant à faire basculer (voir postgres_backup).
    # "autoriser_cle_replica" est DISTINCTE de "installer_cle_tunnel" : la
    # premiere lit la cle sur le REPLICA par SSH, la seconde cherche celle d'un
    # poste client dans le ~/.ssh de ce PC. Les avoir confondues a coute un acces
    # SSH le 29/08/2026 (mauvaise cle autorisee -> tunnel refuse -> ban fail2ban).
    assert speciales == {
        "installer_cle_tunnel",
        "autoriser_cle_replica",
        "declarer_backup_postgres_metier",
    }
    assert _MARQUEURS_POSES_PAR_ACTION == {"tunnel_cle_ok"}


def test_aucun_check_fake_ne_capte_une_commande_action():
    actions = [s for e in PARCOURS.etapes for s in _shells(e)]
    for motif, marqueur in FAKE_CHECKS:
        for cmd in actions:
            assert not re.search(motif, cmd), (
                f"FAKE_CHECKS {motif!r} ({marqueur}) capte l'action : {cmd[:80]}"
            )


# ── Le mot de passe de replication est un secret VOLATIL (incident 29/08/2026) ──
# `__REPLICA_PASSWORD__` est regenere a chaque construction du moteur, donc a
# chaque reconnexion de l'appli ; le role `replicator`, lui, garde celui avec
# lequel il a ete cree. Un check qui se contentait de constater l'existence du
# role laissait l'etape verte avec un mot de passe perime -> le clone echouait
# sur « password authentication failed for user replicator ». Ces deux tests
# verrouillent le remede : un check qui AUTHENTIFIE, une commande qui REPOSE.
def test_le_role_replication_na_pas_de_check_menteur():
    """Aucun `check` : un mot de passe ne se relit pas, il ne se verifie donc pas.

    Deux checks ont ete essayes et retires le 29/08/2026 :
      1. `SELECT 1 FROM pg_roles WHERE rolname='replicator'` -> ne teste que
         l'existence du role, donc vert avec un mot de passe perime ;
      2. `docker exec ... psql -U replicator -h 127.0.0.1` -> arrive sur les
         lignes `trust` que pg_hba.conf reserve a la loopback, donc vert avec
         N'IMPORTE QUEL mot de passe. Pire que le premier : il avait l'air juste.
    Dans les deux cas l'etape restait « deja faite » et l'ALTER ne tournait pas.
    """
    etape = _ETAPES["creer_role_replication"]
    assert etape.check is None, (
        "un check ici ne peut etre que menteur : soit il teste l'existence du "
        "role, soit il se connecte via une ligne `trust`. L'etape doit se "
        "rejouer a chaque passage."
    )


def test_la_commande_du_role_replication_repose_le_mot_de_passe():
    commande = _ETAPES["creer_role_replication"].commandes[0]
    # Le mot de passe voyage par l'entrée standard, jamais dans la commande.
    assert "__REPLICA_PASSWORD__" not in commande.shell
    blob = commande.entree
    assert "ALTER ROLE replicator" in blob, (
        "sans ALTER, un role deja present garde son ancien mot de passe"
    )
    assert "CREATE ROLE replicator" in blob, "le repli creation doit rester"
    # L'ALTER passe AVANT le CREATE : c'est le cas courant (role deja la).
    assert blob.index("ALTER ROLE replicator") < blob.index("CREATE ROLE replicator")
    # Le bloc `DO $$ ... $$` est sur l'entree standard : aucun shell ne le lit,
    # `$$` n'y est donc jamais remplace par un PID. Il ne doit pas fuir dans
    # la commande elle-meme.
    assert "$$" not in commande.shell


def test_le_flux_de_replication_compte_les_replicas_sans_piege_du_zero():
    """`grep -qv 0` rejetait « 10 » ou « 20 » (toute ligne contenant un 0) : avec
    dix réplicas ou plus, le check échouait à tort. `-x` compare la ligne entière."""
    check = _ETAPES["verifier_streaming_replication"].check
    assert "grep -qvx 0" in check


def test_le_reglage_sshd_et_le_service_du_tunnel_s_affichent_en_clair():
    """Les fichiers écrits par `printf` (réglage SSH) ou par heredoc (service du
    tunnel) gardent chemin et contenu à part : la page les montre en clair."""
    sshd = _ETAPES["sshd_tunnel"].commandes[0]
    assert sshd.fichier.endswith("91-pgtunnel.conf")
    assert "Match all" in sshd.contenu_fichier
    service = _ETAPES["installer_tunnel"].commandes[0]
    assert service.fichier.endswith("pg-replica-tunnel.service")
    assert "RestartSec=300" in service.contenu_fichier


def test_le_clone_lit_le_mot_de_passe_sur_l_entree_standard():
    """`PGPASSWORD=…` dans `docker run -e` se lisait au journal et dans `ps`.
    Le mot de passe arrive maintenant par `read`, et `-e PGPASSWORD` sans
    valeur le passe au conteneur depuis l'environnement."""
    commande = _ETAPES["bootstrap_pg_basebackup"].commandes[0]
    assert commande.entree == "__REPLICA_PASSWORD__\n"
    assert "__REPLICA_PASSWORD__" not in commande.shell
    assert "read -r PGPASSWORD" in commande.shell
    assert "-e PGPASSWORD " in commande.shell


def test_le_moteur_place_le_mot_de_passe_sudo_avant_l_entree_du_programme():
    """Avec sudo, l'entree standard porte d'abord le mot de passe sudo (sa ligne,
    lue octet par octet par `sudo -S`), puis l'entree du programme ; `-k` force
    sudo a lire ce mot de passe meme s'il en a un en cache."""
    from core.parcours import DeroulementParcours

    class _Config:
        def get(self, _cle, defaut=None):
            return {"stacks_dir": "/opt/stacks", "backup_dir": "/srv"}.get(_cle, defaut)

    moteur = DeroulementParcours(PARCOURS, None, _Config(), user="yannis", host="h")
    moteur._sudo_pws["primaire"] = "secret-sudo"
    commande = _ETAPES["role_consultation"].commandes[0]
    cmd, entree = moteur._preparer(commande.shell, "role_consultation", commande.entree)
    assert cmd.startswith("sudo -S -k -p '' docker exec -i ")
    premiere, reste = entree.split("\n", 1)
    assert premiere == "secret-sudo"
    assert reste.startswith("CREATE ROLE consultation LOGIN PASSWORD '")
    assert "__ALEA__" not in reste

    # Compte root : sudo ne lit rien, l'entree part seule au programme.
    moteur_root = DeroulementParcours(PARCOURS, None, _Config(), user="root", host="h")
    cmd, entree = moteur_root._preparer(commande.shell, "role_consultation", commande.entree)
    assert "-S" not in cmd
    assert entree.startswith("CREATE ROLE consultation")
