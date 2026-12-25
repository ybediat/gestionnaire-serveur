"""ui/redemarrage_controleur.py — orchestration du redémarrage piloté (brique 44).

La carte « Redémarrer le serveur » (`modules/sante.py`) fait `confirm_action`
puis `preparer_sudo` sur le geste explicite du clic, exactement comme les
autres actions sensibles de la page — puis passe la main ICI. Ce contrôleur
prend en charge tout ce qui n'existe pas encore dans l'appli (cf. la brique,
« Décision structurante n°1 ») : attendre que le serveur tombe puis revienne,
déverrouiller le disque si besoin (dropbear-initramfs), se reconnecter. La
carte n'affiche QUE la progression (`progression`, `termine`) — logé près du
propriétaire de la connexion persistante, il est possédé et instancié par
`ui/main_window.py`.

Threads — à lire avant de toucher à ce fichier. `core.ssh.sonde_ssh` et
`core.deverrouillage.Deverrouillage.deverrouiller` sont BLOQUANTS (réseau) :
jamais appelés depuis le thread UI. Ils tournent dans un
`threading.Thread(daemon=True)` **ordinaire**, PAS un QThread : CLAUDE.md est
formel sur ce point (« un flux se joint dès qu'il n'y a plus de boucle
d'événements ») — un QThread encore actif quand son objet est détruit fait
planter Qt (0xC0000409). Un thread démon Python ordinaire n'a pas ce piège :
livré à lui-même en fin de programme, Python le tue sans qu'aucun objet Qt ne
soit détruit en cours d'exécution — aucun `attendre_fin` n'est donc nécessaire
ici. Le résultat revient au thread UI par un signal Qt (`_sonde_faite`,
`_unlock_faite`) : Qt met automatiquement la livraison en file d'attente vers
le thread propriétaire du contrôleur, quel que soit le thread qui a émis —
c'est le même mécanisme, déjà éprouvé, que `SshService.run_async`.
"""
from __future__ import annotations

import threading
import time
from dataclasses import replace
from typing import Callable

from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtWidgets import QInputDialog, QLineEdit, QMessageBox

from core.deverrouillage import (
    cible_depuis_config,
    deverrouillage_configure,
    make_deverrouillage,
)
from core.cles_ssh import cle_privee_chiffree
from core.journal import journal
from core.redemarrage import DESTINATION_REDEMARRAGE
from core.ssh import SONDE_DROPBEAR, SONDE_RIEN, SONDE_SSH, sonde_ssh

# Cadence de la sonde de port (secondes) : assez rapprochée pour une carte
# réactive, assez espacée pour ne pas matraquer le réseau ni le journal.
_INTERVALLE_SONDE = 2.0
_TIMEOUT_SONDE = 2.0  # timeout d'une tentative de connexion TCP

# Budgets globaux, en secondes — jamais une attente infinie :
#   * chute : le temps que sshd s'arrête réellement (on continue quand même
#     au-delà, voir _on_sonde_faite — mieux vaut risquer un « retour »
#     détecté trop tôt que bloquer la carte indéfiniment) ;
#   * retour : le temps d'un boot complet, fsck compris, MAIS remis à zéro à
#     chaque étape franchie (chute confirmée, déverrouillage réussi) — le
#     budget porte sur une seule étape d'attente, jamais sur la séquence
#     entière.
_MAX_ATTENTE_CHUTE = 60
_MAX_ATTENTE_RETOUR = 300
# Le port SSH répond mais la connexion échoue (clé absente de ce PC, compte
# refusé…) : au-delà de ce nombre d'échecs d'affilée, on s'arrête en donnant
# la raison. Avant le 24/12/2026, chaque échec relançait l'attente avec un
# budget neuf : la séquence tournait sans fin, sans dire pourquoi.
_MAX_ECHECS_RECONNEXION = 3


def raison_echec_reconnexion(etat: str) -> str:
    """Raison lisible d'un état « erreur: … » de `SshService.state_changed`."""
    texte = (etat or "").strip()
    if not texte.lower().startswith("erreur"):
        return ""
    return texte.split(":", 1)[1].strip() if ":" in texte else ""


