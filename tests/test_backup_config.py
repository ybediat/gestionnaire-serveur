"""Tests de la brique 30 (sauvegarde de la configuration) — logique pure.

Couvre : construction de la commande d'archive (umask 077, un seul tar SANS
pipe, exclusions, chemins quotés/relatifs, inventaire écrit puis supprimé
fichier par fichier, aucune commande interdite), refus des chemins relatifs ou
contenant « .. » par la validation, round-trip JSON de `ArchiveHoteSpec`, et
outils de lecture (`tar tzf`, extraction d'un membre sur stdout, parsing).
"""
from core import backup_config
from core.backup_config import (
    CHEMINS_SYSTEME,
    EXCLUSIONS_DEFAUT,
    build_archive_config_cmd,
    build_tar_extract_member_cmd,
    build_tar_list_cmd,
    chemins_defaut,
    contient_avertissements_lecture,
    parse_tar_listing,
    stacks_dir_relatif,
)
from core.backup_sources import (
    ArchiveHoteSpec,
    SourceSauvegarde,
    charger,
    enregistrer,
    valider,
)

_CHEMINS = chemins_defaut()


def _cmd(**kwargs):
    args = dict(dest="/mnt/backup/configuration/configuration_TS.tar.gz",
                chemins=_CHEMINS, exclusions=EXCLUSIONS_DEFAUT, inventaire=True)
    args.update(kwargs)
    return build_archive_config_cmd(**args)


# ------------------------------------------------------- commande d'archive
def test_umask_avant_le_tar():
    cmd = _cmd()
    assert "umask 077" in cmd
    assert cmd.index("umask 077") < cmd.index("tar czf")


def test_un_seul_tar_sans_pipe():
    cmd = _cmd()
    assert cmd.count("tar czf") == 1
    # Aucun pipeline : le code retour est celui du tar (durcissement de la 15).
    assert " | " not in cmd


def test_exclusions_et_warning_presents():
    cmd = _cmd()
    for excl in EXCLUSIONS_DEFAUT:
        assert f"--exclude={excl}" in cmd or f"--exclude='{excl}'" in cmd
    assert "--warning=no-file-changed" in cmd
    # Fichier illisible (ex. letsencrypt/ de NPM, propriété de root) : signalé
    # en avertissement mais l'archive n'est pas comptée en échec.
    assert "--ignore-failed-read" in cmd


def test_chemins_relatifs_a_la_racine_et_filtres():
    cmd = _cmd()
    # tar travaille depuis / avec des chemins RELATIFS…
    assert "-C /" in cmd
    assert "etc/docker/daemon.json" in cmd and "/etc/docker/daemon.json'" not in cmd
    # …chacun filtré par un test d'existence (un fichier optionnel absent,
    # ex. daemon.json, ne met pas la sauvegarde en rouge).
    assert '[ -e "/$p" ]' in cmd


def test_inventaire_ecrit_puis_supprime_fichier_par_fichier():
    cmd = _cmd()
    assert "mktemp -d" in cmd
    for nom in backup_config.FICHIERS_INVENTAIRE:
        assert f'"$INV/{nom}"' in cmd          # écrit puis inclus au tar
        assert f'rm -f -- "$INV/{nom}"' in cmd  # supprimé NOMMÉMENT (pas de -r)
    assert "ufw status numbered" in cmd
    assert "apt-mark showmanual" in cmd
    assert "crontab -l" in cmd
    assert "docker ps -a" in cmd
    # Le code de sortie est celui du tar, pas du ménage.
    assert "RC=$?" in cmd and cmd.rstrip().endswith("exit $RC )")


def test_sans_inventaire():
    cmd = _cmd(inventaire=False)
    assert "mktemp -d" in cmd            # (dossier créé puis retiré, inoffensif)
    assert "ufw status" not in cmd
    assert "inventaire.txt" not in cmd


def test_aucune_commande_interdite():
    cmd = _cmd()
    assert "rm -r" not in cmd
    assert "prune" not in cmd
    # Le rm ne porte que sur des chemins nommés du dossier temporaire.
    assert 'rm -f -- "$INV/' in cmd


# --------------------------------- liste blanche des stacks (25/08/2026) ---
def test_sans_stacks_dir_aucun_find():
    """stacks_dir="" (défaut) : script identique à avant cette option."""
    cmd = _cmd()
    assert "find " not in cmd
    assert "--null" not in cmd
    assert "cd /" not in cmd


