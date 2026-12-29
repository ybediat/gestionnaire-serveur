"""core/profils.py — profils de serveurs (brique 16), logique pure sans Qt.

Un **profil** décrit un serveur complet : connexion SSH, chemins, conteneurs,
disque de sauvegarde, planification… Un seul profil est actif à la fois ;
`core/config.py` route `get`/`set` vers le profil actif (ou vers le bloc
global), et `core/vault.py` préfixe les secrets par profil. Aucun module métier
n'a connaissance des profils : tout le routage vit dans le socle.

Ce module ne contient que des fonctions pures et les tables de défauts :
il est testable sans Qt et sans toucher au disque (`tests/test_profils.py`).

Structure du `config.json` version 2 :

    {
      "version": 2,
      "profil_actif": "a1b2c3d4",
      "global": { "refresh_seconds": 10, … },
      "profils": [ { "id": "a1b2c3d4", "nom": "Mon serveur", "host": "…", … } ]
    }
"""
from __future__ import annotations

import re
import uuid
from typing import Any

from core.backup_storage import MAPPER_SAUVEGARDE_DEFAUT, POINT_SAUVEGARDE_DEFAUT

# ============================================================================
#                        RÉPARTITION DES CLÉS
# ============================================================================
# Clés PAR SERVEUR : elles décrivent une machine précise et suivent donc le
# profil actif. Toute nouvelle clé « serveur » se déclare ici.
PROFIL_DEFAULTS: dict[str, Any] = {
    "host": "",
    "alt_host": "",
    "port": 22,
    # Port du repli `alt_host` (brique connexion) : distinct de `port` pour
    # router un accès distant via un port dédié (ex. box redirigeant 1312 vers
    # le 22 interne) sans changer le port de la connexion LAN directe.
    "alt_port": 22,
    "user": "root",
    "key_path": "",
    "stacks_dir": "/opt/stacks",
    "backup_dir": "/srv/backups",
    # Dossier où monter temporairement un support pour un « paquet d'application »
    # (brique 74). L'assistant détecte et monte le support : ce chemin n'est plus
    # demandé à l'utilisateur. Volontairement distinct
    # de la destination de sauvegarde : monter une clé sur le point de montage
    # du disque de sauvegarde le MASQUE, et l'appli écrit alors ses sauvegardes
    # sur la clé sans que rien ne le dise (vécu le 06/09/2026).
    "transport_dir": "/mnt/transport",
    "nextcloud_container": "nextcloud",
    "postgres_container": "postgres",
    # Restauration (brique 20). Image Postgres de la stack de TEST : vide =
    # détectée depuis le conteneur de prod (même version majeure garantie).
    "restore_pg_image": "",
    # Jumeau pour MariaDB (brique 49) : même principe, image de la stack de TEST.
    "restore_maria_image": "",
    # Jumeaux pour MongoDB/Redis/InfluxDB (brique 58) : même principe.
    "restore_mongo_image": "",
    "restore_redis_image": "",
    "restore_influx_image": "",
    "restore_test_keep": False,          # garder la stack de test après verdict (débogage)
    # Préférence (PAS un secret) : mémoriser le mot de passe SSH dans le coffre
    # chiffré (brique 08). Le mot de passe lui-même ne vit que dans vault.enc.
    "remember_ssh_password": False,
    "ask_sudo_on_connect": True,
    # Mises à jour système APT (brique 22). Clés PAR SERVEUR : un profil peut
    # viser une machine qui n'est pas sous APT, où la lecture n'a aucun sens.
    "apt_check_enabled": True,           # False = carte et cadre masqués
    "apt_index_warn_hours": 48,          # au-delà, l'index APT est signalé périmé
    # Micrologiciels (firmware, fwupd — brique 43). Jumelle des deux clés APT :
    # un profil peut viser une machine sans fwupd, où la lecture n'a aucun sens.
    "fwupd_check_enabled": True,         # False = cadre Micrologiciels masqué
    "fwupd_metadata_warn_days": 30,      # au-delà, les métadonnées LVFS sont signalées datées
    # État physique des disques (S.M.A.R.T.). Clé PAR SERVEUR : sur une machine
    # virtuelle, les disques ne répondent pas et la carte n'a rien à dire.
    "smart_check_enabled": True,         # False = carte Santé et règle d'audit masquées
    # Disque de sauvegarde externe chiffré (brique 10). `backup_dir` ci-dessus
    # reste la destination INTERNE ; ces clés décrivent le disque externe.
    "backup_target": "interne",          # "interne" | "disque_externe"
    "backup_target_chiffre": False,      # le disque externe monté est-il chiffré ?
    "backup_target_source": "",          # périphérique réellement attendu à crypt_mount
    "crypt_mount": POINT_SAUVEGARDE_DEFAUT,   # point de montage du disque externe
    "crypt_mapper": MAPPER_SAUVEGARDE_DEFAUT,  # nom du mapper LUKS (/dev/mapper/…)
    # ↑ Lus partout via core.backup_storage.noms_disque_sauvegarde ; peuvent
    # être repris du serveur (disque déjà ouvert / monté sous d'autres noms).
    "crypt_luks_uuid": "",               # UUID LUKS du disque préparé (retrouvé après rebranchement)
    # Disques de DONNÉES chiffrés par la page Stockage (26/11/2026) : leurs UUID
    # LUKS, pour ne pas les confondre avec le disque de sauvegarde chiffré.
    # Aucun secret : un UUID ne déverrouille rien.
    "disques_donnees_chiffres": [],
    # Applications que l'utilisateur a choisi de ne pas sauvegarder.
    "sauvegarde_ignorees": [],
    # Empreinte du script de sauvegarde du serveur dont ces réglages sont
    # partis : distingue « le serveur a changé » de « réglage à appliquer »
    # (core/reprise_programme.py).
    "programme_reference": "",
    # Applications de ce script que les réglages n'ont pas pu reprendre.
    "programme_non_reprises": [],
    # Médiathèque déplacée par la page Stockage (26/11/2026) : son chemin, que
    # les parcours d'installation suivants reprennent ; et le déplacement en
    # cours (source, arrivée, conteneurs arrêtés), pour reprendre la suite
    # après une fermeture de l'appli. Aucun secret.
    "mediatheque_dir": "",
    "mediatheque_deplacement": {},
    # Préférence (PAS un secret) : mémoriser la passphrase du disque dans le coffre.
    "remember_disk_passphrase": False,
    # Sauvegardes automatiques (brique 15) : planification cron d'un script serveur.
    # Contenu : archive Nextcloud (config + data) et/ou dump global Postgres.
    # Postgres n'est possible qu'avec un compte SANS mot de passe (confiance
    # locale via docker exec) : le coffre est sur le PC, le cron tourne seul sur
    # le serveur, et aucun secret n'est jamais écrit côté serveur.
    "auto_backup_enabled": False,        # bloc cron installé/actif ? (reflète la crontab)
    "auto_backup_days": "1,4",           # jours cron (0=dim … 6=sam) — défaut : lundi + jeudi
    "auto_backup_hour": 3,               # heure d'exécution (0-23)
    "auto_backup_minute": 0,             # minute (0-59)
    # Réplication hors-site vers un second serveur (brique 59) : pousse la
    # destination de sauvegarde ACTIVE (interne ou disque externe, inchangée)
    # vers un second serveur physique, en plus — jamais à la place. Mis en
    # place par le parcours `sauvegarde_distante` ; `backup_remote_key_path`
    # est un chemin ABSOLU déjà résolu (jamais de `~` littéral), rempli par ce
    # parcours, jamais tapé à la main. JAMAIS de secret ici : la clé dédiée
    # n'a pas de passphrase (comme pgtunnel/dropbear), rien de plus à protéger.
    "backup_remote_enabled": False,
    "backup_remote_host": "",
    "backup_remote_port": 22,
    "backup_remote_user": "backupdrop",
    "backup_remote_dir": "/srv/sauvegardes-recues",
    "backup_remote_key_path": "",
    "backup_remote_retention_jours": 30,
    # Rétention réellement posée dans la purge du second serveur, notée à la
    # création du compte restreint (0 = inconnue, compte créé avant ce suivi).
    "backup_remote_retention_posee": 0,
    # Supervision Uptime Kuma / AutoKuma (brique 65) : URL complète du moniteur
    # Push (`http://<hôte>:3001/api/push/<jeton>`, SANS chaîne de requête),
    # ajoutée au script de sauvegarde automatique comme battement de cœur.
    # Remplie par l'étape « Générer les moniteurs de base » du parcours
    # `docker_apps`, ou collée à la main depuis l'interface de Kuma (repli si
    # le jeton du moniteur Push ne s'avère pas réglable par fichier statique).
    # JAMAIS de secret ici : un jeton de moniteur Push n'ouvre qu'un
    # battement de cœur à sens unique, il ne donne aucun accès.
    "kuma_push_url": "",
    # Parcours à embranchement (12/10/2026) : voie choisie par parcours,
    # `{parcours_id: voie_id}` — PAR SERVEUR, puisque la voie décrit ce qui est
    # installé dessus. Jamais modifié en place (`core.parcours.memoriser_voie`
    # écrit toujours un nouveau dict). Aucun secret : de simples identifiants.
    "voies_parcours": {},
    # État des parcours (24/12/2026) : ce que la dernière vérification a trouvé,
    # étape par étape — PAR SERVEUR, rangé sur le serveur (`core.etat_parcours`).
    # Jamais modifié en place. Aucun secret : des identifiants et 4 valeurs.
    "etat_parcours": {},
    # Bibliothèque des parcours (24/12/2026) : carte « Reprendre », le dernier
    # parcours ouvert et son étape, avec l'hôte visé (`core.bibliotheque_parcours
    # .repere_reprise`). Reste sur ce PC ; aucun secret : des identifiants.
    "parcours_reprise": {},
    # Assistant d'installation (brique 12) : connexion au serveur CIBLE, dédiée et
    # distincte de la connexion principale ci-dessus (on installe un serveur neuf
    # pendant que l'appli reste branchée sur l'ancien). JAMAIS de secret ici : le
    # mot de passe éventuel est demandé au moment de se connecter (mémoire seule).
    "install_host": "",
    "install_port": 22,
    "install_user": "",
    "install_key_path": "",
    # Domaine racine du serveur cible (optionnel). Une fois renseigné, les
    # recettes qui ont besoin d'un nom de domaine (Pangolin pour l'instant,
    # Authelia à suivre) préremplissent leur dialogue avec lui plutôt que de
    # laisser le champ vide (placeholder « exemple.fr », inchangé si absent).
    "install_domaine": "",
    # Données applicatives volumineuses : les fichiers Compose restent dans
    # `stacks_dir`, mais l'utilisateur peut fournir une RACINE distincte. Les
    # recettes ajoutent leur nom (`/mnt/data` -> `/mnt/data/opencloud`, etc.).
    "install_apps_data_external": False,
    "install_apps_data_root": "",
    # Connexion au SECOND serveur (cible non-primaire) : un seul jeu de clés,
    # partagé par tout parcours multi-cible (réplica Postgres — brique 19 — puis
    # second serveur de sauvegarde — brique 59). Un parcours n'en utilise jamais
    # qu'une à la fois (`InstallationPage._cible_secondaire`), donc pas besoin
    # d'un jeu de clés par cible possible.
    "install_second_host": "",
    "install_second_port": 22,
    "install_second_user": "",
    "install_second_key_path": "",
    # Redémarrage piloté (brique 44) : point d'entrée du dropbear-initramfs,
    # posé par la brique 45 (`poser_cle_dropbear`). `dropbear_port` à 0 = le
    # déverrouillage distant n'est pas configuré sur ce profil — l'orchestration
    # ne cherche alors jamais à s'y connecter. JAMAIS de secret ici : la
    # passphrase LUKS se tape à la main à chaque fois, en mémoire seule.
    "dropbear_port": 0,                  # port du dropbear-initramfs (0 = non configuré)
    "dropbear_host": "",                 # vide → même hôte que la connexion normale
    "dropbear_user": "root",             # compte du dropbear-initramfs (root par convention)
    "dropbear_key_path": "",             # clé privée SSH de la connexion de déverrouillage
    # État rangé sur le serveur (14/12/2026, core/etat_serveur.py) : identifiant
    # tiré au sort dans `~/.config/gestionnaire-serveur/etat.json`, tel que ce PC
    # l'a lu en dernier. Vide = jamais synchronisé (première connexion : le
    # profil local est recopié sur le serveur). Fichier disparu alors que cet
    # identifiant est connu = serveur recréé (ou autre compte SSH) : on demande.
    "id_serveur": "",
    # Identifiant du fichier d'état au moment d'un « Oublier ce serveur »
    # (14/12/2026) : à la connexion suivante, si le serveur porte encore ce
    # fichier, l'état remis à zéro de ce PC l'emporte. Vidé une fois envoyé.
    "oubli_id_serveur": "",
}

