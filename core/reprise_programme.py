"""core/reprise_programme.py — Le serveur fait foi : reprendre ce qu'il exécute.

L'application part de ce qui tourne sur le serveur ; si cela ne convient pas,
l'utilisateur change un réglage puis l'applique. Quand le script de sauvegarde
installé n'est pas celui dont les réglages sont partis (posé par un autre PC),
ce sont donc les réglages qui s'alignent, sans rien demander.

Ce qui distingue « le serveur a changé » de « l'utilisateur vient de changer un
réglage » est l'empreinte du script dont les réglages sont partis
(`programme_reference`), rangée avec les réglages du serveur.

Le script est lu sur le serveur : chaque valeur est contrôlée avant d'entrer
dans les réglages, et une valeur qu'on ne sait pas refabriquer à l'identique
n'est pas reprise. Fonctions pures : ni Qt ni SSH.
"""
from __future__ import annotations

import copy
import hashlib
import re
import shlex
from dataclasses import dataclass, field

from core import (
    backup_distant, backup_sources, etat_serveur, kuma, pg_accounts, programme_serveur,
)
from core.backup_sources import SourceSauvegarde
from core.backup_storage import (
    build_dossier_interne_check_cmd,
    build_mounted_source_check_cmd,
    destination_sauvegarde,
    noms_disque_sauvegarde,
)
from core.programme_serveur import Programme

CLE_REFERENCE = "programme_reference"
# Applications de ce script qui n'ont pas pu entrer dans les réglages. Sans cette
# liste, elles se confondraient avec celles que l'utilisateur a retirées depuis.
CLE_NON_REPRISES = "programme_non_reprises"
_MAPPER = "/dev/mapper/"


@dataclass
class Reprise:
    """Ce qu'il faut changer ici pour prévoir ce que le serveur exécute."""

    reglages: dict = field(default_factory=dict)         # clés à écrire, vide si rien
    sources: list[SourceSauvegarde] | None = None        # registre complet, None si inchangé

    def __bool__(self) -> bool:
        return bool(self.reglages) or self.sources is not None


@dataclass
class NonRepris:
    """Ce que le serveur fait et que les réglages n'ont pas pu reprendre.

    Ce ne sont pas des changements de l'utilisateur : à dire à part, sans
    proposer de les « appliquer » comme s'il les avait demandés."""

    messages: list[str] = field(default_factory=list)
    ecarts: set[tuple] = field(default_factory=set)    # `Ecart.cle` à taire
    applications: bool = False                         # au moins une application concernée
    destination: bool = False


def empreinte(script) -> str:
    """Identité de ce qu'un script exécute, "" s'il n'est pas reconnu.

    Même règle que la comparaison : l'adresse du PC qui l'a écrit, les noms
    affichés et les commentaires ne comptent pas."""
    if programme_serveur.lire_script(script) is None:
        return ""
    propre = programme_serveur.neutraliser(script)
    return hashlib.sha256(propre.encode("utf-8")).hexdigest()


def a_reprendre(script, config) -> bool:
    """Le serveur exécute-t-il autre chose que ce dont les réglages sont partis ?

    Faux pour un script inconnu ou écrit par une version plus récente : cette
    application ne sait pas le lire en entier, en reprendre un bout le fausserait."""
    marque = empreinte(script)
    if not marque or programme_serveur.version_script(script) > programme_serveur.VERSION_PROGRAMME:
        return False
    return str(config.get(CLE_REFERENCE) or "") != marque


# ============================================================================
#                      CE QUE LE SCRIPT DIT DES RÉGLAGES
# ============================================================================
def _mot(texte: str) -> str:
    """Un mot cité par le shell, "" s'il est mal formé."""
    try:
        mots = shlex.split(texte)
    except ValueError:
        return ""
    return mots[0] if len(mots) == 1 else ""


def _acceptes(reglages: dict) -> bool:
    return all(etat_serveur.valeur_acceptable(c, v) for c, v in reglages.items())


def _changes(reglages: dict, config) -> dict:
    return {c: v for c, v in reglages.items() if config.get(c) != v}