def test_stacks_dir_liste_blanche_par_nom_pas_par_dossier():
    """La couverture ne dépend plus du nom que l'application donne à SON
    dossier de données — le trou constaté avec le drive du parcours de base
    (`donnees` et `config`, ni `data` ni `db`) : liste noire (exclusions)
    remplacée par une liste blanche (noms de fichiers de config reconnus)."""
    import shlex

    cmd = _cmd(stacks_dir="/opt/stacks")
    assert "cd /" in cmd
    assert "find opt/stacks -maxdepth 2 -type f" in cmd
    for nom in backup_config.NOMS_FICHIERS_STACK:
        assert f"-name {shlex.quote(nom)}" in cmd
    assert "-print0" in cmd
    liste = backup_config.NOM_LISTE_CONFIGS_STACK
    assert f'> "$INV/{liste}" 2>/dev/null' in cmd
    assert f'--null -T "$INV/{liste}"' in cmd
    assert f'rm -f -- "$INV/{liste}"' in cmd
    # Toujours relatif à `/`, comme les chemins système (jamais l'absolu brut).
    assert "find /opt/stacks" not in cmd


# --------------------------------------------- compte non-root (27/07/2026)
def test_sans_sudo_par_defaut():
    """Le défaut sert le script cron de la brique 15, qui ne peut saisir aucun
    mot de passe : lui coller un `sudo` le ferait échouer chaque nuit."""
    assert not _cmd().startswith("sudo")


def test_avec_sudo_enveloppe_le_bloc_entier():
    """Un seul `sudo`, en tête, autour du bloc complet : `preparer_sudo` ne
    réécrit que celui-là, et un `sudo` par ligne réclamerait un terminal."""
    cmd = _cmd(avec_sudo=True)
    assert cmd.startswith("sudo sh -c '")
    assert cmd.count("sudo ") == 1
    # Pas de here-document : `sudo -S` occupe déjà l'entrée standard.
    assert "<<" not in cmd


def test_avec_sudo_le_script_reste_intact_apres_dequotage():
    """Le bloc est quoté par `shlex` : illisible à l'œil, mais c'est bien le
    script d'origine qui arrive à `sh -c`, guillemets des exclusions compris."""
    import shlex

    morceaux = shlex.split(_cmd(avec_sudo=True))
    assert morceaux[:3] == ["sudo", "sh", "-c"]
    # Même script que sans sudo, à la seule ligne `chown` près (juste avant
    # `exit $RC`).
    sans_chown = morceaux[3].split('; [ -n "$SUDO_UID" ]')[0]
    assert sans_chown + "; exit $RC )" == _cmd()


def test_avec_sudo_archive_rendue_a_l_utilisateur():
    """Cas réel (21/10/2026) : l'archive faite sous sudo appartenait à root en
    0600, et le contrôle d'intégrité (lancé sans sudo) échouait en « Permission
    denied » sur une archive pourtant bonne, ensuite proposée à la suppression.
    Elle est rendue à l'utilisateur après le tar, sans toucher au code du tar."""
    import shlex

    script = shlex.split(_cmd(avec_sudo=True))[3]
    dest = "/mnt/backup/configuration/configuration_TS.tar.gz"
    chown = f'[ -n "$SUDO_UID" ] && [ -e {dest} ] && chown "$SUDO_UID:$SUDO_GID" {dest}'
    assert chown in script
    # Après le tar et la capture de son code, avant la sortie.
    assert script.index("RC=$?") < script.index(chown) < script.index("exit $RC")
    # Le mode n'est pas élargi : umask 077 conservé, aucun chmod.
    assert "umask 077" in script and "chmod" not in script
    # Le script cron (sans sudo) n'en a pas besoin : il écrit déjà en tant
    # qu'utilisateur.
    assert "chown" not in _cmd()


# ------------------------------------------------------------- validation
def _source_hote(chemins=None, exclusions=None, stacks_dir="") -> SourceSauvegarde:
    return SourceSauvegarde(
        id="configuration", libelle="Configuration du serveur",
        retention_archive=10,
        archive_hote=ArchiveHoteSpec(
            chemins=_CHEMINS if chemins is None else chemins,
            exclusions=EXCLUSIONS_DEFAUT if exclusions is None else exclusions,
            stacks_dir=stacks_dir,
        ),
    )


def test_valider_source_configuration_correcte():
    assert valider([_source_hote()], []) == []


def test_valider_refuse_chemin_relatif_ou_point_point():
    erreurs = valider([_source_hote(chemins=["opt/stacks"])], [])
    assert any("refusé" in e for e in erreurs)
    erreurs = valider([_source_hote(chemins=["/opt/stacks/../secret"])], [])
    assert any("refusé" in e for e in erreurs)
    erreurs = valider([_source_hote(chemins=["/opt/mes stacks"])], [])
    assert any("refusé" in e for e in erreurs)