# Clés GLOBALES : préférences d'application, communes à tous les serveurs.
GLOBAL_DEFAULTS: dict[str, Any] = {
    "backup_warn_days": 7,               # ancienneté qui déclenche le rappel
    # Chien de garde des sauvegardes longues : on n'interrompt une op (dump,
    # archive) que si le fichier ne grossit plus depuis ce délai (secondes).
    "backup_stall_seconds": 300,
    "refresh_seconds": 10,               # auto-rafraîchissement du tableau de bord
    # Thème de l'interface : « systeme » (suit Windows), « clair » ou « sombre ».
    # Préférence d'affichage, donc globale. Appliqué au lancement suivant.
    "theme": "systeme",
    # Brique 18 : le message « fichiers stockés en clair » (aucun trousseau du
    # système disponible) n'est montré qu'UNE fois. True = déjà vu.
    "avertissement_fichiers_clair": False,
    # Brique 24 : période couverte par la ligne de synthèse de l'Accueil
    # (« 7 jours : 5 réussites · 1 problème »). Préférence d'affichage, donc
    # globale : elle ne décrit pas un serveur.
    "historique_jours_affiches": 7,
    # Client de fichiers FTP / FTPS / SFTP (brique 78) : liste de connexions
    # enregistrées (`core.fichiers_distants.Connexion.vers_dict`). Globale : ces
    # comptes ne dépendent pas du serveur géré. JAMAIS de mot de passe ici : il
    # vit dans le coffre (`global:fichiers_mdp:<id>`) ou en mémoire.
    "fichiers_connexions": [],
}

