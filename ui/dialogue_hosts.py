"""ui/dialogue_hosts.py — dialogue « Accès local par le domaine » (fichier hosts).

Ouvre depuis le Tableau de bord (bouton à côté d'« Ouvrir l'interface web »). Il maintient,
dans le fichier hosts de CE PC, une correspondance « domaine → adresse locale du
serveur », pour joindre les services par leur nom même quand la box ne sait pas
renvoyer la requête vers l'intérieur du réseau (voir `core/hosts_local.py`).

Gestes :
  * « Copier le bloc » — marche toujours, à coller à la main dans hosts ouvert en
    administrateur ;
  * « Appliquer » — écrit directement si l'appli a déjà les droits, sinon demande
    une autorisation administrateur via `core.elevation` (UAC sous Windows,
    pkexec sous Linux) ; sans élévation possible, affiche la marche à suivre ;
  * « Retirer du fichier » — enlève NOS entrées (bloc géré) sans toucher au reste.
    Utile sur un PC portable : hors du réseau maison, les raccourcis pointent dans
    le vide, ce geste les désactive en un clic.

Toute la logique de texte/disque vit dans `core/hosts_local` (pure et testée) et
l'élévation dans `core/elevation` ; ce fichier n'est que l'habillage Qt.
"""
from __future__ import annotations

import os
import threading

from PySide6.QtCore import Signal

from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
)

from common_styles import COLORS, apply_button_style_to_widget, apply_title_style_to_label
from core import elevation
from core import hosts_local as hosts
from core import npm_domaines, traefik_domaines
from ui.helpers import adapter_dialogue_ecran, bouton_copier, show_error

_EXPLICATION = (
    "Depuis ce PC, votre domaine pointe vers l'adresse publique de la box. "
    "Beaucoup de box ne savent pas renvoyer cette requête vers l'intérieur du "
    "réseau : le service marche depuis l'extérieur, mais reste injoignable "
    "depuis la maison. Cet outil ajoute, dans le fichier hosts de CE poste, un "
    "raccourci direct « domaine → adresse locale du serveur ». Un nom par "
    "service (hosts ne gère pas les jokers)."
)


