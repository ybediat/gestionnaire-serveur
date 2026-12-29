"""modules/fiche_programme.py — texte de « Ce qui est programmé sur le serveur ».

La fiche en lecture seule de l'onglet Planning : la crontab, le script installé et
le coffre hors-site, tels qu'ils sont SUR LE SERVEUR. À part du planificateur, qui
ignore tout du coffre (deux systèmes indépendants) : seule la fiche montre les deux.
"""
from __future__ import annotations

import html

from core import coffre_etat, coffre_scripts, programme_serveur
from ui.helpers import pastille


def coffre_programme(crontab: str) -> bool:
    """L'envoi de nuit vers le coffre est-il dans la crontab ?"""
    return coffre_scripts.MARQUEUR_CRON_ENVOI in crontab


def lire_coffre(sortie):
    """Applications envoyées au coffre (`fraicheur_sauvegarde.build_lire_envois_cmd`)."""
    return coffre_etat.lire_etat(sortie)


def texte_fiche(crontab, script, coffre, statut, lu_a, ecarts, verdict,
                script_illisible=False, repris=(), non_repris=(),
                premiere_fois=False) -> tuple[str, str]:
    """(fiche, écarts) en HTML, d'après ce qui a été lu sur le SERVEUR.

    `ecarts` : ce que l'utilisateur a changé sans l'appliquer. `repris` : ce que
    les réglages viennent de reprendre du serveur. `non_repris` : ce qu'ils n'ont
    pas pu reprendre. `premiere_fois` : on ne sait pas si c'est le serveur qui a
    changé ou un réglage d'ici jamais appliqué.

    `crontab`/`script` : `None` = pas encore lu ou lecture ratée, ce qui se dit
    au lieu de passer pour « rien de programmé ». `script_illisible` : la
    lecture du script a échoué (coupure), à ne pas dire « en cours »."""
    def h(texte) -> str:
        return html.escape(str(texte))

    if crontab is None:
        return "Pas encore lu sur le serveur.", ""
    # Import tardif : cette page-là importe ce module.
    from modules.planificateur import MARQUEUR, horaire_fr, lire_planification

    lignes: list[str] = []
    present, horaire = lire_planification(crontab, MARQUEUR)
    programme = programme_serveur.lire_script(script) if script is not None else None
    if not present:
        lignes.append(f"{pastille('info')} <b>Aucune sauvegarde automatique n'est programmée</b> "
                      "par cette page.")
    else:
        quand = horaire_fr(horaire) if horaire else "horaire modifié à la main"
        lignes.append(f"{pastille('reussite')} <b>Sauvegarde automatique : {h(quand)}</b>")
        if programme is None:
            if script is None:
                lignes.append(f"{pastille('info')} " + (
                    "Le programme de sauvegarde n'a pas pu être lu : actualisez la page."
                    if script_illisible else "Programme de sauvegarde en cours de lecture."))
            elif not str(script).strip():
                lignes.append(f"{pastille('probleme')} Le programme de sauvegarde est "
                              "introuvable sur le serveur : rien n'est sauvegardé.")
            else:
                lignes.append(f"{pastille('probleme')} Programme non reconnu : cette "
                              "application ne peut pas dire ce qu'il sauvegarde.")
        else:
            for s in programme.sources:
                garde = f", {s.garder} versions gardées" if s.garder else ""
                copie = ", copiée sur le second serveur" if s.id in programme.copie_de else ""
                lignes.append(f"&nbsp;&nbsp;• <b>{h(s.libelle)}</b> : "
                              f"{h(programme_serveur.decrire_contenu(s.source))}{garde}{copie}")
            if not programme.sources:
                lignes.append("&nbsp;&nbsp;• aucune application")
            lignes.append(f"Rangé dans : {h(programme.destination)}")
            if programme.copie_vers:
                lignes.append(f"Second serveur : {h(programme.copie_vers)}")
            if programme.alerte_kuma:
                lignes.append("Résultat envoyé à Uptime Kuma")
        if statut is not None and statut.date:
            lignes.append("Dernière exécution : " + h(statut.date) + (
                ", réussie" if statut.code == 0 else ", en échec"))
    coffre_present, coffre_horaire = lire_planification(
        crontab, coffre_scripts.MARQUEUR_CRON_ENVOI)
    if coffre_present:
        quand = horaire_fr(coffre_horaire) if coffre_horaire else "horaire modifié à la main"
        lignes.append(f"{pastille('reussite')} <b>Envoi au coffre hors-site : {h(quand)}</b>")
        actifs = [e.libelle for e in coffre.elements if e.actif] if coffre else []
        if actifs:
            lignes.append("&nbsp;&nbsp;• " + h(", ".join(actifs)))
    if lu_a is not None:
        lignes.append(f"<i>Lu sur le serveur le {lu_a:%d/%m/%Y à %H:%M}.</i>")
    if not present:
        return "<br>".join(lignes), ""
    # Réinstaller d'ici ferait reculer le programme du serveur.
    plus_recent = (programme is not None
                   and programme.version > programme_serveur.VERSION_PROGRAMME)
    conseil = ("Ce programme a été écrit par une version plus récente de l'application. "
               "Mettez à jour l'application sur ce PC avant de toucher au planning : une "
               "réinstallation d'ici remettrait l'ancien programme.")
    if plus_recent:
        return "<br>".join(lignes), f"{pastille('info')} {conseil}"
    blocs = []
    if repris:
        titre = ("Réglages d'ici remplacés par ceux du serveur" if premiere_fois
                 else "Repris du serveur, qui a changé depuis la dernière fois")
        blocs.append(f"{pastille('info')} <b>{titre}</b><br>"
                     + "<br>".join("• " + h(e) for e in repris))
    if non_repris:
        blocs.append(f"{pastille('probleme')} <b>Pas repris du serveur</b><br>"
                     + "<br>".join("• " + h(e) for e in non_repris))
    if ecarts:
        blocs.append(f"{pastille('probleme')} <b>Changements pas encore appliqués au "
                     "serveur</b><br>" + "<br>".join("• " + h(e) for e in ecarts))
    return "<br>".join(lignes), "<br>".join(blocs)