# Champs de service d'un profil, en plus des clés de PROFIL_DEFAULTS.
CHAMPS_PROFIL = ("id", "nom", "secrets_v1")

# Les QUATRE champs d'un profil qui pointent une clé PRIVÉE SSH sur ce PC
# (brique 66). Perdre le PC, c'est perdre ces quatre accès d'un coup — dont
# celui du déverrouillage LUKS distant (`dropbear_key_path`, 44/46).
# `backup_remote_key_path` n'en fait PAS partie (08/11/2026) : c'est un chemin
# SUR LE SERVEUR (`core/backup_distant.chemin_cle_distante`), la clé qui envoie
# les sauvegardes vers le second serveur. Elle survit à la perte du PC, et son
# chemin ne désigne aucun fichier de ce PC.
# Utilisé par l'export (Réglages → Application), par l'Audit (règle « porte de
# secours ») et par Santé (reconnaissance de la clé de déverrouillage).
CHAMPS_CHEMIN_CLE = (
    "key_path",
    "install_key_path",
    "install_second_key_path",
    "dropbear_key_path",
)

# ----------------------------------------------------------------------------
# « OUBLIER CE SERVEUR » (Réglages) — on repart de zéro sur une machine recréée
# ----------------------------------------------------------------------------
# Quand on recrée en boucle le même serveur (tests), les réglages qui décrivent
# l'ÉTAT INSTALLÉ de l'ancienne machine deviennent faux. Ils sont remis à leur
# défaut. Tout le reste (adresses, ports, comptes, chemins, préférences) est
# conservé : c'est ce qui ne change pas d'une recréation à l'autre.
#
# Chaque clé de PROFIL_DEFAULTS doit figurer dans UNE des deux listes (un test
# le vérifie) : une nouvelle clé « serveur » oblige donc à décider si on
# l'oublie ou non, au lieu de l'oublier par défaut.
CHAMPS_OUBLIES = (
    # Images détectées depuis les conteneurs de l'ancienne machine.
    "restore_pg_image",
    "restore_maria_image",
    "restore_mongo_image",
    "restore_redis_image",
    "restore_influx_image",
    # Disque de sauvegarde : un disque physique de l'ancienne machine.
    "backup_target",
    "backup_target_chiffre",
    "backup_target_source",
    "crypt_luks_uuid",
    # Disques de données chiffrés : des disques physiques de l'ancienne machine.
    "disques_donnees_chiffres",
    "sauvegarde_ignorees",
    # Script de sauvegarde de l'ancienne machine.
    "programme_reference",
    "programme_non_reprises",
    # Chemins de la médiathèque de l'ancienne machine.
    "mediatheque_dir",
    "mediatheque_deplacement",
    # Reflète la crontab de l'ancienne machine, qui n'existe plus.
    "auto_backup_enabled",
    # Réplication : la clé dédiée a été posée sur l'ancienne machine.
    "backup_remote_enabled",
    "backup_remote_key_path",
    # Jeton du moniteur Push d'un Uptime Kuma de l'ancienne machine.
    "kuma_push_url",
    # Voie choisie par parcours = ce qui était installé dessus.
    "voies_parcours",
    # Étapes trouvées en place sur l'ancienne machine.
    "etat_parcours",
    # Dernier parcours ouvert sur l'ancienne machine : plus rien à reprendre.
    "parcours_reprise",
    # dropbear-initramfs : posé sur l'ancienne machine, à reposer sur la neuve.
    "dropbear_port",
    "dropbear_key_path",
    # Chemins des clés privées SSH de ce PC : à re-sélectionner pour la nouvelle
    # machine (la clé publique correspondante n'y est plus). Seul le CHEMIN est
    # oublié : le fichier de clé n'est jamais supprimé.
    "key_path",
    "install_key_path",
    "install_second_key_path",
    # Identifiant du fichier d'état du serveur : celui d'une machine recréée
    # n'a plus de sens.
    "id_serveur",
)

