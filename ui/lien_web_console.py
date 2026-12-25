"""ui/lien_web_console.py — geste « Ouvrir dans une console (reste ouvert) ».

Partagé par le Tableau de bord et la page Applications. La logique (commande
`ssh`, clé du serveur épinglée) vit dans `core/lien_web_console.py` ; ici, on
ne fait que lancer la console, prévenir l'utilisateur et ouvrir le navigateur
dès que le lien répond (sondage local par QTimer : rien ne bloque l'interface).
"""
from __future__ import annotations

import os
import webbrowser

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QMessageBox

from core.cles_hote import magasin_normalise
from core.fichiers_proteges import dossier_donnees, lire_json
from core.lien_web_console import (
    ecrire_known_hosts_epingle,
    lancer_lien_console,
    port_repond,
)
from core.ssh_tunnel import find_free_local_port
from core.terminal_externe import TerminalIndisponible
from ui.helpers import show_error

# Libellé et infobulle communs aux deux pages.
LIBELLE_LIEN_CONSOLE = "Ouvrir dans une console (reste ouvert)"
AIDE_LIEN_CONSOLE = (
    "Ouvre l'interface web par une fenêtre de console à part. Le lien reste "
    "valable même quand l'app est fermée, jusqu'à ce que vous fermiez cette "
    "fenêtre ou redémarriez le PC. Votre clé est utilisée s'il y en a une, "
    "sinon le mot de passe se tape dans la console."
)

# Sondage du port local : toutes les secondes, pendant 3 minutes au plus
# (le temps de taper un mot de passe).
_INTERVALLE_MS = 1000
_ESSAIS_MAX = 180


def ouvrir_lien_console(parent, ssh, config, services, conteneur: str,
                        port_distant: int, schema: str = "http") -> None:
    """Lance la console qui tient le lien, puis ouvre le navigateur quand il répond."""
    # En simulation, il n'y a pas de vrai serveur à joindre avec `ssh`.
    if type(ssh).__name__ == "FakeSshService":
        show_error(parent, "Lien dans une console",
                   "Indisponible en mode simulation : il faut un vrai serveur.")
        return
    cible = getattr(ssh, "cible_connectee", lambda: None)()
    if not cible:
        show_error(parent, "Lien dans une console", "Non connecté au serveur.")
        return
    hote, port_ssh = cible[0], int(cible[1])
    dossier = dossier_donnees()
    connues = magasin_normalise(lire_json(os.path.join(dossier, "known_hosts.json")))
    try:
        fichier = ecrire_known_hosts_epingle(
            hote, port_ssh, connues, dossier
        )
        port_local = find_free_local_port(int(port_distant))
        processus = lancer_lien_console(
            hote, port_ssh, config.get("user") or "", config.get("key_path") or "",
            port_local, int(port_distant), fichier,
        )
    except (TerminalIndisponible, OSError) as exc:
        show_error(parent, "Lien dans une console", str(exc))
        return

    url = f"{schema}://localhost:{port_local}"
    evenement = getattr(services, "evenement", None)
    if evenement is not None:
        evenement("applications", f"Lien web ouvert dans une console pour {conteneur}",
                  "info", f"Adresse sur ce PC : {url}. Fermer la console coupe le lien.")

    # Sondage : timer rattaché à la page, arrêté dès qu'on a une réponse.
    timer = QTimer(parent)
    timer.setInterval(_INTERVALLE_MS)
    essais = [0]

    def verifier():
        essais[0] += 1
        if port_repond(port_local):
            timer.stop()
            timer.deleteLater()
            webbrowser.open(url)
            return
        if processus.poll() is not None:
            timer.stop()
            timer.deleteLater()
            show_error(
                parent, "Lien dans une console",
                "La console s'est fermée avant que le lien réponde (mot de passe "
                "refusé, clé du serveur différente, ou fenêtre fermée).",
            )
            return
        if essais[0] >= _ESSAIS_MAX:
            timer.stop()
            timer.deleteLater()
            show_error(
                parent, "Lien dans une console",
                f"Le lien ne répond pas encore. Quand la console sera prête, "
                f"ouvrez vous-même {url} dans le navigateur.",
            )

    timer.timeout.connect(verifier)
    timer.start()

    QMessageBox.information(
        parent, "Lien dans une console",
        "Une fenêtre de console vient de s'ouvrir. Si un mot de passe est demandé, "
        "tapez-le dedans.\n\n"
        "Laissez-la ouverte : le lien reste valable même app fermée. Fermez-la "
        "pour couper le lien (il s'arrête aussi au redémarrage du PC).\n\n"
        f"Le navigateur s'ouvrira tout seul sur {url} dès que le lien répondra.",
    )