def test_valider_exige_chemins_et_exclusions():
    erreurs = valider([_source_hote(chemins=[])], [])
    assert any("chemin hôte" in e for e in erreurs)
    erreurs = valider([_source_hote(exclusions=[])], [])
    assert any("exclusions" in e for e in erreurs)


def test_valider_retention_configuration():
    source = _source_hote()
    source.retention_archive = 0
    assert any("rétention" in e for e in valider([source], []))


def test_valider_stacks_dir_correct():
    assert valider([_source_hote(stacks_dir="/opt/stacks")], []) == []


def test_valider_refuse_stacks_dir_invalide():
    erreurs = valider([_source_hote(stacks_dir="opt/stacks")], [])
    assert any("dossier des stacks refusé" in e for e in erreurs)
    erreurs = valider([_source_hote(stacks_dir="/opt/../secret")], [])
    assert any("dossier des stacks refusé" in e for e in erreurs)
    erreurs = valider([_source_hote(stacks_dir="/opt/mes stacks")], [])
    assert any("dossier des stacks refusé" in e for e in erreurs)


# ------------------------------------------------------------- round-trip JSON
def test_round_trip_archive_hote(tmp_path):
    path = str(tmp_path / "backup_sources.json")
    source = _source_hote()
    enregistrer(path, [source])
    assert charger(path) == [source]


def test_round_trip_archive_hote_avec_stacks_dir(tmp_path):
    path = str(tmp_path / "backup_sources.json")
    source = _source_hote(stacks_dir="/opt/stacks")
    enregistrer(path, [source])
    assert charger(path) == [source]


def test_chemins_defaut():
    """Le dossier des stacks n'en fait plus partie (passé via `stacks_dir`)."""
    assert chemins_defaut() == CHEMINS_SYSTEME


# --------------------------------------- stacks_dir relatif (brique 52, partagé)
def test_stacks_dir_relatif():
    assert stacks_dir_relatif("/opt/stacks") == "opt/stacks"
    assert stacks_dir_relatif("/opt/stacks/") == "opt/stacks"
    assert stacks_dir_relatif("") == ""


def test_stacks_dir_relatif_meme_resultat_que_build_archive_config_cmd():
    # La brique 52 doit retrouver EXACTEMENT le même repère que celui utilisé
    # pour écrire l'archive — sinon elle chercherait au mauvais endroit.
    rel = stacks_dir_relatif("/opt/stacks")
    cmd = _cmd(stacks_dir="/opt/stacks")
    assert f"find {rel}" in cmd


# ------------------------------------------------------------- lecture d'archive
def test_build_tar_list_et_extract():
    assert build_tar_list_cmd("/mnt/b/configuration/c.tar.gz") == \
        "tar tzf /mnt/b/configuration/c.tar.gz"
    cmd = build_tar_extract_member_cmd("/mnt/b/c.tar.gz", "opt/stacks/listmonk/compose.yaml")
    # `-O` : extraction sur STDOUT uniquement — jamais d'écriture côté serveur.
    assert cmd == "tar xzOf /mnt/b/c.tar.gz opt/stacks/listmonk/compose.yaml"


def test_parse_tar_listing_ignore_les_dossiers():
    sortie = "opt/stacks/\nopt/stacks/nextcloud/compose.yaml\n\ninventaire.txt\n"
    assert parse_tar_listing(sortie) == [
        "opt/stacks/nextcloud/compose.yaml", "inventaire.txt",
    ]
    assert parse_tar_listing("") == []


# ------------------------------------- avertissements attendus (sans sudo)
def test_contient_avertissements_lecture_detecte_le_cas_cron_sans_sudo():
    sortie = (
        "tar: opt/stacks/listmonk/.env: Warning: Cannot open: Permission denied\n"
        "tar: etc/ssh/sshd_config.d/50-cloud-init.conf: Warning: Cannot open: "
        "Permission denied\n"
    )
    assert contient_avertissements_lecture(sortie) is True


def test_contient_avertissements_lecture_faux_si_rien_a_signaler():
    assert contient_avertissements_lecture("Archive OK\n") is False
    assert contient_avertissements_lecture("") is False
    # Un « Permission denied » hors tar (ex. un autre programme du journal)
    # ne doit pas déclencher le bandeau, propre à ce cas précis.
    assert contient_avertissements_lecture("psql: Permission denied\n") is False