CHAMPS_CONSERVES = (
    "host", "alt_host", "port", "alt_port", "user",
    "stacks_dir", "backup_dir", "transport_dir",
    "nextcloud_container", "postgres_container",
    "remember_ssh_password", "ask_sudo_on_connect",
    "apt_check_enabled", "apt_index_warn_hours",
    "fwupd_check_enabled", "fwupd_metadata_warn_days",
    "smart_check_enabled",
    "remember_disk_passphrase", "crypt_mount", "crypt_mapper",
    "restore_test_keep",
    "auto_backup_days", "auto_backup_hour", "auto_backup_minute",
    "backup_remote_host", "backup_remote_port", "backup_remote_user",
    "backup_remote_dir", "backup_remote_retention_jours",
    "backup_remote_retention_posee",
    "install_host", "install_port", "install_user",
    "install_domaine", "install_apps_data_external", "install_apps_data_root",
    "install_second_host", "install_second_port", "install_second_user",
    "dropbear_host", "dropbear_user",
    # Posé par l'oubli lui-même, juste après la remise à zéro.
    "oubli_id_serveur",
)

# Jamais recopiés par « Dupliquer » : propres au fichier d'état du serveur
# d'ORIGINE. Une copie destinée à un autre serveur poserait sinon la question
# « serveur réinstallé ? » à sa première connexion.
# Ce que la duplication ne copie pas : l'identité du serveur, et ce qui décrit
# ce qui est INSTALLÉ sur la machine source (voie choisie, étapes en place,
# parcours à reprendre). Copiées, ces valeurs feraient croire qu'une voie a été
# choisie ou qu'une étape est faite sur un serveur où rien n'a été fait.
CHAMPS_NON_DUPLIQUES = (
    "id_serveur", "oubli_id_serveur",
    "voies_parcours", "etat_parcours", "parcours_reprise",
)

