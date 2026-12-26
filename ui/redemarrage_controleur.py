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
    REFUS_CLE_HOTE,
    REFUS_CLE_LOCALE,
    REFUS_CLE_PC,
    REFUS_RESEAU,
    cible_depuis_config,
    deverrouillage_configure,
    make_deverrouillage,
)
from core.cles_ssh import cle_privee_chiffree
from core.journal import journal
from core.redemarrage import DESTINATION_REDEMARRAGE
from core.ssh import SONDE_DROPBEAR, SONDE_SSH, raison_silence, sonde_ssh

# Cadence de la sonde de port (secondes) : assez rapprochée pour une carte
# réactive, assez espacée pour ne pas matraquer le réseau ni le journal.
_INTERVALLE_SONDE = 2.0
# Une adresse publique lointaine (4G, Wi-Fi d'un tiers) peut perdre le premier
# paquet : le PC ne le renvoie qu'après 1 puis 3 secondes.
_TIMEOUT_SONDE = 4.0
# Sans réponse au bout de ce temps, le Journal dit ce que donne chaque adresse.
_DELAI_BILAN = 20.0
# Dropbear répond encore un moment après l'ouverture du disque : l'initramfs ne
# l'arrête qu'en passant la main au vrai système. Pendant ce délai, sa présence
# ne veut PAS dire qu'une passphrase est attendue (constaté le 26/12/2026 :
# l'appli la redemandait 2 s après un déverrouillage réussi). Passé ce délai,
# elle est redemandée : un second disque chiffré peut attendre la sienne.
_DELAI_APRES_DEVERROUILLAGE = 60.0

# Port posé par le parcours « Base saine » (`parcours.base_saine.PORT_DROPBEAR`),
# essayé quand le profil de CE PC n'a pas encore appris celui du serveur.
_PORT_DROPBEAR_DEFAUT = 2222

# Que faire quand dropbear répond mais que la connexion ne peut pas servir.
_CONSEILS_REFUS = {
    REFUS_CLE_PC: (
        " Dropbear garde les clés présentes lors de la dernière reconstruction de "
        "l'initramfs : celle de ce PC n'y est pas, ou a changé depuis. Déverrouillez "
        "depuis un PC dont la clé est autorisée, ou sur place. Une fois le serveur "
        "démarré : « Gérer les clés du déverrouillage… » (Tableau de bord → "
        "Supervision) pour y ajouter la clé de ce PC."
    ),
    REFUS_CLE_LOCALE: " La passphrase du disque n'a pas été demandée.",
    REFUS_CLE_HOTE: "",
}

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


