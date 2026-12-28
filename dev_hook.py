"""dev_hook.py — capture des erreurs de l'appli vers le journal de bord.

Intercepte les exceptions non gérées (thread principal + threads worker),
les exceptions « non retraçables » et les messages Qt critiques, puis les
pousse dans `core/journal.py` (dock « Journal ») en plus de stderr.

Surveille aussi les GELS et les plantages durs (`installer_surveillance_gel`) :
ceux-là ne lèvent aucune exception Python, donc rien de ce qui précède ne les
voit. Le 28/11/2026, un interblocage entre le GIL et un verrou de Qt a figé
l'appli sans un seul message ; il avait fallu py-spy pour comprendre.

Outil de développement uniquement : appeler `installer()` une fois au
démarrage (voir `main.py`). Ne pas contourner le journal (voir CLAUDE.md).
"""
from __future__ import annotations

import faulthandler
import os
import sys
import traceback
import threading
from datetime import datetime
from typing import Optional

MODE_DEV = True

# Fichier où `faulthandler` écrit la pile de TOUS les threads en cas de gel ou
# de plantage dur. Il vit dans le dossier des données locales (non versionné).
NOM_FICHIER_INCIDENTS = "incidents-interface.log"
# L'interface est déclarée figée si elle n'a pas répondu depuis ce délai.
DELAI_GEL_S = 15
# Fréquence à laquelle l'interface prouve qu'elle répond encore.
INTERVALLE_BATTEMENT_MS = 2000

_fichier_incidents = None   # gardé ouvert : faulthandler écrit dans son descripteur
_battement = None           # QTimer du thread de l'interface


def _pousser(texte: str, *, erreur: bool = False) -> None:
    """Envoie une ligne au dock Journal (erreur → 'err', sinon 'info').

    L'émission passe par un signal Qt : sûre depuis n'importe quel thread.
    Silencieux si le bus n'est pas encore importable (démarrage très précoce).
    """
    try:
        from core.journal import journal
        (journal.err if erreur else journal.info)(texte)
    except Exception:
        pass


def log_erreur(
    erreur,
    contexte: Optional[str] = None,
    traceback_str: Optional[str] = None,
) -> None:
    """Trace une erreur (ligne résumé + traceback détaillé) dans le journal."""
    if not MODE_DEV:
        return

    horodatage = datetime.now().strftime("%H:%M:%S")

    if traceback_str:
        tb = traceback_str
    elif isinstance(erreur, BaseException):
        try:
            tb = "".join(
                traceback.format_exception(type(erreur), erreur, erreur.__traceback__)
            )
        except Exception:
            tb = "(traceback indisponible)\n"
    else:
        tb = "(aucun traceback)\n"

    resume = f"{contexte or 'Erreur'} : {type(erreur).__name__}: {erreur}"
    _pousser(f"[{horodatage}] ❌ {resume}", erreur=True)

    # Détail complet, une ligne par ligne (indenté, en 'info').
    for ligne in tb.splitlines():
        if ligne.strip():
            _pousser(f"    {ligne}")


def log_dev(message: str) -> None:
    """Message de développement libre dans le journal."""
    if not MODE_DEV:
        return
    _pousser(message)


def installer() -> None:
    """Installe les gestionnaires d'exceptions globaux + le handler Qt."""
    if not MODE_DEV:
        return

    def hook_exceptions(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        tb = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        # Toujours écrire sur stderr d'abord : l'UI peut ne pas exister encore.
        print(f"[FATAL] {exc_type.__name__}: {exc_value}\n{tb}",
              file=sys.stderr, flush=True)
        log_erreur(exc_value, contexte="Exception non gérée", traceback_str=tb)

    sys.excepthook = hook_exceptions

    def hook_thread(args):
        if issubclass(args.exc_type, SystemExit):
            return
        tb = "".join(
            traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)
        )
        print(f"[FATAL thread {args.thread.name}] {args.exc_type.__name__}: "
              f"{args.exc_value}\n{tb}", file=sys.stderr, flush=True)
        log_erreur(args.exc_value, contexte=f"Thread : {args.thread.name}",
                   traceback_str=tb)

    threading.excepthook = hook_thread

    def hook_non_retracable(unraisable):
        err = unraisable.exc_value or RuntimeError("Exception non retraçable")
        nom = getattr(unraisable.object, "__name__", repr(unraisable.object))
        tb = ""
        if unraisable.exc_traceback:
            tb = "".join(traceback.format_exception(
                unraisable.exc_type, unraisable.exc_value, unraisable.exc_traceback))
        log_erreur(err, contexte=f"Non retraçable : {nom}", traceback_str=tb)

    if hasattr(sys, "unraisablehook"):
        sys.unraisablehook = hook_non_retracable

    # Messages internes de Qt (warnings de layout, objets détruits, etc.).
    try:
        from PySide6.QtCore import qInstallMessageHandler

        def hook_qt(mode, contexte, message):
            val = mode.value if hasattr(mode, "value") else int(mode)
            libelles = {0: "DEBUG", 1: "WARNING", 2: "CRITICAL", 3: "FATAL", 4: "INFO"}
            libelle = libelles.get(val, "?")
            if val == 3:  # FATAL : Qt va arrêter le programme juste après.
                # Le dock Journal n'aura jamais le temps de l'afficher (souvent il
                # n'existe même pas encore, ex. plugin de plateforme introuvable) :
                # écrire sur stderr et, sous Linux, prévenir par une boîte de
                # dialogue du bureau, sans Qt.
                print(f"[Qt-FATAL] {message}", file=sys.stderr, flush=True)
                if sys.platform.startswith("linux"):
                    try:
                        from core.bibliotheques_linux import afficher_alerte
                        afficher_alerte("L'application s'est arrêtée au démarrage :\n\n"
                                        f"{message}")
                    except Exception:
                        pass
                _pousser(f"[Qt-{libelle}] {message}", erreur=True)
            elif val == 2:  # CRITICAL
                _pousser(f"[Qt-{libelle}] {message}", erreur=True)
            elif val == 1:  # WARNING
                _pousser(f"[Qt-{libelle}] {message}")
            # DEBUG/INFO ignorés pour ne pas noyer le journal.

        qInstallMessageHandler(hook_qt)
    except ImportError:
        pass