# Nom donné au profil unique issu d'un config.json version 1.
NOM_PROFIL_MIGRE = "Mon serveur"


# ============================================================================
#                              FONCTIONS PURES
# ============================================================================
def nouveau_id() -> str:
    """Identifiant court et stable d'un profil (jamais dérivé du nom).

    Le nom peut changer (« Nouveau serveur » → « Serveur de Paul ») sans que les
    secrets du coffre ni le dossier de données ne soient à renommer.
    """
    return uuid.uuid4().hex[:8]


def valider_nom(nom: str, profils: list[dict], ignore_id: str | None = None) -> list[str]:
    """Valide le nom d'un profil. Retourne la liste des erreurs (vide = valide).

    `ignore_id` sert au renommage : le profil ne se compare pas à lui-même.
    """
    erreurs: list[str] = []
    propre = (nom or "").strip()
    if not propre:
        erreurs.append("Le nom du serveur ne peut pas être vide.")
        return erreurs
    for profil in profils:
        if ignore_id is not None and profil.get("id") == ignore_id:
            continue
        if (profil.get("nom") or "").strip().casefold() == propre.casefold():
            erreurs.append(f"Un serveur porte déjà le nom « {propre} ».")
            break
    return erreurs


PREFIXE_SECRET_GLOBAL = "global:"


