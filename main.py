"""main.py — point d'entrée de l'application Gestionnaire Serveur.

Options :
  --fake   : service SSH factice (fixtures) + connexion automatique. Permet de
             développer/démontrer l'appli sans serveur ni Docker.
  --smoke  : test de fumée — quitte tout seul après 3 s (code 0 si aucune
             exception n'a été levée au démarrage).
"""
from __future__ import annotations

import argparse
import sys

# Sous Linux, vérifier les bibliothèques graphiques du système AVANT d'importer
# Qt : s'il en manque une, Qt s'arrêterait sans fenêtre ni message visible.
# Seulement au lancement réel (pas quand un test importe ce module).
if __name__ == "__main__" and sys.platform.startswith("linux"):
    from core.bibliotheques_linux import verifier_ou_quitter
    verifier_ou_quitter()

from PySide6.QtCore import QLockFile, QThreadPool, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QMessageBox

from common_styles import appliquer_theme_application, choisir_theme, resource_path
from core.config import Config, chemin_config_simulation
from core.vault import Vault


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Gestionnaire de serveur Docker par SSH.")
    parser.add_argument("--fake", action="store_true",
                        help="Mode simulation : service SSH factice + connexion auto.")
    parser.add_argument("--smoke", action="store_true",
                        help="Test de fumée : quitte après 3 s (code 0 attendu).")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)

    # Capture des erreurs vers le dock Journal (outil de dev). Installé tôt
    # pour attraper aussi les plantages du démarrage.
    from dev_hook import installer as _installer_hook_dev
    _installer_hook_dev()

    app = QApplication(sys.argv)
    app.setApplicationName("Gestionnaire Serveur")
    # Gel ou plantage dur : pile de tous les threads écrite dans un fichier,
    # car ni l'un ni l'autre ne lève d'exception (voir dev_hook).
    from dev_hook import installer_surveillance_gel
    installer_surveillance_gel(app)
    if sys.platform == "win32":
        # Identifiant propre : sans lui, la barre des tâches regroupe la fenêtre
        # sous l'icône de python.exe au lieu de celle du logo.
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
            "Yannis.GestionnaireServeur")
    # Icône posée sur l'application : toutes les fenêtres et dialogues l'héritent.
    app.setWindowIcon(QIcon(resource_path("assets/logo.ico")))
    # Dossier de l'appli en lecture seule (Program Files, /opt…) : rien ne
    # pourrait être enregistré, et les réglages se perdraient sans un mot.
    from core.fichiers_proteges import dossier_donnees, dossier_inscriptible
    dossier_config = dossier_donnees()
    if not dossier_inscriptible(dossier_config):
        QMessageBox.critical(
            None,
            "Dossier en lecture seule",
            "L'application range ses réglages dans son propre dossier :\n\n"
            f"{dossier_config}\n\n"
            "Windows (ou Linux) n'y autorise pas l'écriture. Déplacez le dossier "
            "complet de l'application ailleurs, par exemple dans Documents, puis "
            "relancez-la.",
        )
        return 1

    # La configuration est lue AVANT le thème : le mode clair / sombre / système
    # choisi dans Affichage > Thème… doit être posé avant le premier widget.
    if args.fake:
        # Simulation : configuration (et donc coffre, historique, données par
        # serveur) à part, pour que la démo ne laisse aucune trace dans la
        # vraie. Seul le thème est repris de la vraie configuration, lue sans
        # être modifiée.
        config = Config(chemin_config_simulation())
        if not config.get("host"):
            # Première démo : un serveur fictif nommé, plutôt qu'un titre vide.
            config.set("host", "serveur-demo")
            config.set("user", "demo")
        try:
            theme = Config().get("theme")
        except Exception:  # noqa: BLE001 — vraie config illisible : thème par défaut
            theme = config.get("theme")
    else:
        config = Config()
        theme = config.get("theme")
    try:
        choisir_theme(theme)
    except Exception:  # noqa: BLE001 — un réglage illisible ne bloque pas le démarrage
        choisir_theme("systeme")
    appliquer_theme_application(app)

    # Une seule fenêtre à la fois par configuration : deux copies ouvertes
    # réécriraient les mêmes fichiers (réglages, clés d'hôte, historiques).
    verrou = QLockFile(config.path + ".verrou")
    verrou.setStaleLockTime(0)  # verrou d'un programme planté : repris
    if not verrou.tryLock(100):
        if not args.smoke:
            QMessageBox.information(
                None,
                "Déjà ouverte",
                "L'application est déjà ouverte sur ce PC. Revenez à sa fenêtre "
                "(barre des tâches). Si vous venez de la fermer, attendez "
                "quelques secondes puis relancez-la.",
            )
        return 1

    try:
        return _executer(app, args, config, theme)
    finally:
        verrou.unlock()


def _executer(app, args, config, theme) -> int:
    """Suite du démarrage, une fois le verrou d'instance pris."""
    from dev_hook import arreter_surveillance_gel
    vault = Vault(config)

    ssh = None
    window = None

    # Verrou maître : hors simulation, exiger le mot de passe.
    vault_state = vault.storage_state()
    interactive_lock = not args.fake and not args.smoke
    if vault_state == "incomplete" and interactive_lock:
        QMessageBox.critical(
            None,
            "Mots de passe mémorisés incomplets",
            "Les mots de passe mémorisés ne peuvent pas être lus car vault.meta "
            "ou vault.enc manque.\n\n"
            "Aucun fichier n'a été modifié. Restaurez les deux fichiers depuis "
            "la même sauvegarde, puis relancez l'application.",
        )
        return 1
    if vault_state == "ready" and interactive_lock:
        from ui.unlock_dialog import UnlockDialog, MainWindowLoader

        loader = MainWindowLoader(args.fake, config, vault, smoke=args.smoke)
        dialog = UnlockDialog(vault)
        dialog.set_loader(loader)
        dialog.unlocked.connect(loader.on_unlocked)

        if not dialog.exec():
            return 1

        ssh = loader.ssh
        window = loader.window
    else:
        # Pas de verrou (ou mode simulation) : chargement direct.
        from core.fichiers_proteges import proteger_existants
        from core.ssh import make_ssh_service
        from ui.main_window import MainWindow

        proteger_existants()
        ssh = make_ssh_service(args.fake, config)
        window = MainWindow(ssh, config, fake=args.fake, vault=vault)
        window.show()

        if args.fake:
            # Connexion automatique en simulation
            ssh.connect_to(
                config.get("host"),
                config.get("port"),
                config.get("user"),
                config.get("key_path"),
            )

        if not args.smoke:
            QTimer.singleShot(0, window.run_post_startup)

    if args.smoke:
        QTimer.singleShot(3000, app.quit)

    code = app.exec()
    # La fermeture qui suit n'a plus de boucle d'événements : ce n'est pas un gel.
    arreter_surveillance_gel()

    # Un suivi encore vivant ici a son QThread en cours.
    if ssh:
        ssh.attendre_fin_des_flux()
        # Connexion fermée : les commandes encore en vol échouent tout de suite,
        # puis on laisse au pool 3 s au plus. Sans cela, le processus restait
        # vivant, invisible, jusqu'à la fin de la plus longue (délai 60 à 900 s).
        fermer = getattr(ssh, "fermer_pour_sortie", None)
        if callable(fermer):
            fermer()
    pool = QThreadPool.globalInstance()
    pool.clear()
    pool.waitForDone(3000)
    return code


if __name__ == "__main__":
    sys.exit(main())