def reglages_destination(programme: Programme, config) -> dict:
    """Destination du script, `{}` si elle est déjà celle d'ici ou pas sûre.

    Un script qui écrit dans le dossier du disque de sauvegarde SANS vérifier
    que ce disque est branché n'est pas repris : l'application y perdrait la
    protection du disque système. Il reste à remplacer."""
    actuelle = destination_sauvegarde(config)
    point = noms_disque_sauvegarde(config).point
    dossier, garde = programme.destination, programme.garde
    if garde == build_dossier_interne_check_cmd(dossier):
        # Vaut aussi quand les réglages d'ici visent un simple dossier : disque
        # débranché, ce script écrirait sur le disque système sans le dire.
        if dossier == point or dossier.startswith(point + "/"):
            return {}
        if actuelle.kind == "interne":
            reglages = {"backup_dir": dossier}
        else:
            reglages = {"backup_target": "interne", "backup_dir": dossier,
                        "backup_target_chiffre": False, "backup_target_source": ""}
    else:
        try:
            mots = shlex.split(garde)
        except ValueError:
            return {}
        trouve = re.search(r'= "\$\(readlink -f (.+?)\)" \]', mots[-1]) if mots else None
        source = _mot(trouve.group(1)) if trouve else ""
        # Refaire la garde est la preuve qu'elle a été bien comprise.
        if not source or garde != build_mounted_source_check_cmd(source, dossier):
            return {}
        reglages = {
            "backup_target": "disque_externe",
            "backup_target_source": source,
            "backup_target_chiffre": source.startswith(_MAPPER),
            "crypt_mount": dossier,
        }
        if source.startswith(_MAPPER):
            nom = source[len(_MAPPER):]
            reglages["crypt_mapper"] = nom
            if nom != noms_disque_sauvegarde(config).mapper:
                reglages["crypt_luks_uuid"] = ""       # c'était un autre disque
        if actuelle.kind != "interne" and actuelle.dir == dossier and (
                getattr(actuelle, "check_cmd", None) == garde):
            return {}
    return _changes(reglages, config) if _acceptes(reglages) else {}


def reglages_copie(programme: Programme, config) -> dict:
    """Second serveur visé par le script, `{}` si inchangé ou pas compris."""
    if not programme.commande_copie:
        return {}
    try:
        mots = shlex.split(programme.commande_copie)
        ssh = shlex.split(mots[mots.index("-e") + 1])
        port = int(ssh[ssh.index("-p") + 1])
        cle = ssh[ssh.index("-i") + 1]
        jours = int(mots[mots.index("-mtime") + 1].lstrip("-"))
        compte, _, hote = mots[-2].rpartition(":")[0].partition("@")
    except (ValueError, IndexError):
        return {}
    hote = hote.strip("[]")
    dossiers = [f"{programme.destination.rstrip('/')}/{ident}" for ident in programme.copie_de]
    cible = backup_distant.CibleDistante(hote, port, compte, "", cle, jours)
    try:
        if backup_distant.build_push_cmd(cible, dossiers) != programme.commande_copie:
            return {}
    except ValueError:
        return {}
    reglages = {
        "backup_remote_host": hote, "backup_remote_port": port,
        "backup_remote_user": compte, "backup_remote_key_path": cle,
    }
    actuelle = backup_distant.cible_distante(config)
    if actuelle is None or actuelle.retention_jours != jours:
        reglages["backup_remote_retention_jours"] = jours
    return _changes(reglages, config) if _acceptes(reglages) else {}


def reglages_alerte(programme: Programme, config) -> dict:
    """Adresse Uptime Kuma prévenue par le script ("" s'il n'en prévient aucune)."""
    ici = kuma.normaliser_url_push(str(config.get("kuma_push_url") or ""))
    if ici == programme.alerte_kuma:
        return {}
    reglages = {"kuma_push_url": programme.alerte_kuma}
    return reglages if _acceptes(reglages) else {}


def sources_reprises(programme: Programme, sources, comptes,
                     copie_connue: bool = True) -> list[SourceSauvegarde] | None:
    """Registre aligné sur le script, `None` s'il l'est déjà.

    Une application que le serveur ne sauvegarde pas reste déclarée, décochée.
    `copie_connue` faux : le script n'envoie rien et aucun second serveur n'est
    actif ici, ce qui ne dit rien des cases « copier aussi »."""
    faites = {s.id: s for s in programme.sources}
    resultat = []
    for locale in sources:
        prog = faites.pop(locale.id, None)
        source = copy.deepcopy(locale)
        if prog is not None:
            source = _source_du_script(prog, locale, comptes) or source
        source.auto = prog is not None
        if copie_connue:
            source.copie_distante = locale.id in programme.copie_de
        resultat.append(source)
    for prog in faites.values():
        source = _source_du_script(prog, None, comptes)
        if source is not None:
            source.auto = True
            source.copie_distante = prog.id in programme.copie_de
            resultat.append(source)
    avant = [backup_sources.en_dict(s) for s in sources]
    return resultat if [backup_sources.en_dict(s) for s in resultat] != avant else None