class DialogueHosts(QDialog):
    """Édite le bloc géré du fichier hosts local : liste de noms → une IP."""

    # Émis depuis le thread d'élévation, délivré (en file) au thread UI :
    # (résultat: str | None, entrees: list). Voir `_lancer_elevation`.
    _elevation_finie = Signal(object, object)

    def __init__(self, parent, services, conteneurs=None):
        super().__init__(parent)
        self._services = services
        self._config = getattr(services, "config", None)
        self._ssh = getattr(services, "ssh", None)
        self._conteneurs = conteneurs or []
        self._chemin = hosts.chemin_hosts()
        self._inscriptible = hosts.peut_ecrire(self._chemin)
        # Fichier protégé mais autorisation administrateur possible (UAC, pkexec).
        self._eleve = not self._inscriptible and elevation.elevation_disponible()
        self._occupe = False   # vrai pendant une écriture élevée en cours
        self._module_detection = npm_domaines   # source de la dernière détection

        self.setWindowTitle("Accès local par le domaine")
        self.setModal(True)
        adapter_dialogue_ecran(self, 560, 540, largeur_min=360, hauteur_min=320)
        self._elevation_finie.connect(self._on_elevation_finie)
        self._build()
        self._charger_existant()

    # ------------------------------------------------------------------ UI
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        titre = QLabel("Accès local par le domaine")
        apply_title_style_to_label(titre, "h2")
        layout.addWidget(titre)

        explication = QLabel(_EXPLICATION)
        explication.setWordWrap(True)
        explication.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:12px;")
        layout.addWidget(explication)

        # Adresse locale du serveur (appliquée à tous les noms).
        ligne_ip = QHBoxLayout()
        ligne_ip.addWidget(QLabel("Adresse locale du serveur :"))
        self._ip = QLineEdit()
        self._ip.setPlaceholderText("192.168.1.94")
        ligne_ip.addWidget(self._ip, 1)
        layout.addLayout(ligne_ip)

        # Détection automatique, sans identifiant : Nginx Proxy Manager (voie
        # modulaire) ou Traefik (voie Pangolin), selon le conteneur choisi.
        ligne_npm = QHBoxLayout()
        self._detect_btn = QPushButton("Détecter les domaines")
        apply_button_style_to_widget(self._detect_btn, "primary")
        self._detect_btn.clicked.connect(self._detecter)
        ligne_npm.addWidget(self._detect_btn)
        ligne_npm.addWidget(QLabel("conteneur :"))
        self._combo = QComboBox()
        for conteneur in self._conteneurs:
            self._combo.addItem(conteneur.name)
        proxy = (npm_domaines.detecter_conteneur_npm(self._conteneurs)
                 or traefik_domaines.detecter_conteneur_traefik(self._conteneurs))
        if proxy:
            index = self._combo.findText(proxy)
            if index >= 0:
                self._combo.setCurrentIndex(index)
        ligne_npm.addWidget(self._combo, 1)
        layout.addLayout(ligne_npm)
        self._maj_detect_dispo()

        # Ajout d'un nom de domaine.
        ligne_ajout = QHBoxLayout()
        self._saisie = QLineEdit()
        self._saisie.setPlaceholderText("nextcloud.mondomaine.fr")
        self._saisie.returnPressed.connect(self._ajouter)
        ligne_ajout.addWidget(self._saisie, 1)
        bouton_ajout = QPushButton("Ajouter")
        apply_button_style_to_widget(bouton_ajout, "primary")
        bouton_ajout.clicked.connect(self._ajouter)
        ligne_ajout.addWidget(bouton_ajout)
        layout.addLayout(ligne_ajout)

        self._liste = QListWidget()
        layout.addWidget(self._liste, 1)

        bouton_retirer = QPushButton("Retirer le nom sélectionné")
        apply_button_style_to_widget(bouton_retirer, "secondary")
        bouton_retirer.clicked.connect(self._retirer)
        layout.addWidget(bouton_retirer)

        # Emplacement + droits d'écriture.
        info = QLabel(self._texte_etat())
        info.setWordWrap(True)
        info.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:11px;")
        layout.addWidget(info)

        # Boutons du bas.
        bas = QHBoxLayout()
        bas.addWidget(bouton_copier(self._bloc_courant, "Copier le bloc"))
        bas.addStretch(1)

        self._retirer_btn = QPushButton("Retirer du fichier")
        apply_button_style_to_widget(self._retirer_btn, "secondary")
        self._retirer_btn.setToolTip(
            "Enlève nos entrées du fichier hosts (à faire en quittant le réseau maison).")
        self._retirer_btn.clicked.connect(self._retirer_du_fichier)
        bas.addWidget(self._retirer_btn)

        self._appliquer_btn = QPushButton("Appliquer")
        apply_button_style_to_widget(self._appliquer_btn, "success")
        self._appliquer_btn.clicked.connect(self._appliquer)
        if self._eleve:
            self._appliquer_btn.setToolTip(
                "Une autorisation administrateur sera demandée.")
        elif not self._inscriptible:
            self._appliquer_btn.setToolTip(self._aide_droits())
        bas.addWidget(self._appliquer_btn)

        fermer = QPushButton("Fermer")
        apply_button_style_to_widget(fermer, "secondary")
        fermer.clicked.connect(self.reject)
        bas.addWidget(fermer)
        layout.addLayout(bas)

    def _texte_etat(self) -> str:
        if self._inscriptible:
            etat = "modifiable"
        elif self._eleve and os.name == "nt":
            etat = "protégé (une autorisation Windows sera demandée à l'écriture)"
        elif self._eleve:
            etat = "protégé (votre mot de passe sera demandé à l'écriture)"
        else:
            etat = "lecture seule (droits root requis)"
        return f"Fichier : {self._chemin}  —  {etat}."

    def _aide_droits(self) -> str:
        if os.name == "nt":
            return ("Écriture refusée : relancez l'application en administrateur, ou "
                    "utilisez « Copier le bloc » puis collez-le dans le fichier hosts "
                    "ouvert avec un Bloc-notes lancé en administrateur.")
        return ("Écriture refusée : relancez l'application avec les droits root, ou "
                "utilisez « Copier le bloc » puis collez-le dans /etc/hosts "
                "(par exemple avec « sudoedit /etc/hosts »).")

    # -------------------------------------------------------------- données
    def _defaut_ip(self) -> str:
        """IP proposée : l'hôte SSH s'il ressemble à une adresse LAN, sinon rien."""
        if self._config is None:
            return ""
        try:
            hote = str(self._config.get("host"))
        except Exception:  # noqa: BLE001 — config minimale ou clé absente
            return ""
        return hote if hosts.ip_privee(hote) else ""

    def _charger_existant(self):
        """Pré-remplit depuis le bloc déjà présent, sinon depuis l'hôte SSH."""
        entrees = hosts.extraire_entrees(hosts.lire(self._chemin))
        if entrees:
            self._ip.setText(entrees[0][0])
            for _ip, nom in entrees:
                self._liste.addItem(nom)
        else:
            self._ip.setText(self._defaut_ip())

    def _noms(self) -> list[str]:
        return [self._liste.item(i).text() for i in range(self._liste.count())]

    def _entrees(self) -> list[tuple[str, str]]:
        return hosts.entrees_pour(self._ip.text().strip(), self._noms())

    def _bloc_courant(self) -> str:
        return hosts.rendre_bloc(self._entrees())

    # ----------------------------------------------------------- détection
    def _maj_detect_dispo(self):
        """Active « Détecter » seulement si le serveur est joignable et listé."""
        connecte = bool(self._ssh) and self._ssh.is_connected()
        self._detect_btn.setEnabled(connecte and self._combo.count() > 0)
        if not connecte:
            self._detect_btn.setToolTip("Connexion au serveur requise.")
        elif self._combo.count() == 0:
            self._detect_btn.setToolTip(
                "Aucun conteneur listé — rafraîchissez le tableau de bord.")
        else:
            self._detect_btn.setToolTip(
                "Lit les domaines déclarés dans Nginx Proxy Manager, ou publiés "
                "par Traefik en voie Pangolin (sans identifiant).")

    def _detecter(self):
        conteneur = self._combo.currentText().strip()
        if not conteneur or self._ssh is None:
            return
        self._detect_btn.setEnabled(False)
        self._detect_btn.setText("Détection…")
        # Le conteneur choisi décide de la source ; tout ce qui n'est pas
        # Traefik est lu comme NPM (comportement historique du bouton).
        if traefik_domaines.est_conteneur_traefik(self._conteneurs, conteneur):
            self._module_detection = traefik_domaines
            cmd = traefik_domaines.commande_routeurs(conteneur)
        else:
            self._module_detection = npm_domaines
            cmd = npm_domaines.commande_server_names(conteneur)
        self._ssh.run_async(cmd, self._on_domaines)

    def _on_domaines(self, result):
        """Callback (thread UI) : ajoute à la liste les domaines trouvés."""
        self._detect_btn.setText("Détecter les domaines")
        self._maj_detect_dispo()
        if result.exit_code != 0:
            show_error(self, "Détection impossible",
                       result.stderr.strip() or f"Code de retour {result.exit_code}.")
            return
        domaines = self._module_detection.extraire_domaines(result.stdout)
        existants = set(self._noms())
        ajoutes = 0
        for nom in domaines:
            if nom not in existants:
                self._liste.addItem(nom)
                existants.add(nom)
                ajoutes += 1
        self._info_detection(len(domaines), ajoutes)

    def _info_detection(self, trouves: int, ajoutes: int):
        if trouves == 0:
            texte = ("Aucun domaine trouvé. Est-ce bien le conteneur Nginx Proxy "
                     "Manager (ou Traefik, en voie Pangolin), et des hôtes ou "
                     "ressources y sont-ils déclarés ?")
        elif ajoutes == 0:
            texte = f"{trouves} domaine(s) trouvé(s), déjà tous dans la liste."
        else:
            texte = f"{ajoutes} domaine(s) ajouté(s) sur {trouves} trouvé(s)."
        box = QMessageBox(self)
        box.setWindowTitle("Détection des domaines")
        box.setIcon(QMessageBox.Information)
        box.setText(texte)
        ferme = box.addButton("Fermer", QMessageBox.AcceptRole)
        apply_button_style_to_widget(ferme, "secondary")
        box.exec()

    # -------------------------------------------------------------- gestes
    def _ajouter(self):
        nom = self._saisie.text().strip().rstrip(".")
        if not nom:
            return
        if not hosts.valider_nom_hote(nom):
            show_error(self, "Nom invalide",
                       f"« {nom} » n'est pas un nom de domaine valide.")
            return
        if nom in self._noms():
            self._saisie.clear()
            return
        self._liste.addItem(nom)
        self._saisie.clear()

    def _retirer(self):
        for item in self._liste.selectedItems():
            self._liste.takeItem(self._liste.row(item))

    def _appliquer(self):
        noms = self._noms()
        ip = self._ip.text().strip()
        if not noms:
            show_error(self, "Aucun domaine",
                       "Ajoutez au moins un domaine, ou utilisez « Retirer du fichier ».")
            return
        if not hosts.valider_ip(ip):
            show_error(self, "Adresse invalide",
                       f"« {ip} » n'est pas une adresse IP valide.")
            return
        entrees = self._entrees()
        if self._confirmer(entrees):
            self._ecrire(entrees)

    def _retirer_du_fichier(self):
        """Retire NOTRE bloc (entrées vides) — le « désactiver » du PC portable."""
        if not hosts.extraire_entrees(hosts.lire(self._chemin)):
            show_error(self, "Rien à retirer",
                       "Le fichier hosts ne contient aucune entrée gérée par l'appli.")
            return
        if self._confirmer([]):
            self._ecrire([])

    # ------------------------------------------------------------- écriture
    def _ecrire(self, entrees):
        """Écrit `entrees` (liste vide = retrait) : direct, ou élevé (UAC, pkexec)."""
        texte_final = hosts.fusionner(hosts.lire(self._chemin), entrees)

        if self._inscriptible:
            try:
                hosts.ecrire(self._chemin, texte_final)
            except OSError:
                show_error(self, "Écriture impossible", self._aide_droits())
                return
            self._apres_ecriture(entrees)
            return

        if not self._eleve:
            show_error(self, "Écriture impossible", self._aide_droits())
            return

        self._lancer_elevation(texte_final, entrees)

    def _lancer_elevation(self, texte_final: str, entrees):
        """Élévation hors du thread UI (UAC comme pkexec bloquent pendant l'invite).

        Un simple thread Python qui se termine seul, puis rend la main au thread UI
        par un signal Qt (file d'attente) — pas de QThread, donc pas du piège de
        jointure connu du projet. Le dialogue est désactivé le temps de l'opération.
        """
        self._verrouiller(True)

        def travail():
            from core import elevation
            resultat = elevation.ecrire_avec_elevation(self._chemin, texte_final)
            self._elevation_finie.emit(resultat, entrees)

        threading.Thread(target=travail, daemon=True).start()

    def _on_elevation_finie(self, resultat, entrees):
        """Slot (thread UI) : suite de l'élévation."""
        from core import elevation

        self._verrouiller(False)
        if resultat is None:
            self._apres_ecriture(entrees)
        elif resultat == elevation.ERREUR_ANNULE:
            show_error(self, "Autorisation refusée",
                       "L'autorisation administrateur a été refusée : rien n'a été "
                       "modifié. Vous pouvez aussi utiliser « Copier le bloc ».")
        else:
            show_error(self, "Écriture impossible",
                       "La modification du fichier hosts a échoué. Utilisez « Copier "
                       "le bloc » puis collez-le à la main dans le fichier.")

    def _verrouiller(self, occupe: bool):
        """Désactive le dialogue pendant l'écriture élevée, sans le fermer."""
        self._occupe = occupe
        self.setEnabled(not occupe)
        self._appliquer_btn.setText("Autorisation…" if occupe else "Appliquer")

    def reject(self):
        # Ne pas fermer tant qu'un thread d'élévation peut encore émettre vers
        # ce dialogue (sinon signal vers un objet détruit → plantage).
        if self._occupe:
            return
        super().reject()

    def closeEvent(self, event):
        if self._occupe:
            event.ignore()
            return
        super().closeEvent(event)

    def _apres_ecriture(self, entrees):
        self._tracer_evenement(len(entrees), self._ip.text().strip())
        self._message_succes(len(entrees))

    def _confirmer(self, entrees) -> bool:
        nombre = len(entrees)
        box = QMessageBox(self)
        box.setWindowTitle("Modifier le fichier hosts")
        box.setIcon(QMessageBox.Question)
        if nombre:
            box.setText(f"Écrire {nombre} correspondance(s) dans le fichier hosts "
                        "de ce PC ?")
        else:
            box.setText("Retirer la section gérée du fichier hosts de ce PC ?")
        box.setInformativeText(self._texte_confirmation(nombre))
        box.setDetailedText(hosts.rendre_bloc(entrees) or "(section gérée retirée)")
        ecrire = box.addButton("Continuer", QMessageBox.AcceptRole)
        annuler = box.addButton("Annuler", QMessageBox.RejectRole)
        apply_button_style_to_widget(ecrire, "primary")
        apply_button_style_to_widget(annuler, "secondary")
        box.exec()
        return box.clickedButton() is ecrire

    def _texte_confirmation(self, nombre: int) -> str:
        """Message de la confirmation : chemin, sauvegarde, UAC et rappel portable."""
        lignes = [self._chemin,
                  "Une copie de sûreté (hosts.bak) est créée avant modification."]
        if self._eleve and os.name == "nt":
            lignes.append(
                "\nLe fichier hosts est protégé par Windows : une demande "
                "d'autorisation administrateur (fenêtre Windows) va s'afficher. "
                "Elle autorise seulement la copie du fichier, rien d'autre.")
        elif self._eleve:
            lignes.append(
                "\nLe fichier hosts est protégé : une fenêtre du système va vous "
                "demander votre mot de passe. Elle autorise seulement la copie du "
                "fichier, rien d'autre.")
        if nombre:
            lignes.append(
                "\nRappel : ces raccourcis pointent vers l'adresse LOCALE de votre "
                "serveur. Sur un PC portable, ils ne fonctionneront plus hors de "
                "chez vous (les services paraîtront injoignables) — le bouton "
                "« Retirer du fichier » les enlève en un clic quand vous quittez le "
                "réseau.")
        return "\n".join(lignes)

    def _tracer_evenement(self, nombre: int, ip: str):
        evenement = getattr(self._services, "evenement", None)
        if not callable(evenement):
            return
        if nombre:
            detail = f"{nombre} domaine(s) → {ip}"
        else:
            detail = "section gérée retirée"
        evenement("Accès local", "Fichier hosts mis à jour", "reussite", detail)

    def _message_succes(self, nombre: int):
        rappel = ("Si un domaine reste injoignable, videz le cache DNS "
                  + ("(sous Windows : « ipconfig /flushdns »)." if os.name == "nt"
                     else "(sous Linux : « resolvectl flush-caches »)."))
        corps = (f"{nombre} correspondance(s) écrite(s). " if nombre
                 else "Section gérée retirée. ")
        box = QMessageBox(self)
        box.setWindowTitle("Fichier hosts mis à jour")
        box.setIcon(QMessageBox.Information)
        box.setText(corps + "Une copie de sûreté (hosts.bak) a été créée.")
        box.setInformativeText(rappel)
        ferme = box.addButton("Fermer", QMessageBox.AcceptRole)
        apply_button_style_to_widget(ferme, "secondary")
        box.exec()