def secret_key(profil_id: str, cle: str) -> str:
    """Clé de coffre préfixée par profil : `srv:<id>:<cle>`.

    Les appelants (ssh_password, disk_passphrase, pg_password:<id>,
    console_history) gardent leur clé nue ; le préfixage est fait par le coffre.
    Une clé qui commence par `global:` est transversale : laissée telle quelle,
    commune à tous les serveurs, jamais purgée avec un profil.
    """
    if cle.startswith(PREFIXE_SECRET_GLOBAL):
        return cle
    return f"srv:{profil_id}:{cle}"


def prefixe_secrets(profil_id: str) -> str:
    """Préfixe commun à tous les secrets d'un profil (pour purger à la suppression)."""
    return f"srv:{profil_id}:"


def profil_vierge(nom: str, profil_id: str | None = None) -> dict:
    """Profil neuf : défauts serveur + identité."""
    profil = {"id": profil_id or nouveau_id(), "nom": (nom or "").strip()}
    profil.update(PROFIL_DEFAULTS)
    return profil


def normaliser_profil(brut: dict, profil_id: str | None = None) -> dict:
    """Profil complet à partir d'un dict de fichier : défauts + clés connues.

    Les clés inconnues sont ignorées (schéma fermé, comme `Config` en v1).
    """
    profil = profil_vierge(str(brut.get("nom") or NOM_PROFIL_MIGRE),
                           str(brut.get("id") or profil_id or nouveau_id()))
    for cle, valeur in brut.items():
        if cle in PROFIL_DEFAULTS:
            profil[cle] = valeur
    if brut.get("secrets_v1"):
        profil["secrets_v1"] = True
    return profil


def structure_vierge(nom: str = NOM_PROFIL_MIGRE) -> dict:
    """Structure v2 minimale : un profil vide, actif."""
    profil = profil_vierge(nom)
    return {
        "version": 2,
        "profil_actif": profil["id"],
        "global": dict(GLOBAL_DEFAULTS),
        "profils": [profil],
    }


def migrer_v1(donnees: dict) -> dict:
    """Convertit un `config.json` version 1 (plat) en structure version 2.

    Les clés globales sont extraites dans le bloc `global`, tout le reste devient
    un profil unique « Mon serveur ». Le marqueur `secrets_v1` signale au coffre
    que ses secrets sont encore rangés sous leur clé nue (voir `core/vault.py`).
    Fonction PURE : ni lecture ni écriture de fichier.
    """
    donnees = donnees if isinstance(donnees, dict) else {}
    bloc_global = dict(GLOBAL_DEFAULTS)
    for cle in GLOBAL_DEFAULTS:
        if cle in donnees:
            bloc_global[cle] = donnees[cle]
    profil = normaliser_profil(donnees, nouveau_id())
    profil["nom"] = NOM_PROFIL_MIGRE
    profil["secrets_v1"] = True
    return {
        "version": 2,
        "profil_actif": profil["id"],
        "global": bloc_global,
        "profils": [profil],
    }


def normaliser_v2(donnees: dict) -> dict:
    """Nettoie une structure v2 lue sur disque (défauts, profil actif cohérent).

    Tolérante : fichier partiel, profil actif inconnu, liste vide → on retombe
    toujours sur une structure exploitable plutôt que de planter au lancement.
    """
    donnees = donnees if isinstance(donnees, dict) else {}
    bloc_global = dict(GLOBAL_DEFAULTS)
    brut_global = donnees.get("global")
    if isinstance(brut_global, dict):
        for cle in GLOBAL_DEFAULTS:
            if cle in brut_global:
                bloc_global[cle] = brut_global[cle]

    profils: list[dict] = []
    for brut in donnees.get("profils") or []:
        if isinstance(brut, dict):
            profils.append(normaliser_profil(brut))
    if not profils:
        profils = [profil_vierge(NOM_PROFIL_MIGRE)]

    actif = str(donnees.get("profil_actif") or "")
    if not any(profil["id"] == actif for profil in profils):
        actif = profils[0]["id"]

    return {"version": 2, "profil_actif": actif, "global": bloc_global, "profils": profils}