def non_repris(script, config, sources, comptes) -> NonRepris:
    """Ce que fait le script et que `preparer` ne sait pas mettre dans les réglages."""
    resultat = NonRepris()
    programme = programme_serveur.lire_script(script)
    if programme is None:
        return resultat
    locales = {s.id: s for s in sources}
    for prog in programme.sources:
        locale = locales.get(prog.id)
        if locale is None:
            if not _jamais_connue(prog.id, script, config):
                continue                # retirée ici : un changement voulu
            resultat.ecarts.add(("retiree", prog.id))
            resultat.messages.append(
                f"« {prog.libelle} » : sauvegardée par le serveur, mais absente d'ici"
                f"{_raison(prog, comptes)}. Le serveur continue de la sauvegarder.")
        else:
            if not prog.brut or _source_lue(prog, locale, comptes) is not None:
                continue
            resultat.ecarts.add(("contenu", prog.id))
            resultat.messages.append(
                f"« {locale.libelle} » : ce que le serveur en copie n'a pas pu être "
                f"repris{_raison(prog, comptes)}. Appliquer le planning d'ici le "
                "remplacerait par la description d'ici.")
        resultat.applications = True
    ici = destination_sauvegarde(config).dir
    if ici != programme.destination and not reglages_destination(programme, config):
        resultat.destination = True
        resultat.ecarts.add(("destination",))
        resultat.messages.append(
            f"Emplacement {programme.destination} : le serveur y écrit sans que l'application "
            "retrouve la vérification du disque. Disque débranché, les copies pourraient aller "
            f"sur le disque système. « Appliquer au serveur… » le remplace par {ici}.")
    return resultat


def non_reprises(script, sources, comptes) -> list[str]:
    """Identifiants à ranger sous `CLE_NON_REPRISES` au moment d'une reprise."""
    programme = programme_serveur.lire_script(script)
    connues = {s.id for s in sources}
    return sorted(p.id for p in programme.sources if p.id not in connues
                  and _source_du_script(p, None, comptes) is None) if programme else []


def _jamais_connue(ident: str, script, config) -> bool:
    """Cette application du script, absente d'ici, n'y a-t-elle jamais été ?

    Les réglages partis de ce script-là la contenaient, sauf si la reprise l'a
    notée comme impossible : sinon, c'est l'utilisateur qui l'a retirée. Avec un
    autre script (posé à l'instant par un autre PC), on ne peut pas la connaître."""
    return (str(config.get(CLE_REFERENCE) or "") != empreinte(script)
            or ident in (config.get(CLE_NON_REPRISES) or []))


def inconnues(script, sources, config) -> list[str]:
    """Applications que le serveur sauvegarde et que ce PC n'a jamais connues.

    Celles que l'utilisateur a décochées ou retirées n'en sont pas : les arrêter
    est ce qu'il demande."""
    programme = programme_serveur.lire_script(script)
    connues = {s.id for s in sources}
    return [s.libelle for s in programme.sources if s.id not in connues
            and _jamais_connue(s.id, script, config)] if programme is not None else []


def _raison(prog, comptes) -> str:
    """Pourquoi l'application n'est pas reprise, quand la cause est connue."""
    if not prog.brut:
        return " (son contenu n'est pas détaillé, ancien programme)"
    compte = prog.source.base.compte if prog.source and prog.source.base else ""
    if compte and pg_accounts.trouver(comptes, compte) is None:
        return f" (le compte de base de données « {compte} » manque ici)"
    if _source_lue(prog, None, comptes) is not None:
        return ""
    return " (sa description n'est pas valable)"


def _source_du_script(prog, locale, comptes) -> SourceSauvegarde | None:
    """L'application telle que le script la sauvegarde, `None` si elle n'est pas
    détaillée (ancien programme) ou si sa description ne passe pas les contrôles."""
    # À défaut du contenu, au moins le nombre de versions gardées.
    return _source_lue(prog, locale, comptes) or _completer(
        copy.deepcopy(locale), prog, locale, comptes)


def _source_lue(prog, locale, comptes) -> SourceSauvegarde | None:
    """Le contenu écrit dans le script, `None` s'il manque ou n'est pas valable."""
    lue = backup_sources.depuis_dict(prog.brut) if prog.brut else None
    return _completer(lue, prog, locale, comptes)


def _completer(source, prog, locale, comptes) -> SourceSauvegarde | None:
    if source is None:
        return None
    if prog.garder and prog.garder not in (source.retention_archive, source.retention_base):
        source.retention_archive = source.retention_base = prog.garder
    if locale is not None and locale.libelle.strip():
        source.libelle = locale.libelle            # le nom affiché reste celui d'ici
    return None if backup_sources.valider([source], comptes) else source


def preparer(script, config, sources, comptes) -> Reprise:
    """Tout ce qu'il faut changer ici pour prévoir ce que fait ce script."""
    programme = programme_serveur.lire_script(script)
    if programme is None:
        return Reprise()
    copie_connue = bool(programme.copie_vers) or (
        backup_distant.cible_distante(config) is not None)
    return Reprise(
        reglages={**reglages_destination(programme, config),
                  **reglages_copie(programme, config),
                  **reglages_alerte(programme, config)},
        sources=sources_reprises(programme, sources, comptes, copie_connue),
    )