class RedemarrageControleur(QObject):
    """Séquence « attente → déverrouillage → reconnexion » (brique 44).

    Instancié UNE fois par `MainWindow` (la connexion, `self._ssh`, et la
    config routée par profil ne changent pas d'identité d'un profil à
    l'autre) : pas besoin de le recréer à chaque bascule de serveur, il relit
    `config.get(...)` à chaque appel et suit donc toujours le profil actif.
    """

    # (niveau, texte) — niveau ∈ "info" / "reussite" / "probleme" (brique 24),
    # pour que la carte réutilise directement `ui.helpers.NIVEAU_COLORS`.
    progression = Signal(str, str)
    # Séquence terminée (succès ou abandon) : la carte réactive son bouton.
    termine = Signal()

    # Signaux internes de re-routage vers le thread UI (voir docstring du module).
    # (phase, ssh_ok, dropbear_ok, hôte où dropbear a répondu)
    _sonde_faite = Signal(str, bool, bool, str)
    _unlock_faite = Signal(bool, str, bool)  # (ok, message, connexion_etablie)
    # Le dropbear présente une clé jamais vue : (empreinte, type, blob, liste perdue ?).
    _cle_inconnue_vue = Signal(str, str, str, bool)

    def __init__(self, ssh, config, evenement: Callable[..., None],
                reconnecter: Callable[[], None], fake: bool,
                parent_widget=None,
                phrase_cle: Callable[[str], str | None] | None = None):
        super().__init__(parent_widget)
        # Rend la phrase de passe d'une clé SSH protégée (None si annulée ou
        # fausse) : `MainWindow._phrase_cle_verifiee`.
        self._phrase_cle = phrase_cle
        # Passphrase du disque gardée en mémoire vive le temps que
        # l'utilisateur confirme une clé de dropbear inconnue, puis oubliée.
        self._passphrase_attente: str | None = None
        self._ssh = ssh
        self._config = config
        self._evenement = evenement
        self._reconnecter = reconnecter
        self._fake = fake
        self._parent_widget = parent_widget

        self._en_cours = False
        self._phase = ""                 # "chute" | "retour" | ""
        self._tenter_deverrouillage = False
        self._debut_phase = 0.0
        self._deverrouillage_en_cours = False
        # Cibles gelées au lancement, avant la déconnexion SSH du reboot.
        self._cibles_sequence: tuple[str, int, str, int] | None = None
        # True quand la séquence courante a été (re)démarrée par
        # `reprendre_attente` — aucun reboot n'a été envoyé, ce qui change les
        # libellés d'issue (voir `_reussir` et le timeout de `_on_sonde_faite`).
        self._reprise = False
        # Échecs de connexion SSH d'affilée alors que le port répondait.
        self._echecs_reconnexion = 0
        # Hôte sous lequel dropbear a répondu (adresse principale ou repli
        # local) : c'est là qu'on envoie la passphrase.
        self._hote_dropbear_vu = ""
        # `state_changed` branché sur `_on_etat_reconnexion` (à débrancher si
        # la séquence est abandonnée pendant une reconnexion).
        self._reconnexion_en_attente = False

        self._sonde_faite.connect(self._on_sonde_faite)
        self._unlock_faite.connect(self._on_unlock_faite)
        self._cle_inconnue_vue.connect(self._on_cle_inconnue)

    def en_cours(self) -> bool:
        return self._en_cours

    def reprendre_attente(self) -> bool:
        """Relance la surveillance SSH/Dropbear sans renvoyer de reboot.

        Sert au bouton de l'Accueil après un délai dépassé, ou si
        l'application a été rouverte pendant un démarrage lent. La présence
        d'une cible Dropbear configurée suffit ici pour la sonder : cette
        reprise doit justement rester utile quand la détection distante faite
        avant le reboot n'a pas pu aboutir.

        Rend False (et ne change rien) si une séquence tourne déjà, si la
        connexion est active, ou si le profil n'a pas d'hôte : sans hôte,
        `socket.create_connection(("", port))` viserait une cible locale et
        pourrait « voir » un port du PC.
        """
        if self._en_cours or self._ssh.is_connected():
            return False
        if not (self._config.get("host") or "").strip():
            return False
        self._en_cours = True
        self._reprise = True
        self._echecs_reconnexion = 0
        self._phase = "retour"
        self._debut_phase = time.monotonic()
        self._deverrouillage_en_cours = False
        self._cibles_sequence = self._resoudre_cibles()
        self._tenter_deverrouillage = deverrouillage_configure(self._config)
        cibles = "SSH et Dropbear" if self._tenter_deverrouillage else "SSH"
        self._emettre(
            "info",
            f"Nouvelle surveillance du retour ({cibles}) — aucun redémarrage "
            "n'est envoyé…",
        )
        self._planifier_sonde(0)
        return True

    # ---------------------------------------------------------------- lancer
    def lancer(self, cmd_reboot: str, stdin_reboot: str | None,
              tenter_deverrouillage: bool) -> None:
        """Envoie la commande de reboot puis démarre la séquence d'attente.

        `cmd_reboot`/`stdin_reboot` sont déjà préparés par la carte
        (`confirm_action` + `preparer_sudo`) : ce contrôleur ne construit ni
        ne confirme rien, il exécute. `tenter_deverrouillage` vient de la
        dernière détection connue de la carte (LUKS + dropbear prêt CÔTÉ
        SERVEUR + clé configurée CÔTÉ PC) : si False, le déverrouillage n'est
        JAMAIS tenté — l'attente ne porte alors que sur le port SSH normal,
        comme l'exige la brique sur un profil non chiffré.
        """
        if self._en_cours:
            return
        self._cibles_sequence = self._resoudre_cibles()
        self._en_cours = True
        self._reprise = False
        self._echecs_reconnexion = 0
        self._tenter_deverrouillage = tenter_deverrouillage
        self._emettre("info", "Envoi de la demande de redémarrage…")
        self._evenement(DESTINATION_REDEMARRAGE, "Redémarrage demandé", "info")
        self._ssh.run_async(cmd_reboot, self._sur_envoi_reboot, input_data=stdin_reboot)

    def _sur_envoi_reboot(self, _result) -> None:
        """Le résultat n'est JAMAIS inspecté : la connexion tombe normalement
        (`sudo reboot` tue la session qui l'a lancée), et la brique est
        explicite : ce n'est pas une erreur à afficher comme telle.
        """
        self._ssh.disconnect()
        self._phase = "chute"
        self._debut_phase = time.monotonic()
        self._emettre("info", "Redémarrage en cours : le serveur va s'arrêter puis revenir…")
        self._planifier_sonde(0)

    # --------------------------------------------------------- sonde de port
    def _cible_ssh_connectee(self) -> tuple[str, int] | None:
        """Cible réellement ouverte, si le service SSH sait la fournir."""
        obtenir = getattr(self._ssh, "cible_connectee", None)
        if not callable(obtenir):
            return None
        try:
            cible = obtenir()
            if cible is None:
                return None
            host, port = cible
            host = str(host or "").strip()
            port = int(port)
        except (TypeError, ValueError):
            return None
        return (host, port) if host and port > 0 else None

    def _resoudre_cibles(self) -> tuple[str, int, str, int]:
        """Résout SSH/Dropbear, en préférant la cible SSH réellement ouverte."""
        host_ssh = self._config.get("host") or ""
        port_ssh = int(self._config.get("port") or 0)
        cible_active = self._cible_ssh_connectee()
        if cible_active is not None:
            host_ssh, port_ssh = cible_active
        cible = cible_depuis_config(self._config, host_normal=host_ssh)
        return host_ssh, port_ssh, cible.host, cible.port

    def _cibles(self) -> tuple[str, int, str, int]:
        """(hôte SSH, port SSH, hôte Dropbear, port Dropbear) de la séquence."""
        return self._cibles_sequence or self._resoudre_cibles()

    def _planifier_sonde(self, delai_ms: int) -> None:
        QTimer.singleShot(delai_ms, self._lancer_sonde)

    def _cibles_de_repli(self, host_ssh: str) -> tuple[str, int, str]:
        """Adresse de repli du profil (`alt_host`, souvent l'IP locale) :
        (hôte SSH, port SSH, hôte Dropbear), ou ("", 0, "") sans repli.

        `connect_to` essaie déjà ce repli pour la connexion : les sondes
        doivent regarder aux mêmes endroits, sinon un serveur joignable
        seulement par son adresse locale n'est jamais vu revenir."""
        alt = str(self._config.get("alt_host") or "").strip()
        if not alt or alt == host_ssh:
            return "", 0, ""
        try:
            alt_port = int(self._config.get("alt_port") or self._config.get("port") or 0)
        except (TypeError, ValueError):
            alt_port = 0
        return alt, alt_port, cible_depuis_config(self._config, host_normal=alt).host

    def _lancer_sonde(self) -> None:
        if not self._en_cours or self._deverrouillage_en_cours:
            return
        host_ssh, port_ssh, host_drop, port_drop = self._cibles()
        alt_ssh, alt_port, alt_drop = self._cibles_de_repli(host_ssh)
        phase = self._phase
        tenter_drop = self._tenter_deverrouillage

        def probe():
            # La BANNIÈRE SSH est lue, pas seulement le port TCP (24/12/2026) :
            # depuis un réseau tiers, un port « ouvert » peut n'être qu'un
            # pare-feu qui accepte tout, ou une autre machine à la même
            # adresse privée. Seul un vrai serveur SSH compte comme « revenu ».
            principal = sonde_ssh(host_ssh, port_ssh, timeout=_TIMEOUT_SONDE)
            if phase == "chute":
                self._sonde_faite.emit(phase, principal == SONDE_SSH, False, "")
                return
            ssh_ok = principal == SONDE_SSH
            if not ssh_ok and alt_ssh and alt_port:
                ssh_ok = sonde_ssh(alt_ssh, alt_port, timeout=_TIMEOUT_SONDE) == SONDE_SSH
            hote_drop = ""
            if not ssh_ok and tenter_drop and port_drop:
                # Dropbear réglé sur le port SSH lui-même : sa bannière suffit.
                if principal == SONDE_DROPBEAR and port_drop == port_ssh:
                    hote_drop = host_drop
                elif sonde_ssh(host_drop, port_drop, timeout=_TIMEOUT_SONDE) != SONDE_RIEN:
                    hote_drop = host_drop
                elif alt_drop and alt_drop != host_drop and sonde_ssh(
                        alt_drop, port_drop, timeout=_TIMEOUT_SONDE) != SONDE_RIEN:
                    hote_drop = alt_drop
            self._sonde_faite.emit(phase, ssh_ok, bool(hote_drop), hote_drop)

        threading.Thread(target=probe, daemon=True).start()

    def _on_sonde_faite(self, phase: str, ssh_ok: bool, dropbear_ok: bool,
                        hote_dropbear: str = "") -> None:
        if not self._en_cours or phase != self._phase:
            return  # séquence terminée/abandonnée entre-temps, ou sonde périmée
        if dropbear_ok:
            self._hote_dropbear_vu = hote_dropbear
        ecoule = time.monotonic() - self._debut_phase

        if phase == "chute":
            if not ssh_ok:
                self._demarrer_phase_retour()
                return
            if ecoule > _MAX_ATTENTE_CHUTE:
                # Le port répond encore après une minute : soit le reboot est
                # lent à partir, soit sshd a redémarré très vite (service
                # relancé plutôt qu'un vrai reboot). On avance quand même —
                # mieux vaut risquer une détection prématurée que bloquer la
                # carte indéfiniment (voir la docstring de la classe).
                self._emettre("info", "Le serveur met du temps à s'arrêter — poursuite de l'attente…")
                self._demarrer_phase_retour()
                return
            self._planifier_sonde(int(_INTERVALLE_SONDE * 1000))
            return

        # phase == "retour"
        if ssh_ok:
            self._sur_retour_ssh()
            return
        if dropbear_ok:
            self._demander_passphrase()
            return
        if ecoule > _MAX_ATTENTE_RETOUR:
            titre = ("Serveur toujours injoignable" if self._reprise
                     else "Serveur injoignable après le redémarrage")
            self._echouer(
                titre,
                "Le serveur ne répond toujours pas après plusieurs minutes. Vous "
                "pouvez relancer les sondes sans renvoyer de redémarrage avec "
                "« Surveiller le retour » (menu Fichier), ou le vérifier "
                "manuellement.",
            )
            return
        self._planifier_sonde(int(_INTERVALLE_SONDE * 1000))

    def _demarrer_phase_retour(self) -> None:
        self._phase = "retour"
        self._debut_phase = time.monotonic()
        self._emettre("info", "En attente du retour du serveur…")
        self._planifier_sonde(int(_INTERVALLE_SONDE * 1000))

    # ------------------------------------------------------- déverrouillage
    def _demander_passphrase(self) -> None:
        self._deverrouillage_en_cours = True
        self._emettre(
            "info",
            "Le serveur répond sur le déverrouillage distant : saisissez votre passphrase.",
        )
        passphrase, ok = QInputDialog.getText(
            self._parent_widget,
            "Déverrouiller le disque",
            "Le serveur attend la passphrase du disque chiffré pour poursuivre "
            "son démarrage.\nElle n'est JAMAIS enregistrée : gardée en mémoire "
            "le temps de l'envoyer, puis oubliée.",
            QLineEdit.Password,
        )
        if not ok or not passphrase:
            self._deverrouillage_en_cours = False
            self._echouer(
                "Échec du déverrouillage à distance",
                "Saisie annulée : débloque le serveur manuellement (accès "
                "physique) ou relancez un redémarrage.",
            )
            return
        self._lancer_deverrouillage(passphrase)

    def _lancer_deverrouillage(self, passphrase: str,
                               cle_approuvee: tuple[str, str] | None = None) -> None:
        cible = cible_depuis_config(self._config, host_normal=self._cibles()[0])
        if self._hote_dropbear_vu:
            # Là où dropbear a vraiment répondu (adresse de repli comprise).
            cible = replace(cible, host=self._hote_dropbear_vu)
        phrase_cle = ""
        if not self._fake and cible.key_path and cle_privee_chiffree(cible.key_path):
            # Clé protégée par une phrase de passe (contre-relecture sécurité du
            # 21/12/2026) : sans elle, la connexion à dropbear échouait au
            # démarrage et il fallait déverrouiller sur place.
            phrase = self._phrase_cle(cible.key_path) if self._phrase_cle else None
            if not phrase:
                self._deverrouillage_en_cours = False
                self._echouer(
                    "Échec du déverrouillage à distance",
                    "La clé SSH du déverrouillage est protégée par une phrase de "
                    "passe, qui n'a pas été donnée (ou est fausse) : la passphrase "
                    "du disque n'a pas été envoyée. Relancez avec « Surveiller le "
                    "retour » (menu Fichier), ou débloque le serveur sur place.",
                )
                return
            phrase_cle = phrase
        service = make_deverrouillage(self._fake, cible, phrase_cle=phrase_cle,
                                      cle_approuvee=cle_approuvee)
        self._emettre("info", "Déverrouillage en cours…")

        def travail():
            ok, message, connexion_etablie = service.deverrouiller(passphrase)
            inconnue = getattr(service, "cle_inconnue", None)
            if inconnue is not None:
                # Rien n'est parti : on garde la passphrase le temps de la question.
                self._passphrase_attente = passphrase
                self._cle_inconnue_vue.emit(inconnue.empreinte, inconnue.type_cle,
                                            inconnue.blob, bool(inconnue.perdu))
                return
            self._unlock_faite.emit(ok, message, connexion_etablie)

        threading.Thread(target=travail, daemon=True).start()

    def _on_cle_inconnue(self, empreinte: str, type_cle: str, blob: str, perdu: bool) -> None:
        """Le dropbear présente une clé jamais vue ni épinglée sur ce PC :
        l'empreinte est montrée et la passphrase ne part qu'après un « oui »
        (contre-relecture sécurité du 21/12/2026). « Annuler » par défaut."""
        passphrase, self._passphrase_attente = self._passphrase_attente, None
        if not self._en_cours or not passphrase:
            self._deverrouillage_en_cours = False
            return
        boite = QMessageBox(self._parent_widget)
        boite.setWindowTitle("Déverrouillage distant : vérifier la clé")
        boite.setIcon(QMessageBox.Warning)
        if perdu:
            boite.setText("La liste des clés connues du déverrouillage a été perdue : "
                          "la clé présentée ne peut pas être vérifiée automatiquement.")
        else:
            boite.setText("Ce PC n'a encore jamais vu la clé du déverrouillage distant "
                          "de ce serveur.")
        boite.setInformativeText(
            f"Empreinte de la clé présentée :\n{empreinte}\n\n"
            "Si quelqu'un se fait passer pour le serveur, c'est lui qui recevrait la "
            "passphrase du disque. Sur votre réseau habituel, juste après avoir "
            "installé le déverrouillage, le risque est faible ; ailleurs, préférez "
            "déverrouiller sur place.\n\n"
            "Pour ne plus voir cette question : une fois le serveur démarré, ouvrez "
            "Tableau de bord → Supervision avec le mot de passe sudo saisi, l'appli "
            "relit et retient la vraie clé.\n\n"
            "Envoyer la passphrase à ce serveur ?"
        )
        oui = boite.addButton("Faire confiance et déverrouiller", QMessageBox.YesRole)
        non = boite.addButton("Annuler", QMessageBox.NoRole)
        boite.setDefaultButton(non)
        boite.exec()
        if boite.clickedButton() is not oui:
            self._deverrouillage_en_cours = False
            self._echouer(
                "Échec du déverrouillage à distance",
                "Clé du déverrouillage non confirmée : la passphrase n'a pas été "
                "envoyée. Débloquez le serveur sur place, ou relancez « Surveiller le "
                "retour » (menu Fichier).",
            )
            return
        journal.info(f"Clé du déverrouillage distant acceptée ({empreinte}).")
        self._lancer_deverrouillage(passphrase, (type_cle, blob))

    def _on_unlock_faite(self, ok: bool, message: str, connexion_etablie: bool) -> None:
        self._deverrouillage_en_cours = False
        if not self._en_cours:
            return
        if ok:
            self._emettre("reussite", message)
            self._demarrer_phase_retour()
            return
        if not connexion_etablie:
            # Échec AVANT même d'avoir pu parler à cryptroot-unlock (clé
            # refusée par dropbear, port fermé entre-temps...) : la passphrase
            # n'y est pour rien, la reproposer bouclerait indéfiniment sur un
            # échec qu'aucune saisie ne peut résoudre (constaté 19/08/2026).
            self._echouer(
                "Échec du déverrouillage à distance",
                message + " La clé configurée pour le déverrouillage distant ne "
                "correspond peut-être plus à celle posée dans l'initramfs "
                "(clé SSH changée, ou étape « Reconstruire l'initramfs » du "
                "parcours « Base saine » pas relancée depuis) : vérifiez ce "
                "chapitre avant de redémarrer à nouveau, ou débloque le "
                "serveur manuellement (accès physique).",
            )
            return
        self._emettre("probleme", message)
        self._demander_passphrase()  # reproposer la saisie — l'utilisateur peut annuler pour sortir

    # ------------------------------------------------------------ retour SSH
    def _sur_retour_ssh(self) -> None:
        self._emettre("info", "Le serveur répond de nouveau : reconnexion…")
        self._ssh.state_changed.connect(self._on_etat_reconnexion)
        self._reconnexion_en_attente = True
        # `reconnecter` (MainWindow.request_connect) rend False sans même
        # appeler `connect_to` si l'utilisateur annule la saisie du mot de
        # passe : sans ce garde, plus AUCUN `state_changed` n'arriverait et la
        # séquence resterait figée sur « reconnexion… » pour toujours.
        lance = self._reconnecter()
        if not lance:
            self._ssh.state_changed.disconnect(self._on_etat_reconnexion)
            self._reconnexion_en_attente = False
            self._echouer(
                "Serveur injoignable après le redémarrage",
                "Reconnexion annulée (mot de passe non saisi). Reconnectez-vous "
                "(menu Fichier → Se connecter) quand vous êtes prêt.",
            )

    def _on_etat_reconnexion(self, state: str) -> None:
        if state == "connecté" or state.startswith("erreur"):
            self._reconnexion_en_attente = False
        if state == "connecté":
            self._ssh.state_changed.disconnect(self._on_etat_reconnexion)
            self._reussir()
        elif state.startswith("erreur"):
            self._ssh.state_changed.disconnect(self._on_etat_reconnexion)
            raison = raison_echec_reconnexion(state)
            self._echecs_reconnexion += 1
            if self._echecs_reconnexion >= _MAX_ECHECS_RECONNEXION:
                # Le port répond mais SSH refuse toujours : attendre davantage
                # ne changera rien (clé, compte, mot de passe…). On le dit.
                titre = ("Serveur toujours injoignable" if self._reprise
                         else "Serveur injoignable après le redémarrage")
                self._echouer(
                    titre,
                    "Le serveur répond, mais la connexion SSH échoue à chaque essai"
                    + (f" : {raison}" if raison else ".")
                    + " Vérifiez la clé SSH et le compte de ce serveur dans les "
                    "Réglages (le fichier de la clé existe-t-il sur ce PC ?), puis "
                    "« Se connecter ».",
                )
                return
            # Le port répondait, mais la connexion SSH elle-même a échoué
            # (service pas totalement levé, ...) : on retente l'attente
            # plutôt que d'abandonner sur un simple faux départ.
            detail = f" ({raison})" if raison else ""
            self._emettre("info", f"Reconnexion impossible pour l'instant{detail}, nouvel essai…")
            self._demarrer_phase_retour()

    # --------------------------------------------------------------- issues
    def _reussir(self) -> None:
        # Le mot exact du tableau de la brique (« Serveur déverrouillé et
        # reconnecté ») suppose qu'un déverrouillage a eu lieu : sur un profil
        # non chiffré, rien n'a été déverrouillé, donc un libellé qui ne le
        # prétend pas (déviation mineure, assumée et documentée). Et sur une
        # reprise (`reprendre_attente`), aucun reboot n'est parti : ne pas
        # écrire « redémarré » dans l'historique.
        if self._reprise:
            libelle = "Retour du serveur constaté"
        elif self._tenter_deverrouillage:
            libelle = "Serveur déverrouillé et reconnecté"
        else:
            libelle = "Serveur redémarré et reconnecté"
        self._emettre(
            "reussite",
            "Serveur reconnecté. Allez vérifier vous-même que vos services répondent normalement.",
        )
        self._evenement(DESTINATION_REDEMARRAGE, libelle, "reussite")
        self._terminer()

    def _echouer(self, titre_evenement: str, message: str) -> None:
        self._emettre("probleme", message)
        self._evenement(DESTINATION_REDEMARRAGE, titre_evenement, "probleme")
        self._terminer()

    def _terminer(self) -> None:
        self._en_cours = False
        self._phase = ""
        self._reprise = False
        self._cibles_sequence = None
        self._hote_dropbear_vu = ""
        self._echecs_reconnexion = 0
        self.termine.emit()

    def abandonner(self) -> None:
        """Arrête la surveillance en cours sans rien envoyer (changement de
        serveur). Avant le 24/12/2026, la séquence continuait de sonder les
        adresses de l'ANCIEN serveur tout en reconnectant le nouveau."""
        if not self._en_cours:
            return
        if self._reconnexion_en_attente:
            try:
                self._ssh.state_changed.disconnect(self._on_etat_reconnexion)
            except (RuntimeError, TypeError):
                pass
        self._reconnexion_en_attente = False
        self._passphrase_attente = None
        self._deverrouillage_en_cours = False
        self._emettre("info", "Surveillance du retour arrêtée (changement de serveur).")
        self._terminer()

    def _emettre(self, niveau: str, texte: str) -> None:
        journal.info(f"↳ redémarrage : {texte}")
        self.progression.emit(niveau, texte)