# ============================================================================
#                    SURVEILLANCE DES GELS ET PLANTAGES DURS
# ============================================================================
def preparer_fichier_incidents(chemin: str, horodatage: str) -> bool:
    """Prépare le fichier d'incidents d'une nouvelle session.

    Le fichier commence toujours par une seule ligne d'en-tête : tout ce qui
    suit a été écrit par `faulthandler`, donc signale un gel ou un plantage.
    Si la session précédente en a laissé un, le fichier est renommé en
    `<nom>.precedent` (l'ancien `.precedent` est remplacé) pour ne pas le perdre
    au redémarrage, et la fonction rend True. Ne lève jamais.
    """
    incident = False
    try:
        with open(chemin, encoding="utf-8", errors="replace") as f:
            lignes = [ligne for ligne in f.read().splitlines() if ligne.strip()]
        incident = len(lignes) > 1
    except OSError:
        pass  # premier lancement : pas encore de fichier
    if incident:
        try:
            os.replace(chemin, chemin + ".precedent")
        except OSError:
            pass
    try:
        with open(chemin, "w", encoding="utf-8") as f:
            f.write(f"Session ouverte le {horodatage}\n")
    except OSError:
        pass
    return incident


def installer_surveillance_gel(app, dossier: Optional[str] = None) -> Optional[str]:
    """Écrit la pile de tous les threads si l'interface se fige ou plante.

    Deux filets, tous deux tenus par `faulthandler`, dont le fil de garde est
    écrit en C : il n'a PAS besoin du GIL. C'est indispensable, car dans un
    interblocage GIL / Qt le thread de l'interface garde le GIL, et un fil de
    surveillance en Python ne s'exécuterait jamais.

    * plantage dur (violation d'accès, 0xC0000409…) : `faulthandler.enable` ;
    * gel : un QTimer de l'interface réarme `dump_traceback_later` toutes les
      2 s. Si l'interface ne répond plus pendant `DELAI_GEL_S`, la minuterie
      n'est plus réarmée et la pile de chaque thread part dans le fichier.

    Au démarrage suivant, un incident laissé par la session précédente est
    signalé dans le journal (le fichier est conservé en `.precedent`).
    Rend le chemin du fichier, ou None si la surveillance n'a pas pu démarrer.
    """
    global _fichier_incidents, _battement
    if not MODE_DEV or _fichier_incidents is not None:
        return None
    try:
        from PySide6.QtCore import QTimer
        if dossier is None:
            from core.fichiers_proteges import dossier_donnees
            dossier = dossier_donnees()
        chemin = os.path.join(dossier, NOM_FICHIER_INCIDENTS)
        horodatage = datetime.now().strftime("%d/%m/%Y %H:%M:%S")
        if preparer_fichier_incidents(chemin, horodatage):
            _pousser(
                "⚠ La session précédente s'est figée ou a planté : la pile des "
                f"threads est dans {chemin}.precedent",
                erreur=True,
            )
        # Tampon de ligne : l'en-tête est déjà écrit, faulthandler écrit
        # ensuite directement dans le descripteur, sans passer par ce tampon.
        _fichier_incidents = open(chemin, "a", encoding="utf-8", buffering=1)
        faulthandler.enable(file=_fichier_incidents, all_threads=True)

        def battre():
            # Appelé dans le thread de l'interface : s'il tourne, elle répond.
            faulthandler.dump_traceback_later(
                DELAI_GEL_S, repeat=False, file=_fichier_incidents
            )

        battre()
        # Parent = l'application : le minuteur ne devient pas une fenêtre et
        # meurt avec elle (voir CLAUDE.md, « Parentage »).
        _battement = QTimer(app)
        _battement.setInterval(INTERVALLE_BATTEMENT_MS)
        _battement.timeout.connect(battre)
        _battement.start()
        return chemin
    except Exception as exc:  # noqa: BLE001 — un outil de diagnostic ne bloque jamais le démarrage
        _pousser(f"Surveillance des gels indisponible : {exc}", erreur=True)
        arreter_surveillance_gel()
        return None


def arreter_surveillance_gel() -> None:
    """Coupe la surveillance (sortie du programme). Sans effet si inactive.

    À appeler AVANT l'attente de fin des flux : la fermeture peut prendre
    quelques secondes sans boucle d'événements, ce qui n'est pas un gel.
    """
    global _fichier_incidents, _battement
    if _battement is not None:
        try:
            _battement.stop()
        except RuntimeError:
            pass  # QTimer déjà détruit avec l'application
        _battement = None
    try:
        faulthandler.cancel_dump_traceback_later()
        if faulthandler.is_enabled():
            faulthandler.disable()
    except Exception:  # noqa: BLE001
        pass
    if _fichier_incidents is not None:
        try:
            _fichier_incidents.close()
        except OSError:
            pass
        _fichier_incidents = None
