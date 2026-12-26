"""Tests du cœur du coffre hors-site (core/coffre_restic.py).

Logique pure : aucune connexion, aucun Qt. Les sorties JSON suivent le format
documenté par restic (075_scripting) ; elles seront recalées sur les vraies
sorties du premier envoi chez Yannis.
"""
import base64
import io
import json
import shlex
import shutil
import subprocess
import tarfile
from datetime import datetime, timedelta, timezone

import pytest

from core import coffre_restic as cr

# --------------------------------------------------------------- jeux d'essai
OPENCLOUD = {
    "id": "opencloud",
    "libelle": "OpenCloud",
    "conteneur": "opencloud",
    "chemins": ["/var/lib/opencloud", "/etc/opencloud"],
    "mode": "arret",
    "bases": [],
}
NEXTCLOUD = {
    "libelle": "Nextcloud",
    "conteneur": "nextcloud",
    "chemins": "/var/www/html/data /var/www/html/config",
    "mode": "maintenance_nextcloud",
    "bases": [{"type": "postgres", "conteneur": "nextcloud-db", "utilisateur": "nextcloud",
               "mdp_env": "POSTGRES_PASSWORD"}],
}
RESUME_BACKUP = "\n".join([
    json.dumps({"message_type": "status", "percent_done": 0.42, "total_files": 10}),
    "avertissement sans JSON",
    json.dumps({
        "message_type": "summary", "files_new": 12, "files_changed": 3,
        "files_unmodified": 1200, "data_added": 52_428_800,
        "data_added_packed": 31_457_280, "total_bytes_processed": 10_737_418_240,
        "total_duration": 754.2, "snapshot_id": "1a2b3c4d5e6f7a8b9c0d",
    }),
])
SNAPSHOTS = json.dumps([
    {"time": "2026-12-18T03:00:05.123456789+01:00", "id": "aaaa1111bbbb2222",
     "paths": ["/var/lib/opencloud"], "hostname": "serveur-principal",
     "tags": ["source:opencloud"]},
    {"time": "2026-12-19T03:00:07.987654321+01:00", "id": "cccc3333dddd4444",
     "paths": ["/var/lib/opencloud"], "hostname": "serveur-principal",
     "tags": ["source:opencloud"]},
    {"time": "2026-12-19T02:00:00Z", "id": "eeee5555ffff6666",
     "paths": ["/nextcloud/postgres-nextcloud-db.sql"], "hostname": "serveur-principal",
     "tags": ["source:nextcloud"]},
])