def _sonder_ensemble(cibles: list[tuple[str, int]]) -> dict[tuple[str, int], str]:
    """Bannière de chaque (hôte, port), sondés EN MÊME TEMPS : une adresse
    muette (réseau local absent) ne retarde pas la détection des autres."""
    vues: dict[tuple[str, int], str] = {}

    def une(cible):
        vues[cible] = sonde_ssh(*cible, timeout=_TIMEOUT_SONDE)

    fils = [threading.Thread(target=une, args=(c,), daemon=True) for c in cibles]
    for fil in fils:
        fil.start()
    for fil in fils:
        fil.join(3 * _TIMEOUT_SONDE)
    return vues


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
    _acces_verifie = Signal(bool, str, str)  # (ok, message, REFUS_*)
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

        # Numéro de la séquence : ce qui revient d'une séquence finie est ignoré.
        self._generation = 0
        # Adresses où répond une AUTRE machine que ce serveur (clé différente).
        self._adresses_etrangeres: set[tuple[str, int]] = set()
        self._bilan_donne = False
        # Heure (monotonic) du dernier déverrouillage réussi, None sinon.
        self._deverrouille_a: float | None = None
        self._refus_deverrouillage = ""     # REFUS_* du dernier envoi raté

        self._acces_verifie.connect(self._on_acces_verifie)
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
        if not self._tenter_deverrouillage and self._cle_dropbear():
            # Ce PC n'a jamais appris le réglage du déverrouillage (2e PC d'un
            # même serveur) : impossible à relire maintenant, le serveur étant
            # arrêté. On essaie le port habituel avec la clé SSH du profil.
            host, port, drop, port_drop = self._cibles_sequence
            self._cibles_sequence = (host, port, drop, port_drop or _PORT_DROPBEAR_DEFAUT)
            self._tenter_deverrouillage = True
        cibles = "SSH et Dropbear" if self._tenter_deverrouillage else "SSH"
        self._emettre(
            "info",
            f"Nouvelle surveillance du retour ({cibles}) — aucun redémarrage "
            "n'est envoyé…",
        )
        self._journaliser_adresses()
        self._planifier_sonde(0)
        return True

    def _cle_dropbear(self) -> str:
        """Clé privée présentée à dropbear : celle réglée, sinon celle du SSH."""
        return str(self._config.get("dropbear_key_path")
                   or self._config.get("key_path") or "").strip()

    def _journaliser_adresses(self) -> None:
        """Dit au Journal OÙ l'appli cherche : une adresse manquante se voit."""
        lieux = [f"SSH {h}:{p}" for h, p in self._adresses_ssh()]
        lieux += [f"Dropbear {h}:{self._cibles()[3]}" for h in self._adresses_dropbear()]
        journal.info(f"↳ redémarrage : adresses surveillées : {', '.join(lieux)}")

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
        generation = self._generation
        # Une minuterie d'une séquence terminée ne doit pas en doubler une autre.
        QTimer.singleShot(
            delai_ms, lambda: self._lancer_sonde() if generation == self._generation else None)

    def _adresses_ssh(self) -> list[tuple[str, int]]:
        """Où chercher le SSH normal : la cible de la séquence, l'hôte du profil
        et son repli (`alt_host`). `connect_to` essaie les deux dernières : les
        sondes regardent donc aux mêmes endroits."""
        host_ssh, port_ssh, _drop, _port = self._cibles()
        port = self._entier("port")
        candidates = [(host_ssh, port_ssh), (self._config.get("host"), port),
                      (self._config.get("alt_host"), self._entier("alt_port") or port)]
        propres = [(str(h or "").strip(), int(p or 0)) for h, p in candidates]
        return list(dict.fromkeys((h, p) for h, p in propres if h and p > 0))

    def _adresses_dropbear(self) -> list[str]:
        """Où chercher dropbear : l'adresse réglée pour lui, PUIS celles du
        serveur. Une adresse locale réglée pour dropbear ne sert à rien hors de
        chez soi ; seule l'adresse publique répond alors (25/12/2026)."""
        if not self._tenter_deverrouillage or self._cibles()[3] <= 0:
            return []
        hotes = [self._cibles()[2]] + [h for h, _p in self._adresses_ssh()]
        return list(dict.fromkeys(h.strip() for h in hotes if h and h.strip()))

    def _entier(self, cle: str) -> int:
        try:
            return int(self._config.get(cle) or 0)
        except (TypeError, ValueError):
            return 0

    def _lancer_sonde(self) -> None:
        if not self._en_cours or self._deverrouillage_en_cours:
            return
        phase = self._phase
        generation = self._generation
        port_drop = self._cibles()[3]
        ssh = self._adresses_ssh()
        if phase == "chute":
            ssh = [self._cibles()[:2]]     # seule la session quittée importe
        drop = [] if phase == "chute" else self._adresses_dropbear()
        etrangeres = self._adresses_etrangeres
        attendue = getattr(self._ssh, "machine_attendue", None)
        bilan = (phase == "retour" and not self._bilan_donne
                 and time.monotonic() - self._debut_phase >= _DELAI_BILAN)
        if bilan:
            self._bilan_donne = True

        def probe():
            hote_drop, ssh_ok = "", False
            try:
                # La BANNIÈRE SSH est lue, pas seulement le port TCP (24/12/2026) :
                # un port « ouvert » peut n'être qu'un pare-feu qui accepte tout.
                cibles = list(dict.fromkeys([*ssh, *((h, port_drop) for h in drop)]))
                vues = _sonder_ensemble(cibles)
                # Dropbear d'abord : il ne tourne que tant que le disque est
                # verrouillé, alors qu'un SSH normal peut être celui d'une AUTRE
                # machine à la même adresse locale (réseau tiers, 24/12/2026).
                # Sa bannière est exigée : le même port sert aussi au SFTP du
                # catalogue une fois le système démarré.
                hote_drop = next((h for h in drop
                                  if vues.get((h, port_drop)) == SONDE_DROPBEAR), "")
                for cible in ([] if hote_drop else ssh):
                    if vues.get(cible) != SONDE_SSH or cible in etrangeres:
                        continue
                    if phase == "retour" and callable(attendue) \
                            and attendue(*cible, ssh) is False:
                        etrangeres.add(cible)
                        journal.info(
                            f"↳ redémarrage : {cible[0]}:{cible[1]} répond en SSH avec une "
                            "autre clé que celle de ce serveur : c'est sans doute une autre "
                            "machine, ignorée. (Serveur réinstallé ? Utilisez « Se connecter ».)")
                        continue
                    ssh_ok = True
                    break
                if bilan and not ssh_ok and not hote_drop:
                    for hote, port in cibles:
                        journal.info(f"↳ redémarrage : {hote}:{port} : {raison_silence(hote, port)}")
            except Exception as exc:  # noqa: BLE001
                # Sans ceci, une seule sonde ratée arrêtait la surveillance en
                # silence : plus aucun signal, donc plus aucune sonde ensuite.
                journal.err(f"↳ redémarrage : sonde impossible ({type(exc).__name__})")
            if generation == self._generation:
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
        if dropbear_ok and not self._vient_d_etre_deverrouille():
            self._verifier_acces()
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

    def _vient_d_etre_deverrouille(self) -> bool:
        """Dropbear est-il seulement en train de s'arrêter ?"""
        return (self._deverrouille_a is not None
                and time.monotonic() - self._deverrouille_a < _DELAI_APRES_DEVERROUILLAGE)

    def _demarrer_phase_retour(self) -> None:
        self._phase = "retour"
        self._debut_phase = time.monotonic()
        self._bilan_donne = False
        self._emettre("info", "En attente du retour du serveur…")
        self._journaliser_adresses()
        self._planifier_sonde(int(_INTERVALLE_SONDE * 1000))

    # ------------------------------------------------------- déverrouillage
    def _verifier_acces(self, cle_approuvee: tuple[str, str] | None = None) -> None:
        """Dropbear répond : ce PC peut-il s'y connecter ? Vérifié AVANT de
        demander la passphrase, pour dire tout de suite qu'une clé est refusée."""
        self._deverrouillage_en_cours = True
        service = self._service_deverrouillage(cle_approuvee)
        if service is None:
            return
        if cle_approuvee is None:
            self._emettre("info", "Dropbear répond : vérification de la clé de ce PC…")
        generation = self._generation

        def travail():
            ok, message = service.verifier_acces()
            if generation != self._generation:
                return
            inconnue = service.cle_inconnue
            if inconnue is not None:
                self._cle_inconnue_vue.emit(inconnue.empreinte, inconnue.type_cle,
                                            inconnue.blob, bool(inconnue.perdu))
                return
            self._acces_verifie.emit(ok, message, service.refus)

        threading.Thread(target=travail, daemon=True).start()

    def _on_acces_verifie(self, ok: bool, message: str, refus: str) -> None:
        if not self._en_cours:
            return
        if ok:
            self._demander_passphrase()
            return
        self._deverrouillage_en_cours = False
        if refus == REFUS_RESEAU and time.monotonic() - self._debut_phase <= _MAX_ATTENTE_RETOUR:
            # Coupure passagère : la surveillance continue, dans son budget.
            self._emettre("info", message + " Nouvel essai…")
            self._planifier_sonde(int(_INTERVALLE_SONDE * 1000))
            return
        self._echouer("Échec du déverrouillage à distance",
                      message + _CONSEILS_REFUS.get(refus, ""))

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

    def _service_deverrouillage(self, cle_approuvee: tuple[str, str] | None = None):
        """Service prêt à joindre dropbear, ou None si la phrase de passe de la
        clé SSH manque (la séquence est alors déjà terminée, avec la raison)."""
        cible = cible_depuis_config(self._config, host_normal=self._cibles()[0])
        cible = replace(cible, port=self._cibles()[3], key_path=self._cle_dropbear())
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
                return None
            phrase_cle = phrase
        return make_deverrouillage(self._fake, cible, phrase_cle=phrase_cle,
                                   cle_approuvee=cle_approuvee)

    def _lancer_deverrouillage(self, passphrase: str,
                               cle_approuvee: tuple[str, str] | None = None) -> None:
        service = self._service_deverrouillage(cle_approuvee)
        if service is None:
            return
        self._emettre("info", "Déverrouillage en cours…")
        generation = self._generation

        def travail():
            ok, message, connexion_etablie = service.deverrouiller(passphrase)
            if generation != self._generation:
                return
            inconnue = getattr(service, "cle_inconnue", None)
            if inconnue is not None:
                # Rien n'est parti : on garde la passphrase le temps de la question.
                self._passphrase_attente = passphrase
                self._cle_inconnue_vue.emit(inconnue.empreinte, inconnue.type_cle,
                                            inconnue.blob, bool(inconnue.perdu))
                return
            self._refus_deverrouillage = service.refus
            self._unlock_faite.emit(ok, message, connexion_etablie)

        threading.Thread(target=travail, daemon=True).start()

    def _on_cle_inconnue(self, empreinte: str, type_cle: str, blob: str, perdu: bool) -> None:
        """Le dropbear présente une clé jamais vue ni épinglée sur ce PC :
        l'empreinte est montrée et la passphrase ne part qu'après un « oui »
        (contre-relecture sécurité du 21/12/2026). « Annuler » par défaut."""
        passphrase, self._passphrase_attente = self._passphrase_attente, None
        if not self._en_cours:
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
            "Faire confiance à ce serveur ?"
        )
        oui = boite.addButton("Faire confiance et continuer", QMessageBox.YesRole)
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
        if passphrase:
            self._lancer_deverrouillage(passphrase, (type_cle, blob))
        else:       # question posée dès la vérification : rien n'est encore saisi
            self._verifier_acces((type_cle, blob))

    def _on_unlock_faite(self, ok: bool, message: str, connexion_etablie: bool) -> None:
        self._deverrouillage_en_cours = False
        if not self._en_cours:
            return
        if ok:
            self._deverrouille_a = time.monotonic()
            self._emettre("reussite", message)
            self._demarrer_phase_retour()
            return
        if not connexion_etablie and self._refus_deverrouillage == REFUS_RESEAU:
            # Dropbear a disparu pendant la saisie : rien n'est parti, et le
            # serveur a pu démarrer autrement (autre PC, clavier). On continue
            # de surveiller, dans le budget habituel, au lieu d'abandonner.
            self._emettre("info", message + " La passphrase n'a pas été envoyée.")
            self._demarrer_phase_retour()
            return
        if not connexion_etablie:
            # Échec AVANT même d'avoir pu parler à cryptroot-unlock (clé
            # refusée par dropbear, port fermé entre-temps...) : la passphrase
            # n'y est pour rien, la reproposer bouclerait indéfiniment sur un
            # échec qu'aucune saisie ne peut résoudre (constaté 19/08/2026).
            self._echouer(
                "Échec du déverrouillage à distance",
                message + _CONSEILS_REFUS.get(self._refus_deverrouillage, ""),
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
        self._generation += 1
        self._adresses_etrangeres = set()
        self._bilan_donne = False
        self._phase = ""
        self._reprise = False
        self._cibles_sequence = None
        self._hote_dropbear_vu = ""
        self._deverrouille_a = None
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