def dupliquer(profil: dict, nom: str) -> dict:
    """Copie des RÉGLAGES d'un profil sous un nouveau nom et un nouvel id.

    Ni les secrets du coffre ni les données locales (services.json,
    pg_accounts.json) ne sont copiés : un serveur dupliqué part avec la même
    configuration mais ses propres identifiants.
    """
    copie = profil_vierge(nom)
    for cle in PROFIL_DEFAULTS:
        if cle in profil and cle not in CHAMPS_NON_DUPLIQUES:
            copie[cle] = profil[cle]
    return copie


# ============================================================================
#              CLÉS SSH ARRIVÉES PAR UN IMPORT (changement de PC)
# ============================================================================
# L'export range les clés privées sous `cles/<nom>` ; l'import les écrit donc
# dans `<données>/cles/`. Mais les profils citent toujours le chemin de
# l'ANCIEN PC (`C:\Users\<ancien compte>\.ssh\…`), qui n'existe pas ici : sans
# correction, la connexion échoue alors que la clé est bien arrivée.
_SUFFIXE_DOUBLON = re.compile(r"^(?P<base>.+)-\d+(?P<ext>\.[^.]*)?$")


def _nom_fichier(chemin: str) -> str:
    """Dernier segment d'un chemin Windows OU POSIX, normalisé pour comparer
    (Windows ignore la casse ; espaces et espaces insécables retirés aux bords)."""
    nu = (chemin or "").replace("\u00a0", " ").strip()
    return nu.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1].casefold()


def rattacher_cles_importees(profils: list[dict], cles_importees: list[str],
                             existe) -> dict[str, dict[str, str]]:
    """Chemins de clé à corriger après un import → `{profil_id: {champ: chemin}}`.

    `cles_importees` : chemins absolus, sur ce PC, des clés privées écrites par
    l'import (les `.pub` sont ignorées). `existe(chemin)` dit si un fichier
    existe sur ce PC (injecté pour rester testable sans disque).

    Un champ n'est corrigé que s'il cite un fichier ABSENT d'ici et qu'une
    seule clé importée porte le même nom. L'export suffixe `-2`, `-3`… deux
    clés homonymes venues de dossiers différents : on ne sait plus laquelle
    était laquelle, ces noms-là sont laissés tels quels (jamais de devinette
    sur une clé de connexion). Un nom en « -chiffres » qu'un profil cite tel
    quel (`id_ed25519-2024`) est un vrai nom, pas un suffixe d'export : il ne
    rend pas `id_ed25519` ambigu.
    """
    # Noms que les profils citent réellement : seuls les autres « X-N » peuvent
    # venir du suffixe ajouté par l'export.
    cites = {
        _nom_fichier(str(profil.get(champ) or ""))
        for profil in profils or [] for champ in CHAMPS_CHEMIN_CLE
    }
    par_nom: dict[str, list[str]] = {}
    racines: dict[str, int] = {}
    for chemin in cles_importees or []:
        nom = _nom_fichier(chemin)
        if not nom or nom.endswith(".pub"):
            continue
        par_nom.setdefault(nom, []).append(chemin)
        doublon = None if nom in cites else _SUFFIXE_DOUBLON.match(nom)
        racine = (doublon.group("base") + (doublon.group("ext") or "")) if doublon else nom
        racines[racine] = racines.get(racine, 0) + 1
    corrections: dict[str, dict[str, str]] = {}
    for profil in profils or []:
        for champ in CHAMPS_CHEMIN_CLE:
            actuel = str(profil.get(champ) or "").strip()
            if not actuel or existe(actuel):
                continue
            nom = _nom_fichier(actuel)
            candidats = par_nom.get(nom) or []
            if len(candidats) != 1 or racines.get(nom, 0) > 1:
                continue
            corrections.setdefault(profil["id"], {})[champ] = candidats[0]
    return corrections