# Clé publique ed25519 au bon format (longueur, type, 32 octets).
BLOB_ED25519 = base64.b64encode(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20" + bytes(range(32))).decode()


def elements():
    return [cr.element_depuis_dict(OPENCLOUD), cr.element_depuis_dict(NEXTCLOUD)]


# ------------------------------------------------- garde : jamais d'oubli côté A
def test_les_commandes_du_principal_n_oublient_jamais_rien():
    oc, nc = elements()
    commandes = [
        cr.build_init_cmd(), cr.build_snapshots_cmd(), cr.build_snapshots_cmd("opencloud"),
        cr.build_stats_cmd(), cr.build_unlock_cmd(),
        cr.build_backup_dossiers_cmd(oc), cr.build_backup_base_cmd(nc, nc.bases[0]),
    ]
    for commande in commandes:
        mots = shlex.split(commande)
        assert "forget" not in mots and "prune" not in mots
        assert not any(m.startswith("--delete") for m in mots)


@pytest.mark.parametrize("sous_commande", ["forget", "prune", "--delete"])
def test_une_sous_commande_d_oubli_est_refusee(sous_commande):
    with pytest.raises(ValueError):
        cr.commande_restic_hote([sous_commande])
    with pytest.raises(ValueError):
        cr.commande_restic_conteneur([sous_commande])


def test_un_chemin_contenant_prune_reste_accepte():
    cmd = cr.commande_restic_hote(["--json", "backup", "/srv/prune-photos"])
    assert "/srv/prune-photos" in cmd


def test_verifier_commande_principal_sur_un_script():
    with pytest.raises(ValueError):
        cr.verifier_commande_principal("restic forget --keep-last 1")
    with pytest.raises(ValueError):
        cr.verifier_commande_principal("rm -rf /tmp/x")
    assert cr.verifier_commande_principal("restic backup /x") == "restic backup /x"


def test_le_nettoyage_n_existe_que_cote_second_serveur():
    cmd = cr.build_nettoyage_cmd(cr.Retention(), "/srv/coffre", "principal")
    mots = shlex.split(cmd)
    assert "forget" in mots and "--prune" in mots
    # Directement sur les fichiers, jamais à travers rest-server.
    assert "RESTIC_REPOSITORY=/donnees/principal" in mots
    assert "rest:" not in cmd


# ------------------------------------------------------------- secrets
def test_aucun_mot_de_passe_en_argument():
    oc, nc = elements()
    for commande in (cr.build_backup_dossiers_cmd(oc), cr.build_backup_base_cmd(nc, nc.bases[0]),
                     cr.build_snapshots_cmd(), cr.build_ouvrir_tunnel_cmd(cr.CibleCoffre("b.exemple"))):
        assert "RESTIC_PASSWORD=" not in commande
        assert "RESTIC_REST_PASSWORD" not in commande
        assert "--password " not in commande
    # Le mot de passe du dépôt passe par un fichier, celui de rest-server par
    # le fichier d'accès.
    assert "RESTIC_PASSWORD_FILE=" in cr.build_snapshots_cmd()
    assert "--env-file" in cr.build_backup_dossiers_cmd(oc)


def test_mot_de_passe_genere_et_valide():
    mdp = cr.generer_mot_de_passe()
    assert cr.valider_mot_de_passe(mdp) == mdp
    # Recopie avec espaces, majuscules et espace insécable : acceptée.
    recopie = " ".join(mdp[i:i + 8].upper() for i in range(0, 64, 8)).replace(" ", "\u00a0", 2)
    assert cr.valider_mot_de_passe(recopie) == mdp
    for mauvais in ("", "abc", mdp[:-1] + "g", mdp + "0"):
        with pytest.raises(ValueError):
            cr.valider_mot_de_passe(mauvais)


def test_fichier_acces_sans_identifiant_dans_l_url():
    mdp = cr.generer_mot_de_passe()
    contenu = cr.contenu_fichier_acces(cr.CibleCoffre("b.exemple"), mdp)
    lignes = contenu.splitlines()
    assert lignes[0] == f"RESTIC_REPOSITORY=rest:http://127.0.0.1:{cr.PORT_TUNNEL}/principal/"
    assert f"RESTIC_REST_PASSWORD={mdp}" in lignes
    assert "@" not in lignes[0]


def test_ecriture_de_fichier_par_stdin_et_atomique():
    cmd = cr.build_ecrire_fichier_cmd(cr.FICHIER_MDP_DEPOT)
    assert cmd.startswith("umask 077")
    assert "cat > " in cmd and "mv -f" in cmd
    for mauvais in ("", "../x", "a/b", ".cache"):
        with pytest.raises(ValueError):
            cr.build_ecrire_fichier_cmd(mauvais)


def test_les_secrets_ne_se_relisent_jamais():
    for secret in (cr.FICHIER_MDP_DEPOT, cr.FICHIER_ACCES, cr.FICHIER_CLE):
        with pytest.raises(ValueError):
            cr.build_lire_fichier_cmd(secret)
    assert "elements.json" in cr.build_lire_fichier_cmd(cr.FICHIER_ELEMENTS)


def test_detection_du_coffre_sans_lire_de_secret():
    cmd = cr.build_coffre_installe_cmd()
    assert "cat" not in cmd
    # Mot de passe, accès, identité du second serveur, clé du tunnel…
    assert cmd.count("[ -s ") == 4 and cr.FICHIER_CLE in cmd
    # … et binaire restic exécutable : un coffre à moitié posé ne compte pas.
    assert "[ -x " in cmd and cr.BINAIRE in cmd


# --------------------------------------------------------------- tunnel
def test_tunnel_identite_epinglee_et_port_borne():
    cmd = cr.build_ouvrir_tunnel_cmd(cr.CibleCoffre("b.exemple", 2222))
    assert "-p 2222" in cmd
    assert "StrictHostKeyChecking=yes" in cmd and "BatchMode=yes" in cmd
    assert f"HostKeyAlias={cr.ALIAS_CLE_HOTE}" in cmd
    assert f"-L 127.0.0.1:{cr.PORT_TUNNEL}:127.0.0.1:{cr.PORT_REST}" in cmd
    assert "ExitOnForwardFailure=yes" in cmd
    # Le tunnel n'hérite pas du verrou (sinon un script tué le garderait pris).
    assert cmd.endswith("resticdrop@b.exemple 9>&-")
    fermer = cr.build_fermer_tunnel_cmd(cr.CibleCoffre("b.exemple"))
    assert "-O exit" in fermer and fermer.endswith("|| true")


def test_alias_distinct_de_la_copie_rsync():
    from core import backup_distant
    assert cr.ALIAS_CLE_HOTE != backup_distant.ALIAS_CLE_HOTE
    assert cr.UTILISATEUR_TUNNEL != backup_distant.UTILISATEUR_DISTANT_DEFAUT


@pytest.mark.parametrize("hote", ["", "a b", "x@b", "b/c"])
def test_adresse_invalide_refusee(hote):
    with pytest.raises(ValueError):
        cr.build_ouvrir_tunnel_cmd(cr.CibleCoffre(hote))


def test_ligne_authorized_keys_restreinte():
    ligne = cr.ligne_authorized_keys(f"ssh-ed25519 {BLOB_ED25519} commentaire\r\n")
    assert ligne.startswith('restrict,port-forwarding,permitopen="127.0.0.1:8000",command="/bin/false" ')
    assert f"ssh-ed25519 {BLOB_ED25519} coffre-hors-site" in ligne
    with pytest.raises(ValueError):
        cr.ligne_authorized_keys("ssh-rsa AAAA")
    # Contenu abîmé ou d'un autre type : refusé.
    for abime in ('AAAA"x,command="/bin/sh', "AAAAC3NzaC1lZDI1NTE5AAAAIabc",
                  base64.b64encode(b"\x00\x00\x00\x07ssh-rsa" + bytes(40)).decode()):
        with pytest.raises(ValueError):
            cr.ligne_authorized_keys(f"ssh-ed25519 {abime}")


def test_known_hosts_sous_l_alias_du_coffre():
    cles = cr.lire_cles_hote("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl root@b\n")
    assert cr.contenu_known_hosts(cles).startswith(f"{cr.ALIAS_CLE_HOTE} ssh-ed25519 ")


# ------------------------------------------------------------- envois
def test_backup_dossiers_par_le_conteneur():
    oc = elements()[0]
    mots = shlex.split(cr.build_backup_dossiers_cmd(oc, limite_envoi_kio=2048))
    assert mots[:2] == ["docker", "run"]
    assert "--network" in mots and "host" in mots
    assert "opencloud:ro" in mots
    assert cr.IMAGE_RESTIC in mots
    i = mots.index(cr.IMAGE_RESTIC)
    assert mots[i + 1:] == [
        "--json", "--retry-lock", cr.ATTENTE_VERROU,
        "backup", "--host", cr.HOTE_VERSIONS, "--tag", "source:opencloud",
        "--limit-upload", "2048", "/var/lib/opencloud", "/etc/opencloud",
    ]


def test_backup_base_en_flux_sans_compression():
    nc = elements()[1]
    cmd = cr.build_backup_base_cmd(nc, nc.bases[0])
    mots = shlex.split(cmd)
    assert "--stdin-from-command" in mots
    i = mots.index("--")
    assert mots[i + 1:i + 3] == ["sh", "-c"]
    dump = mots[i + 3]
    assert "pg_dumpall" in dump and "docker exec" in dump
    assert "gzip" not in cmd
    assert "nextcloud/postgres-nextcloud-db.sql" in mots
    # Mot de passe lu dans l'environnement DU CONTENEUR, jamais recopié.
    assert "$POSTGRES_PASSWORD" in dump


def test_dump_mariadb():
    base = cr.BaseCoffre(type="mariadb", conteneur="wiki-db", utilisateur="root",
                         mdp_env="MARIADB_ROOT_PASSWORD")
    dump = cr.commande_dump(base)
    assert "mariadb-dump -uroot --all-databases --single-transaction --routines --events" in dump
    assert "MYSQL_PWD" in dump


def test_toujours_le_meme_nom_d_hote():
    # Sans nom fixe, restic ne retrouve pas la version précédente.
    oc, nc = elements()
    for cmd in (cr.build_backup_dossiers_cmd(oc), cr.build_backup_base_cmd(nc, nc.bases[0])):
        mots = shlex.split(cmd)
        assert mots[mots.index("--host") + 1] == cr.HOTE_VERSIONS


def test_versions_epinglees():
    assert cr.IMAGE_RESTIC == "restic/restic:0.20.0"
    assert ":latest" not in cr.IMAGE_REST_SERVER and cr.IMAGE_REST_SERVER.count(":") == 1


# ------------------------------------------------------------- éléments
def test_lecture_des_elements_normalisee():
    texte = json.dumps({"format": 1, "elements": [OPENCLOUD, NEXTCLOUD]}).replace("\n", "\r\n")
    liste, erreurs = cr.lire_elements("\ufeff" + texte)
    assert erreurs == []
    assert [e.id for e in liste] == ["opencloud", "nextcloud"]
    assert liste[1].chemins == ("/var/www/html/data", "/var/www/html/config")
    assert liste[1].bases[0].type == "postgres"


def test_aller_retour_json():
    liste = elements()
    relu, erreurs = cr.lire_elements(cr.ecrire_elements(liste))
    assert erreurs == [] and relu == liste


def test_fichier_vide_ou_absent():
    assert cr.lire_elements("") == ([], [])
    assert cr.lire_elements(None) == ([], [])
    liste, erreurs = cr.lire_elements("{pas du json")
    assert liste == [] and erreurs


def test_element_invalide_ecarte_les_autres_gardes():
    mauvais = dict(OPENCLOUD, id="autre", chemins=["/var/lib/$(reboot)"])
    liste, erreurs = cr.lire_elements(json.dumps([NEXTCLOUD, mauvais, NEXTCLOUD]))
    assert [e.id for e in liste] == ["nextcloud"]
    assert len(erreurs) == 2   # chemin refusé + doublon


@pytest.mark.parametrize("chemin", ["relatif", "/", "/a/../etc", "/a b", "/a'b", "/a$b"])
def test_chemins_refuses(chemin):
    with pytest.raises(ValueError):
        cr.valider_chemin_conteneur(chemin)


def test_chemin_normalise():
    assert cr.valider_chemin_conteneur(" /var//lib/opencloud/ ") == "/var/lib/opencloud"


def test_coherence_d_un_element():
    with pytest.raises(ValueError):
        cr.element_depuis_dict({"libelle": "Vide"})
    with pytest.raises(ValueError):
        cr.element_depuis_dict({"libelle": "X", "conteneur": "x"})       # pas de chemin
    with pytest.raises(ValueError):
        cr.element_depuis_dict({"libelle": "X", "mode": "arret",
                                "bases": [{"type": "postgres", "conteneur": "db"}]})
    # Base dans le conteneur arrêté : impossible à lire.
    with pytest.raises(ValueError):
        cr.element_depuis_dict(dict(OPENCLOUD, bases=[{"type": "postgres", "conteneur": "opencloud"}]))
    with pytest.raises(ValueError):
        cr.element_depuis_dict(dict(OPENCLOUD, mode="inconnu"))


def test_identifiant_tire_du_libelle():
    assert cr.slug_identifiant("Mon Cloud à moi") == "mon-cloud-a-moi"
    element = cr.element_depuis_dict({"libelle": "Base Wiki", "bases": [
        {"type": "MariaDB", "conteneur": "wiki-db"}]})
    assert element.id == "base-wiki" and element.bases[0].type == "mariadb"


# ------------------------------------------------------------- rétention
def test_retention_par_defaut():
    # Par DURÉES (append-only : des versions datées à volonté ne peuvent
    # pas pousser les bonnes dehors) et par série (chemins compris).
    assert cr.arguments_retention(cr.Retention()) == [
        "--group-by", "host,paths,tags", "--keep-tag", "avant-restauration",
        "--keep-within-daily", "7d",
        "--keep-within-weekly", "28d", "--keep-within-monthly", "6m",
    ]


def test_retention_sans_compteur_contournable():
    args = cr.arguments_retention(cr.Retention())
    for option in ("--keep-last", "--keep-daily", "--keep-weekly", "--keep-monthly"):
        assert option not in args
    # Les dossiers et les dumps d'un élément ne partagent jamais un groupe.
    assert "paths" in args[args.index("--group-by") + 1].split(",")


def test_retention_paliers_a_zero_omis():
    args = cr.arguments_retention(cr.Retention(quotidiennes=3, hebdomadaires=0, mensuelles=0))
    assert args == ["--group-by", "host,paths,tags", "--keep-tag", "avant-restauration",
                    "--keep-within-daily", "3d"]


def test_retention_bornee():
    r = cr.valider_retention({"quotidiennes": "0", "minimum": -5, "mensuelles": "abc",
                              "hebdomadaires": 5000})
    assert r == cr.Retention(quotidiennes=1, hebdomadaires=999, mensuelles=6)
    assert cr.valider_retention(None) == cr.Retention()


def test_controle_mensuel_relit_une_partie():
    assert "--read-data-subset=5%" in cr.build_controle_cmd("/srv/coffre", "principal", relecture=True)
    assert "read-data" not in cr.build_controle_cmd("/srv/coffre", "principal")
    with pytest.raises(ValueError):
        cr.build_controle_cmd("/", "principal")


# --------------------------------------------------------- codes de retour
@pytest.mark.parametrize("code,niveau,enregistre", [
    (0, "reussite", True), (3, "info", True), (10, "probleme", False),
    (11, "probleme", False), (12, "probleme", False), (1, "probleme", False),
    (42, "probleme", False), ("x", "probleme", False),
])
def test_codes_de_retour(code, niveau, enregistre):
    message, niv = cr.expliquer_code(code)
    assert niv == niveau and message
    assert cr.envoi_enregistre(code) is enregistre


def test_messages_sans_sortie_brute():
    for code in (0, 3, 10, 11, 12, 130, 99):
        message, _ = cr.expliquer_code(code)
        assert "restic" not in message.lower()


# ------------------------------------------------------------- JSON
def test_resume_d_envoi():
    resume = cr.lire_resume_envoi(RESUME_BACKUP)
    assert resume.fichiers_nouveaux == 12 and resume.fichiers_modifies == 3
    assert resume.octets_ajoutes_stockes == 31_457_280
    assert resume.version == "1a2b3c4d"
    assert cr.libelle_resume(resume) == (
        "30,0 Mo ajoutés au coffre (12 nouveaux fichiers, 3 modifiés) en 12 min 34 s."
    )


def test_resume_absent_si_envoi_echoue():
    assert cr.lire_resume_envoi('{"message_type":"status","percent_done":0.1}') is None
    assert cr.lire_resume_envoi("") is None
    assert cr.libelle_resume(None)


def test_progression():
    assert cr.lire_progression('{"message_type":"status","percent_done":0.4237}') == 42.4
    assert cr.lire_progression('{"message_type":"summary"}') is None
    assert cr.lire_progression("bruit") is None


def test_versions_triees_et_dates():
    versions = cr.lire_versions("avertissement\n" + SNAPSHOTS)
    assert [v.court for v in versions] == ["cccc3333", "eeee5555", "aaaa1111"]
    assert versions[0].element_id == "opencloud"
    assert versions[0].date == datetime(2026, 12, 19, 2, 0, 7, 987654, tzinfo=timezone.utc).astimezone(versions[0].date.tzinfo)
    assert cr.lire_versions("") == [] and cr.lire_versions("[pas") == []


def test_format_de_date():
    date = datetime(2026, 12, 19, 3, 5, tzinfo=timezone.utc)
    texte = cr.formater_date(date)
    assert texte == date.astimezone().strftime("%d/%m/%Y à %H:%M")
    assert texte.startswith("19/12/2026")
    assert cr.formater_date(None) == "date inconnue"


def test_stats():
    stats = cr.lire_stats('{"total_size": 3221225472, "total_uncompressed_size": 5368709120, '
                          '"snapshots_count": 14}')
    assert stats == cr.StatsCoffre(octets=3_221_225_472, octets_non_compresses=5_368_709_120,
                                   versions=14)
    assert cr.taille_lisible(stats.octets) == "3,0 Go"
    assert cr.lire_stats("") is None


def test_durees():
    assert cr.duree_lisible(5) == "5 s"
    assert cr.duree_lisible(754.2) == "12 min 34 s"
    assert cr.duree_lisible(3 * 3600 + 120) == "3 h 02 min"


# ------------------------------------------------- relecture du 19/12/2026
def test_garde_mot_par_mot():
    # Un chemin qui CONTIENT un mot interdit reste accepté…
    for chemin in ("/data/prune", "/srv/forget-me-not"):
        element = cr.element_depuis_dict({"libelle": "X", "conteneur": "x", "chemins": [chemin]})
        assert chemin in cr.build_backup_dossiers_cmd(element)
    # … les vraies commandes d'effacement sont refusées.
    for commande in ("restic forget --keep-last 1", "restic prune", "rm -rf /tmp/x",
                     "rm -fr x", "rm --recursive x", "restic unlock --remove-all",
                     "rsync --delete a b", "true && sh -c 'restic forget'"):
        with pytest.raises(ValueError):
            cr.verifier_commande_principal(commande)
    # `rm -f` d'un fichier et `docker run --rm` restent permis.
    assert cr.verifier_commande_principal("rm -f -- x; docker run --rm img")


@pytest.mark.parametrize("sous_commande", ["key", "rewrite", "tag", "repair", "migrate"])
def test_sous_commandes_qui_reecrivent_refusees(sous_commande):
    with pytest.raises(ValueError):
        cr.commande_restic_hote([sous_commande])
    with pytest.raises(ValueError):
        cr.commande_restic_hote(["unlock", "--remove-all"])


def test_chaque_fabrique_passe_la_garde():
    oc, nc = elements()
    cible = cr.CibleCoffre("b.exemple")
    for commande in (cr.build_preparer_dossier_cmd(), cr.build_backup_dossiers_cmd(oc),
                     cr.build_backup_base_cmd(nc, nc.bases[0]), cr.build_ouvrir_tunnel_cmd(cible),
                     cr.build_fermer_tunnel_cmd(cible), cr.debut_script_verrou()):
        assert cr.verifier_commande_principal(commande) == commande


def test_ancienne_socket_du_tunnel_retiree_avant_ouverture():
    cmd = cr.build_ouvrir_tunnel_cmd(cr.CibleCoffre("b.exemple"))
    debut, _, ouverture = cmd.partition("}; ")
    assert "-O exit" in debut and "rm -f -- " in debut and cr.FICHIER_SOCKET in debut
    assert ouverture.startswith("ssh ") and " -M -S " in ouverture


def test_code_3_dossier_absent_est_un_probleme():
    sortie = ("/etc/opencloud does not exist, skipping\n"
              '{"message_type":"exit_error","code":3,"message":"Warning"}')
    message, niveau = cr.expliquer_code(3, sortie, ("/var/lib/opencloud", "/etc/opencloud"))
    assert niveau == "probleme" and "/etc/opencloud" in message
    assert "/var/lib/opencloud" not in message
    assert cr.chemins_absents(sortie, ("/var/lib/opencloud", "/etc/opencloud")) == ["/etc/opencloud"]
    # Fichier illisible le temps d'une nuit : reste une simple info.
    assert cr.expliquer_code(3, "lecture impossible", ("/var/lib/opencloud",))[1] == "info"
    assert cr.envoi_enregistre(3)


def test_envoi_deja_en_cours():
    assert f"exit {cr.CODE_DEJA_EN_COURS}" in cr.debut_script_verrou()
    assert "flock -n 9" in cr.debut_script_verrou()
    assert cr.expliquer_code(cr.CODE_DEJA_EN_COURS)[1] == "probleme"


def test_retry_lock_sur_les_envois():
    oc, nc = elements()
    for cmd in (cr.build_backup_dossiers_cmd(oc), cr.build_backup_base_cmd(nc, nc.bases[0])):
        mots = shlex.split(cmd)
        assert mots[mots.index("--retry-lock") + 1] == cr.ATTENTE_VERROU


def test_points_de_montage_improbables():
    mots = shlex.split(cr.build_backup_dossiers_cmd(elements()[0]))
    assert f"RESTIC_PASSWORD_FILE={cr.MONTAGE_MDP}" in mots
    assert f"RESTIC_CACHE_DIR={cr.MONTAGE_CACHE}" in mots
    assert not any(m.endswith(":/cache") or ":/mdp-depot" in m for m in mots)


@pytest.mark.parametrize("fraction", [".98765", ".1", ".1234567", ".12345678", ""])
def test_date_quel_que_soit_le_nombre_de_decimales(fraction):
    date = cr._date_restic(f"2026-12-19T03:00:07{fraction}+01:00")
    assert date is not None and date.second == 7


def test_versions_malgre_un_avertissement_avec_crochet():
    sortie = "attention [cache] : reconstruit\n" + SNAPSHOTS
    assert [v.court for v in cr.lire_versions(sortie)] == ["cccc3333", "eeee5555", "aaaa1111"]


def test_chemins_des_versions_non_normalises():
    # NFKC changerait « ﬁ » (ligature) en « fi » : le chemin doit rester tel quel.
    sortie = json.dumps([{"time": "2026-12-19T03:00:00Z", "id": "ab", "paths": ["/srv/\ufb01chiers"],
                          "tags": ["source:x"]}], ensure_ascii=False)
    assert cr.lire_versions(sortie)[0].chemins == ("/srv/\ufb01chiers",)


@pytest.mark.parametrize("valeur,attendu", [
    ("false", False), ("Non", False), (0, False), ("0", False), (False, False),
    ("true", True), ("oui", True), (1, True), (None, True),
])
def test_actif_lu_comme_un_booleen(valeur, attendu):
    brut = dict(OPENCLOUD)
    if valeur is None:
        brut.pop("actif", None)
    else:
        brut["actif"] = valeur
    assert cr.element_depuis_dict(brut).actif is attendu


def _version(heures_avant, chemins=("/var/lib/opencloud",), element="opencloud", maintenant=None):
    return cr.Version(id="x", court="x", date=maintenant - timedelta(hours=heures_avant),
                      element_id=element, chemins=chemins, hote=cr.HOTE_VERSIONS)


def test_anomalies_versions():
    maintenant = datetime(2026, 12, 19, 12, tzinfo=timezone.utc)
    normales = [_version(24 * j + 9, maintenant=maintenant) for j in range(10)]
    normales.append(_version(9, chemins=("/opencloud/postgres-db.sql",), maintenant=maintenant))
    assert cr.anomalies_versions(normales, maintenant) == []
    futur = normales + [_version(-24 * 365, maintenant=maintenant)]
    assert any("futur" in m for m in cr.anomalies_versions(futur, maintenant))
    rafale = normales + [_version(h / 2, maintenant=maintenant) for h in range(10)]
    messages = cr.anomalies_versions(rafale, maintenant)
    assert len(messages) == 1 and "opencloud" in messages[0]


# ---------------------------------------------------------------------------
#                         Pile de l'application (compose, .env)
# ---------------------------------------------------------------------------
def _avec_pile(pile="/opt/stacks/opencloud", **plus):
    brut = {"id": "opencloud", "libelle": "OpenCloud", "conteneur": "opencloud",
            "chemins": ["/etc/opencloud"], "pile": pile}
    brut.update(plus)
    return cr.element_depuis_dict(brut)


def test_pile_aller_retour_et_valeur_par_defaut():
    el = _avec_pile()
    assert el.pile == "/opt/stacks/opencloud"
    assert cr.element_depuis_dict(cr.element_en_dict(el)) == el
    # Un elements.json écrit avant la pile reste lisible : pas de pile.
    ancien = cr.element_en_dict(_avec_pile(""))
    ancien.pop("pile")
    assert cr.element_depuis_dict(ancien).pile == ""


@pytest.mark.parametrize("mauvais", ["relatif", "/opt/../etc", "/opt/avec espace", "/opt/a;b", "/"])
def test_pile_refuse_un_dossier_douteux(mauvais):
    with pytest.raises(ValueError):
        _avec_pile(mauvais)


def test_commande_pile_prend_les_fichiers_de_la_racine_seulement():
    el = _avec_pile()
    commande = cr.commande_pile(el)
    # Lu par un conteneur jetable : un .env de root n'est pas lisible en SSH.
    assert commande.startswith("docker run --rm --network none ")
    assert "source=/opt/stacks/opencloud,target=/pile/opencloud,readonly" in commande
    assert '[ "$#" -gt 0 ]' in commande     # aucun fichier = échec, pas d'archive vide
    envoi = cr.build_backup_pile_cmd(el)
    assert "--stdin-from-command" in envoi and "opencloud/pile.tar.gz" in envoi
    assert cr.verifier_commande_principal(envoi) == envoi


@pytest.mark.skipif(shutil.which("sh") is None, reason="sh absent")
def test_programme_de_la_pile_execute(tmp_path):
    """Le programme lancé dans le conteneur, joué ici sur un vrai dossier :
    fichiers de la racine (cachés compris), ni sous-dossier ni lien."""
    el = _avec_pile()
    dossier = tmp_path / "pile" / "opencloud"
    (dossier / "data").mkdir(parents=True)
    (dossier / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (dossier / ".env").write_text("A=1\n", encoding="utf-8")
    (dossier / "data" / "gros.bin").write_bytes(b"x" * 100)

    def jouer(commande):
        programme = shlex.split(commande)[-1]
        assert programme.startswith("cd /pile && ")
        return subprocess.run(["sh", "-c", programme.replace("cd /pile && ", "", 1)],
                              cwd=tmp_path / "pile", capture_output=True)

    archive = jouer(cr.commande_pile(el))
    assert archive.returncode == 0, archive.stderr
    with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
        assert sorted(tar.getnames()) == ["opencloud/.env", "opencloud/compose.yaml"]
    assert jouer(cr.build_verifier_pile_cmd(el)).returncode == 0
    # Dossier sans fichier : refusé à l'enregistrement comme à l'envoi.
    (dossier / "compose.yaml").unlink()
    (dossier / ".env").unlink()
    assert jouer(cr.build_verifier_pile_cmd(el)).returncode != 0
    assert jouer(cr.commande_pile(el)).returncode != 0


def test_liste_des_applications_envoyee_et_fusionnee():
    envoi = cr.build_backup_liste_cmd()
    assert f"source:{cr.ELEMENT_LISTE}" in envoi and cr.CHEMIN_LISTE in envoi
    assert cr.verifier_commande_principal(envoi) == envoi
    actuel = _avec_pile()
    ancien = _avec_pile("", libelle="Ancien nom")           # même identifiant
    autre = _avec_pile("", id="nextcloud", libelle="Nextcloud")
    complete, ajoutes = cr.fusionner_elements([actuel], [ancien, autre])
    assert complete == [actuel, autre] and ajoutes == [autre]   # rien de remplacé
    with pytest.raises(ValueError):
        _avec_pile(id=cr.ELEMENT_LISTE)                     # identifiant réservé


def test_commande_pile_sans_dossier_refusee():
    with pytest.raises(ValueError):
        cr.commande_pile(_avec_pile(""))


# ---------------------------------------------------------------------------
#        Versions antidatées (relecture du 21/12/2026, essai restic 0.20.0)
# ---------------------------------------------------------------------------
def _datee(heures_avant, arrivee_heures_avant, maintenant, ident="x"):
    v = _version(heures_avant, maintenant=maintenant)
    return cr.Version(**{**v.__dict__, "id": ident,
                         "arrivee": int((maintenant - timedelta(hours=arrivee_heures_avant)).timestamp())})


def test_versions_antidatees_reperees():
    maintenant = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
    # Vraies nuits : arrivées une demi-heure après leur date.
    vraies = [_datee(24 * j + 7.5, 24 * j + 7, maintenant, f"v{j}") for j in range(10)]
    assert cr.versions_antidatees(vraies) == []
    assert cr.anomalies_versions(vraies, maintenant) == []
    # Fausses versions de 23:59 pour chaque jour passé, toutes arrivées maintenant.
    fausses = [_datee(24 * j + 12, 0.1, maintenant, f"f{j}") for j in range(1, 10)]
    suspectes = cr.versions_antidatees(vraies + fausses)
    assert {v.id for v in suspectes} == {v.id for v in fausses}
    messages = cr.anomalies_versions(vraies + fausses, maintenant)
    assert len(messages) == 1 and "antidatée" in messages[0]


def test_versions_antidatees_sans_faux_positif():
    maintenant = datetime(2026, 12, 21, 12, tzinfo=timezone.utc)
    # Dépôt recopié : toutes les versions « arrivées » au même moment.
    copie = [_datee(24 * j, 1, maintenant, f"c{j}") for j in range(10)]
    assert cr.versions_antidatees(copie) == []
    # Premier envoi très long (deux jours), puis les nuits suivantes.
    long = [_datee(72, 24, maintenant, "a"), _datee(23, 22, maintenant, "b")]
    assert cr.versions_antidatees(long) == []
    # Arrivée inconnue (ancienne liste) : rien n'est jugé.
    sans = [_version(24 * j, maintenant=maintenant) for j in range(5)]
    assert cr.versions_antidatees(sans) == []


def test_lire_versions_lit_l_arrivee():
    sortie = json.dumps([{"id": "a" * 64, "time": "2026-12-20T04:30:00Z", "arrivee": 1766205000},
                         {"id": "b" * 64, "time": "2026-12-20T04:30:00Z", "arrivee": None},
                         {"id": "c" * 64, "time": "2026-12-20T04:30:00Z"}])
    assert [v.arrivee for v in cr.lire_versions(sortie)] == [1766205000, None, None]
