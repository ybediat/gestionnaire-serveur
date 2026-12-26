"""modules/audit.py — page « Audit & bonnes pratiques » (brique 32, lot J).

Voisine du Dépannage (31), mais elle ne pose pas la même question. Le Dépannage
traite un serveur **en panne** : symptôme → pistes. L'Audit examine un serveur
**qui marche** et cherche ce qui le fera tomber plus tard — la politique de
redémarrage absente qu'on découvrira lors d'une coupure de courant, le
`-json.log` qui grossit depuis huit mois, le certificat que NPM a cessé de
renouveler sans le dire.

Le contenu est dans `regles_audit.py`, le jugement dans `core/diagnostic.py`,
les données locales du profil dans `core/audit_local.py`. Cette page ne contient
que de l'interface.

Trois règles tenues ici, les mêmes que la 31 :

* **Rien ne bloque l'interface** : les règles s'enchaînent en `run_async`, une
  commande après l'autre, relancées par le retour de la précédente.
* **Aucune règle ne modifie le serveur** (garanti par `tests/test_audit.py`) :
  un audit complet se lance sans réfléchir, y compris en production.
* **Les corrections passent toutes par `confirm_action`**, et deux d'entre
  elles n'existent pas du tout — on n'écrit ni dans `sshd_config` ni dans un
  `compose.yaml`, on affiche la ligne à ajouter.

**Pas de note sur 100** : on compte les règles, on ne les pondère pas.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import regles_audit as ra
from common_styles import COLORS, apply_button_style_to_widget, apply_title_style_to_label
from core import audit_local, diagnostic, evenements
from core.backup_sources import backup_sources_json_path
from core.backup_sources import charger as charger_sources
from core.cles_ssh import empreintes_locales
from core.docker_api import parse_docker_ps
from core.profils import CHAMPS_CHEMIN_CLE
from core.parcours import substituer_jetons
from core.updates import (
    build_buildx_version_cmd,
    build_find_stacks_cmd,
    build_index_digest_cmd,
    build_inspect_digests_cmd,
    compare_digests,
    merge_stacks,
    parse_index_digest,
    parse_local_image_state,
    unique_images,
)
from ui.helpers import (
    BandeauVerdict,
    CarteRepliable,
    FlowLayout,
    ColonnesAdaptatives,
    ZoneDefilante,
    bouton_copier,
    carte,
    confirm_action,
    amorcer_sudo,
    preparer_sudo,
    sans_sudo,
    show_error,
    texte_carte,
)

_CMD_PS = "docker ps -a --no-trunc --format '{{json .}}'"

# Un seuil se saisit en Go et se stocke en octets (brique 71) : la conversion
# vit ici, en un seul endroit, plutôt qu'en 1024**3 disséminés.
_GIGA = 1024 ** 3

# Valeur rendue par `core.updates.compare_digests` quand une image est en
# retard. Nommée ici plutôt que recopiée en clair : voir `_maj_on_manifest`.
STATUT_MAJ_DISPONIBLE = "maj_dispo"

_AVERTISSEMENT_RAPPORT = (
    "Le rapport contient les règles, leurs constats et leurs détails. Il peut "
    "donc porter des noms de domaine, de conteneurs et des chemins de votre "
    "serveur : relisez-le avant de le publier quelque part."
)


@dataclass
class _Etat:
    """Ce qu'on sait d'une règle à un instant donné."""

    regle: object
    resultat: object | None = None
    sorties: list = field(default_factory=list)


class AuditPage(QWidget):
    """Page d'audit des réglages."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        self._etats: dict[str, _Etat] = {}
        self._file: list[object] = []
        self._en_cours = False
        self._sudo_ok = True
        self._contexte: dict = {}
        self._titre_courant = "Audit complet"
        self._volets: dict[str, CarteRepliable] = {}
        self._local = audit_local.EtatAudit()
        self._maj_disponibles: int | None = None
        self._charger_local()
        self._build()

    # ==================================================================
    #                         DONNÉES LOCALES
    # ==================================================================
    def _chemin_local(self) -> str:
        return audit_local.audit_json_path(self._config)

    def _charger_local(self):
        try:
            self._local = audit_local.charger(self._chemin_local())
        except Exception:  # noqa: BLE001 — jamais bloquant au démarrage
            self._local = audit_local.EtatAudit()

    def recharger_donnees_locales(self):
        """Relit les données du profil gardées en mémoire (état du serveur
        relu à la connexion, 14/12/2026) : sinon le prochain enregistrement
        de cette page réécrirait l'ancienne version. Aucune lecture réseau."""
        self._charger_local()
        self._rafraichir_tailles()
        self._rafraichir_domaines()

    def _enregistrer_local(self):
        try:
            audit_local.enregistrer(self._chemin_local(), self._local)
        except Exception:  # noqa: BLE001
            pass

    # ==================================================================
    #                            CONSTRUCTION
    # ==================================================================
    def _build(self):
        # La colonne de commandes est haute par nature. Une zone de défilement
        # au niveau de la page empêche cette hauteur de bloquer la fenêtre sur
        # un portable, tout en laissant les résultats disposer de leur propre
        # zone de lecture.
        exterieur = QVBoxLayout(self)
        exterieur.setContentsMargins(0, 0, 0, 0)
        self._scroll_page = ZoneDefilante()
        exterieur.addWidget(self._scroll_page)
        racine = self._scroll_page.nouveau_contenu(marges=(16, 8, 16, 16), espacement=12)

        titre = QLabel("Audit & bonnes pratiques")
        apply_title_style_to_label(titre)
        racine.addWidget(titre)

        racine.addWidget(texte_carte(
            "Ces règles n'examinent pas si le serveur va bien maintenant (c'est le "
            "Tableau de bord), mais ce qui est mal réglé et le fera tomber plus "
            "tard. "
            "Toutes les vérifications ne font que lire.",
            secondaire=True,
        ))

        # Commandes et rapport côte à côte, empilés dès que la largeur ne suffit
        # plus (calculée sur leurs largeurs minimales, pas sur un seuil en dur).
        self._colonnes = ColonnesAdaptatives(espacement=12)
        self._colonnes.ajouter(self._construire_colonne_gauche(), 1)
        self._colonnes.ajouter(self._construire_colonne_droite(), 2)
        racine.addWidget(self._colonnes)

    def _construire_colonne_gauche(self) -> QWidget:
        colonne = QWidget()
        boite = QVBoxLayout(colonne)
        boite.setContentsMargins(0, 0, 0, 0)
        boite.setSpacing(10)

        commandes = carte("Lancer l'audit")
        self._btn_audit = QPushButton("Lancer l'audit complet")
        apply_button_style_to_widget(self._btn_audit, "primary")
        self._btn_audit.clicked.connect(self._lancer_tout)
        commandes.layout().addWidget(self._btn_audit)

        commandes.layout().addWidget(texte_carte("Ou un domaine seulement :",
                                                 secondaire=True))
        self._btns_domaine = []
        for domaine in ra.domaines_presents():
            bouton = QPushButton(domaine)
            apply_button_style_to_widget(bouton, "secondary")
            bouton.clicked.connect(lambda _=False, d=domaine: self._lancer_domaine(d))
            commandes.layout().addWidget(bouton)
            self._btns_domaine.append(bouton)
        boite.addWidget(commandes)

        boite.addWidget(self._construire_carte_domaines())
        boite.addWidget(self._construire_carte_tailles())
        boite.addStretch(1)
        return colonne

    def _construire_carte_domaines(self) -> QWidget:
        """Saisie des domaines surveillés — aucune découverte automatique.

        Il n'y a pas d'API NPM dans ce projet (hors périmètre, cf. PLAN) : la
        liste est déclarée à la main, et enregistrée dans les données locales du
        profil actif.
        """
        cadre = carte("Domaines à surveiller (certificats)")
        boite = cadre.layout()
        boite.addWidget(texte_carte(
            "Ces noms restent sur ce PC, pour ce serveur uniquement. Collez une "
            "adresse complète si vous voulez, elle sera nettoyée.",
            secondaire=True,
        ))

        self._liste_domaines = QListWidget()
        self._liste_domaines.setMaximumHeight(120)
        self._liste_domaines.setStyleSheet(
            f"QListWidget {{ border:1px solid {COLORS['border']}; border-radius:6px; "
            f"background:{COLORS['bg_alt']}; }}"
        )
        # Texte à la ligne plutôt que rogné avec une barre horizontale.
        self._liste_domaines.setWordWrap(True)
        self._liste_domaines.setTextElideMode(Qt.ElideNone)
        self._liste_domaines.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        boite.addWidget(self._liste_domaines)

        self._saisie_domaine = QLineEdit()
        self._saisie_domaine.setPlaceholderText("cloud.exemple.fr")
        self._saisie_domaine.returnPressed.connect(self._ajouter_domaine)
        boite.addWidget(self._saisie_domaine)
        actions = QWidget()
        ligne = FlowLayout(actions, marge=0, espacement=8)
        ajouter = QPushButton("Ajouter")
        apply_button_style_to_widget(ajouter, "secondary")
        ajouter.clicked.connect(self._ajouter_domaine)
        ligne.addWidget(ajouter)
        retirer = QPushButton("Retirer")
        apply_button_style_to_widget(retirer, "secondary")
        retirer.clicked.connect(self._retirer_domaine)
        ligne.addWidget(retirer)
        boite.addWidget(actions)

        self._rafraichir_domaines()
        return cadre

    def _construire_carte_tailles(self) -> QWidget:
        """Taille des services et seuils déclarés (brique 71).

        La liste vient du serveur (dernière mesure mémorisée), les seuils de
        l'utilisateur : il n'y a rien à découvrir automatiquement pour eux —
        « 20 Go pour WordPress » est une intention, pas un fait du serveur.
        """
        cadre = carte("Taille des services")
        boite = cadre.layout()
        boite.addWidget(texte_carte(
            "Un seuil ne bloque rien : il fait passer la règle « Taille de chaque "
            "service » au orange quand le dossier le dépasse, pour vous prévenir "
            "avant que le disque ne soit plein.",
            secondaire=True,
        ))

        self._liste_tailles = QListWidget()
        self._liste_tailles.setMaximumHeight(140)
        self._liste_tailles.setStyleSheet(
            f"QListWidget {{ border:1px solid {COLORS['border']}; border-radius:6px; "
            f"background:{COLORS['bg_alt']}; }}"
        )
        # Texte à la ligne plutôt que rogné avec une barre horizontale.
        self._liste_tailles.setWordWrap(True)
        self._liste_tailles.setTextElideMode(Qt.ElideNone)
        self._liste_tailles.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        boite.addWidget(self._liste_tailles)

        actions = QWidget()
        ligne = FlowLayout(actions, marge=0, espacement=8)
        definir = QPushButton("Définir un seuil…")
        apply_button_style_to_widget(definir, "secondary")
        definir.clicked.connect(self._definir_seuil)
        ligne.addWidget(definir)
        retirer = QPushButton("Retirer le seuil")
        apply_button_style_to_widget(retirer, "secondary")
        retirer.clicked.connect(self._retirer_seuil)
        ligne.addWidget(retirer)
        self._btn_mesurer = QPushButton("Mesurer maintenant")
        apply_button_style_to_widget(self._btn_mesurer, "secondary")
        self._btn_mesurer.clicked.connect(self._mesurer_tailles)
        ligne.addWidget(self._btn_mesurer)
        boite.addWidget(actions)

        self._rafraichir_tailles()
        return cadre

    def _rafraichir_tailles(self):
        """Remplit la liste « service — taille — seuil » depuis l'état local."""
        self._liste_tailles.clear()
        if not self._local.tailles:
            self._liste_tailles.addItem(
                "Aucune mesure : lancez « Mesurer maintenant »."
            )
            return
        ordonne = sorted(self._local.tailles.items(), key=lambda c: c[1], reverse=True)
        for nom, octets in ordonne:
            texte = f"{nom} — {diagnostic.taille_lisible(octets)}"
            seuil = self._local.seuils.get(nom)
            if seuil:
                texte += f"  (seuil {diagnostic.taille_lisible(seuil)})"
            self._liste_tailles.addItem(texte)

    def _service_selectionne(self) -> str:
        """Nom du service sur la ligne sélectionnée, ou "" (liste vide comprise)."""
        item = self._liste_tailles.currentItem()
        if item is None or not self._local.tailles:
            return ""
        nom = item.text().split(" — ")[0].strip()
        return nom if nom in self._local.tailles else ""

    def _definir_seuil(self):
        nom = self._service_selectionne()
        if not nom:
            show_error(self, "Aucun service choisi",
                       "Sélectionnez d'abord une ligne dans la liste.")
            return
        actuel = self._local.seuils.get(nom, 0)
        # En gigaoctets : personne ne raisonne en octets pour ce réglage, et la
        # conversion vers l'unité de stockage se fait ici, une seule fois.
        valeur, ok = QInputDialog.getDouble(
            self, "Seuil de taille",
            f"Alerter quand « {nom} » dépasse (en Go) :",
            (actuel / _GIGA) if actuel else 20.0, 0.1, 100000.0, 1,
        )
        if not ok:
            return
        if not audit_local.definir_seuil(self._local, nom, int(valeur * _GIGA)):
            show_error(self, "Seuil refusé", "Un seuil doit être un nombre positif.")
            return
        self._enregistrer_local()
        self._rafraichir_tailles()

    def _retirer_seuil(self):
        nom = self._service_selectionne()
        if not nom or not audit_local.retirer_seuil(self._local, nom):
            return
        self._enregistrer_local()
        self._rafraichir_tailles()

    def _mesurer_tailles(self):
        """Lance la seule règle de taille, sans dérouler tout le domaine."""
        regles = [r for r in ra.REGLES if r.regle_id == "taille_des_services"]
        self._lancer("Taille des services", regles)

    def _construire_colonne_droite(self) -> QWidget:
        colonne = QWidget()
        boite = QVBoxLayout(colonne)
        boite.setContentsMargins(0, 0, 0, 0)
        boite.setSpacing(10)

        self._bandeau = BandeauVerdict()
        boite.addWidget(self._bandeau)

        ligne = QHBoxLayout()
        self._etat_label = texte_carte("Aucun audit lancé pour le moment.",
                                       secondaire=True)
        ligne.addWidget(self._etat_label, 1)
        self._btn_rapport = bouton_copier(self._rapport, "Copier le rapport",
                                          _AVERTISSEMENT_RAPPORT)
        self._btn_rapport.setEnabled(False)
        ligne.addWidget(self._btn_rapport)
        boite.addLayout(ligne)

        # Pas de zone défilante propre aux résultats : la page défile déjà, et
        # une seconde barre verticale dans la première piégeait la molette.
        contenu = QWidget()
        self._pile = QVBoxLayout(contenu)
        self._pile.setContentsMargins(0, 0, 0, 0)
        self._pile.setSpacing(8)
        self._construire_volets()
        self._pile.addStretch(1)
        boite.addWidget(contenu, 1)
        return colonne

    def _construire_volets(self):
        """Une carte repliable par règle, groupées par domaine, dès l'ouverture.

        Les règles sont affichées AVANT d'être évaluées, en « non évaluée » :
        la page dit ainsi ce qu'elle sait vérifier avant qu'on ait cliqué, ce
        qui est la moitié de son intérêt pédagogique.
        """
        for domaine in ra.domaines_presents():
            entete = texte_carte(domaine)
            entete.setStyleSheet(
                f"color:{COLORS['text_primary']}; font-weight:700; border:none; "
                "padding-top:6px;"
            )
            self._pile.addWidget(entete)
            for regle in ra.regles_du_domaine(domaine):
                volet = CarteRepliable(f"{regle.libelle} — non évaluée", niveau="info")
                volet.corps().addWidget(texte_carte(regle.pourquoi, secondaire=True))
                self._volets[regle.regle_id] = volet
                self._etats[regle.regle_id] = _Etat(regle=regle)
                self._pile.addWidget(volet)

    # ==================================================================
    #                             DOMAINES
    # ==================================================================
    def _rafraichir_domaines(self):
        self._liste_domaines.clear()
        for domaine in self._local.domaines:
            self._liste_domaines.addItem(domaine)

    def _ajouter_domaine(self):
        brut = self._saisie_domaine.text()
        if not audit_local.ajouter_domaine(self._local, brut):
            if brut.strip():
                show_error(self, "Domaine non ajouté",
                           "Saisissez un nom de domaine complet "
                           "(par exemple « cloud.exemple.fr »), non déjà présent.")
            return
        self._saisie_domaine.clear()
        self._enregistrer_local()
        self._rafraichir_domaines()

    def _retirer_domaine(self):
        item = self._liste_domaines.currentItem()
        if item is None:
            return
        if audit_local.retirer_domaine(self._local, item.text()):
            self._enregistrer_local()
            self._rafraichir_domaines()

    # ==================================================================
    #                            LANCEMENT
    # ==================================================================
    def _lancer_tout(self):
        self._lancer("Audit complet", list(ra.REGLES))

    def _lancer_domaine(self, domaine: str):
        self._lancer(domaine, ra.regles_du_domaine(domaine))

    def _lancer(self, titre: str, regles: list):
        if self._en_cours or not regles:
            return
        self._titre_courant = titre
        self._contexte = self._construire_contexte()
        self._file = list(regles)
        # Le mot de passe sudo est demandé UNE fois, avant que quoi que ce soit
        # ne parte : trois règles lisent des choses que root seul voit (journal
        # systemd, pare-feu, fichiers de /var/lib/docker). Un refus ne bloque
        # pas l'audit — ces règles rendront « non applicable ».
        self._sudo_ok = amorcer_sudo(self, self._commandes_prevues(regles), self._ssh)
        for regle in regles:
            self._etats[regle.regle_id] = _Etat(regle=regle)
        self._en_cours = True
        self._activer_boutons(False)
        self._bandeau.masquer()
        self._btn_rapport.setEnabled(False)
        # La détection des mises à jour (brique 05) est une pré-passe : elle
        # alimente le contexte de la règle `images_a_jour` avant que celle-ci
        # ne soit jugée. Si elle échoue, la règle rendra « non applicable ».
        if any(r.regle_id == "images_a_jour" for r in regles):
            self._demarrer_prepasse_maj()
        else:
            self._suivante()

    def _construire_contexte(self) -> dict:
        return ra.contexte(
            self._config,
            domaines=list(self._local.domaines),
            sources=self._charger_sources(),
            maintenant=datetime.now(),
            occupation_precedente=dict(self._local.occupation),
            date_occupation_lisible=audit_local.date_lisible(self._local.date_occupation),
            dernier_test_restauration=self._dernier_test_restauration(),
            maj_disponibles=self._maj_disponibles,
            empreintes_locales=self._empreintes_locales(),
            seuils=dict(self._local.seuils),
            tailles_precedentes=dict(self._local.tailles),
            date_tailles_lisible=audit_local.date_lisible(self._local.date_tailles),
        )

    def _empreintes_locales(self) -> dict:
        """Empreintes des clés privées du profil actif présentes sur ce PC (66).

        Les quatre chemins de clé de ce PC (`CHAMPS_CHEMIN_CLE`) ; la lecture des fichiers vit
        dans `core.cles_ssh`, la règle « porte de secours » ne reçoit que le
        résultat par le contexte.
        """
        chemins = [str(self._config.get(champ) or "") for champ in CHAMPS_CHEMIN_CLE]
        try:
            return empreintes_locales(chemins)
        except Exception:  # noqa: BLE001 — jamais bloquant pour l'audit
            return {}

    def _charger_sources(self) -> list:
        """Registre des sources (brique 17), lu par `core/`, jamais par la page
        Sauvegardes — coupler deux pages pour une lecture serait un mauvais
        échange."""
        try:
            return charger_sources(backup_sources_json_path(self._config))
        except Exception:  # noqa: BLE001
            return []

    def _dernier_test_restauration(self) -> datetime | None:
        """Date du dernier test de restauration, lue dans l'HISTORIQUE (24).

        C'était la seule inconnue du chantier : la brique 20 ne stocke nulle
        part la date de son dernier test. Elle écrit en revanche un événement à
        chaque test — c'est donc la source de vérité, déjà persistante et déjà
        rangée par profil.
        """
        try:
            evts = evenements.charger(evenements.evenements_json_path(self._config))
        except Exception:  # noqa: BLE001
            return None
        meilleur = None
        for evt in evts:
            if evt.source != "restauration":
                continue
            if not evt.titre.lower().startswith("test de restauration"):
                continue
            try:
                moment = datetime.fromisoformat(evt.horodatage)
            except (TypeError, ValueError):
                continue
            if meilleur is None or moment > meilleur:
                meilleur = moment
        return meilleur

    def _activer_boutons(self, actifs: bool):
        self._btn_audit.setEnabled(actifs)
        for bouton in self._btns_domaine:
            bouton.setEnabled(actifs)
        # « Mesurer maintenant » lance une règle : il suit les autres, sinon on
        # pourrait empiler deux campagnes (le garde de `_lancer` refuserait la
        # seconde en silence, ce qui se lit comme un bouton mort).
        self._btn_mesurer.setEnabled(actifs)

    # ------------------------------------------- pré-passe « mises à jour »
    def _demarrer_prepasse_maj(self):
        self._etat_label.setText("Inventaire des images…")
        self._ssh.run_async(_CMD_PS, self._maj_on_ps)

    def _maj_on_ps(self, res):
        self._maj_conteneurs = parse_docker_ps(res.stdout) if res.exit_code == 0 else []
        stacks_dir = self._contexte.get("stacks_dir") or "/opt/stacks"
        self._ssh.run_async(build_find_stacks_cmd(stacks_dir), self._maj_on_find)

    def _maj_on_find(self, res):
        stacks_dir = self._contexte.get("stacks_dir") or "/opt/stacks"
        stacks = merge_stacks(getattr(self, "_maj_conteneurs", []),
                              res.stdout if res.exit_code == 0 else "", stacks_dir)
        self._maj_images = unique_images(stacks)
        self._maj_index = 0
        self._maj_compte = 0
        self._maj_verifiees = 0
        # Sans le plugin buildx, aucune comparaison n'est possible : on rend
        # None (« on ne prétend pas savoir ») plutôt que zéro, qui se lirait
        # « tout est à jour ». L'audit ne propose PAS de l'installer : c'est une
        # campagne de lecture ; le geste vit sur la page Mises à jour.
        self._ssh.run_async(build_buildx_version_cmd(), self._maj_on_buildx)

    def _maj_on_buildx(self, res):
        if res.exit_code != 0:
            self._maj_images = []
            self._maj_disponibles = None
            self._contexte["maj_disponibles"] = None
            self._suivante()
            return
        self._maj_suivante()

    def _maj_suivante(self):
        images = getattr(self, "_maj_images", [])
        if self._maj_index >= len(images):
            # Une campagne partielle ne vaut pas « tout est à jour » : si une
            # seule image est indéterminée, le verdict global reste inconnu.
            toutes_verifiees = (
                bool(images) and self._maj_verifiees == len(images)
            )
            self._maj_disponibles = self._maj_compte if toutes_verifiees else None
            self._contexte["maj_disponibles"] = self._maj_disponibles
            self._suivante()
            return
        image = images[self._maj_index]
        self._etat_label.setText(
            f"Mises à jour : {self._maj_index + 1}/{len(images)} — {image}"
        )
        self._ssh.run_async(build_inspect_digests_cmd(image),
                            lambda r, i=image: self._maj_on_inspect(r, i))

    def _maj_on_inspect(self, res, image):
        _image_id, local = (
            parse_local_image_state(res.stdout) if res.exit_code == 0 else ("", "")
        )
        if not local:
            self._maj_index += 1
            self._maj_suivante()
            return
        self._ssh.run_async(build_index_digest_cmd(image),
                            lambda r, l=local: self._maj_on_manifest(r, l))

    def _maj_on_manifest(self, res, local):
        if res.exit_code == 0:
            distant = parse_index_digest(res.stdout) or ""
            # `compare_digests` rend « a_jour » / « maj_dispo » / « inconnu ».
            # La valeur exacte est verrouillée par un test : s'être trompé de
            # libellé ici donnait un décompte SILENCIEUSEMENT toujours nul —
            # une règle verte qui ne vérifiait rien, le pire des résultats.
            statut = compare_digests(local, distant)
            if statut in ("a_jour", STATUT_MAJ_DISPONIBLE):
                self._maj_verifiees += 1
            if statut == STATUT_MAJ_DISPONIBLE:
                self._maj_compte += 1
        self._maj_index += 1
        self._maj_suivante()

    # ------------------------------------------------ enchaînement des règles
    def _suivante(self):
        if not self._file:
            self._conclure()
            return
        regle = self._file.pop(0)
        commandes = [substituer_jetons(c, ra.jetons(self._contexte))
                     for c in regle.construire(self._contexte)]
        self._etat_label.setText(f"Règle en cours : {regle.libelle}")
        self._executer(regle, commandes, [])

    def _commandes_prevues(self, regles) -> list[str]:
        """Toutes les commandes de la campagne, pour savoir si sudo sera utile."""
        prevues: list[str] = []
        for regle in regles:
            prevues.extend(regle.construire(self._contexte))
        return prevues

    def _executer(self, regle, restantes: list[str], sorties: list):
        """Exécute les commandes d'une règle, une par une, sans bloquer."""
        if not restantes:
            self._terminer_regle(regle, sorties)
            return
        commande = restantes[0]
        suite = restantes[1:]
        if self._sudo_ok:
            a_lancer, entree = preparer_sudo(self, commande, self._ssh)
            if a_lancer is None:          # refus en cours de route
                self._sudo_ok = False
                a_lancer, entree = sans_sudo(commande), None
        else:
            a_lancer, entree = sans_sudo(commande), None

        def retour(res, cmd=commande):
            # On garde la commande LISIBLE dans le rapport (`sudo …`), pas la
            # forme d'exécution `sudo -S -p '' …`, qui n'apprend rien.
            sorties.append(ra.Sortie(commande=cmd, stdout=res.stdout or "",
                                     code=res.exit_code))
            self._executer(regle, suite, sorties)

        self._ssh.run_async(a_lancer, retour, input_data=entree)

    def _terminer_regle(self, regle, sorties):
        resultat = regle.evaluer(sorties, self._contexte)
        self._etats[regle.regle_id] = _Etat(regle=regle, resultat=resultat,
                                            sorties=sorties)
        self._remplir_volet(regle, resultat, sorties)
        if regle.regle_id == "croissance_disque":
            self._memoriser_occupation(sorties)
        if regle.regle_id == "taille_des_services":
            self._memoriser_tailles(sorties)
        self._suivante()

    def _memoriser_occupation(self, sorties):
        """La tendance du prochain audit se prépare maintenant."""
        if not sorties or sorties[0].code != 0:
            return
        lignes = diagnostic.parse_df(sorties[0].stdout)
        if not lignes:
            return
        audit_local.memoriser_occupation(self._local, lignes)
        self._enregistrer_local()

    def _memoriser_tailles(self, sorties):
        """La tendance PAR SERVICE du prochain audit se prépare maintenant (71).

        On ne teste pas le code retour, à la différence de son jumeau : `du`
        sort en erreur dès qu'un sous-dossier lui est refusé (audit sans sudo)
        tout en ayant imprimé le reste. Ce sont les LIGNES qui décident.
        """
        if not sorties:
            return
        mesures = diagnostic.parse_du_octets(
            sorties[0].stdout, self._contexte.get("stacks_dir") or ""
        )
        if not mesures:
            return
        audit_local.memoriser_tailles(self._local, mesures)
        self._enregistrer_local()
        self._rafraichir_tailles()

    # ==================================================================
    #                             AFFICHAGE
    # ==================================================================
    def _remplir_volet(self, regle, resultat, sorties):
        volet = self._volets.get(regle.regle_id)
        if volet is None:
            return
        volet.set_niveau(resultat.niveau)
        volet.set_titre(
            f"{regle.libelle} — {resultat.libelle} : {resultat.resume}"
        )
        corps = volet.corps()
        while corps.count():
            item = corps.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

        corps.addWidget(texte_carte(regle.pourquoi, secondaire=True))
        if resultat.detail:
            corps.addWidget(texte_carte(resultat.detail))
        if resultat.correction:
            # Libellé volontairement générique : deux règles s'en servent, et
            # elles ne visent pas le même fichier (le `compose.yaml` pour
            # `restart_policy`, `journald.conf` pour `journal_systemd`).
            # Le détail au-dessus a déjà nommé le fichier et la section.
            corps.addWidget(texte_carte("Ligne à ajouter vous-même dans le "
                                        "fichier indiqué ci-dessus "
                                        "(l'application ne le modifie pas) :",
                                        secondaire=True))
            corps.addWidget(self._monospace(resultat.correction))
        for sortie in sorties:
            corps.addWidget(self._monospace(f"$ {sortie.commande}"))
            corps.addWidget(self._monospace(
                self._sortie_courte(sortie.stdout) or "(aucune sortie)"))
        self._ajouter_geste(corps, regle, resultat)
        if resultat.verdict in (diagnostic.PROBLEME, diagnostic.A_AMELIORER):
            volet.set_deplie(True)

    def _ajouter_geste(self, corps, regle, resultat):
        if not regle.geste_id or not resultat.geste_autorise:
            return
        geste = ra.geste(regle.geste_id)
        if geste is None:
            return
        corps.addWidget(texte_carte(geste.explication, secondaire=True))
        bouton = QPushButton(geste.libelle)
        apply_button_style_to_widget(bouton, "danger")
        bouton.clicked.connect(
            lambda _=False, g=geste, r=regle: self._executer_geste(g, r)
        )
        corps.addWidget(bouton)

    def _monospace(self, texte: str) -> QLabel:
        label = texte_carte(texte)
        label.setStyleSheet(
            f"font-family:Consolas,monospace; color:{COLORS['text_primary']}; "
            f"background:{COLORS['bg_alt']}; border:none; padding:6px;"
        )
        return label

    @staticmethod
    def _sortie_courte(sortie: str, lignes_max: int = 15) -> str:
        lignes = (sortie or "").rstrip().splitlines()
        if len(lignes) <= lignes_max:
            return "\n".join(lignes)
        return "\n".join(lignes[:lignes_max]
                         + [f"… ({len(lignes) - lignes_max} lignes de plus)"])

    # ==================================================================
    #                            CONCLUSION
    # ==================================================================
    def _conclure(self):
        self._en_cours = False
        self._activer_boutons(True)
        self._btn_rapport.setEnabled(True)
        self._etat_label.setText("")

        verdicts = [e.resultat.verdict for e in self._etats.values()
                    if e.resultat is not None]
        resume = diagnostic.texte_synthese_audit(verdicts)
        niveau = diagnostic.niveau_synthese_audit(verdicts)
        self._bandeau.afficher(niveau, [
            f"{self._titre_courant} : {resume}.",
            "Chaque règle compte pour ce qu'elle est : il n'y a pas de note sur "
            "100, et un serveur « à 100 % » n'existe pas. Dépliez les règles "
            "signalées pour comprendre ce qui est en jeu avant de corriger.",
        ])
        self._tracer(resume, niveau)

    def _tracer(self, resume: str, niveau: str):
        """UN événement par audit, avec le décompte. Libellé rédigé (brique 24)."""
        evenement = getattr(self._services, "evenement", None)
        if evenement is None:
            return
        try:
            evenement("audit", f"Audit : {self._titre_courant}", niveau, resume)
        except Exception:  # noqa: BLE001
            pass

    # ==================================================================
    #                              GESTES
    # ==================================================================
    def _executer_geste(self, geste, regle):
        chemin = self._plus_gros_log(regle) if ra.JETON_CHEMIN_LOG in geste.commande else ""
        try:
            commande = ra.commande_geste(geste, chemin)
        except ValueError:
            show_error(
                self,
                "Chemin de log refusé",
                "Le chemin remonté par le serveur n'est pas un fichier de log "
                "Docker valide. Aucune commande n'a été exécutée.",
            )
            return
        if not confirm_action(self, geste.libelle, geste.explication, commande,
                              danger=True):
            return
        # Corriger un réglage système suppose les droits root, et l'utilisateur
        # SSH ne les a pas forcément. `preparer_sudo` fabrique `sudo -S -p '' …`
        # et le mot de passe sur l'entrée standard — jamais en argument, jamais
        # au journal. Une commande sans `sudo` revient inchangée.
        a_lancer, entree = preparer_sudo(self, commande, self._ssh)
        if a_lancer is None:
            return  # saisie annulée
        self._ssh.run_async(a_lancer, lambda res, g=geste: self._on_geste(g, res),
                            input_data=entree)

    def _plus_gros_log(self, regle) -> str:
        etat = self._etats.get(regle.regle_id)
        if etat is None or not etat.sorties:
            return ""
        fichiers = diagnostic.parse_du_logs(etat.sorties[0].stdout)
        return fichiers[0].chemin if fichiers else ""

    def _on_geste(self, geste, res):
        reussi = res.exit_code == 0
        if not reussi:
            # Sortie complète, et stdout CONSERVÉ même quand stderr parle : les
            # marqueurs `SAUVEGARDE|` / `ABSENT|` du script disent où la
            # correction s'est arrêtée, et ils sortent sur stdout.
            sortie = "\n".join(
                part for part in ((res.stdout or "").strip(), (res.stderr or "").strip())
                if part
            )
            show_error(self, f"« {geste.libelle} » a échoué",
                       sortie or f"Code retour {res.exit_code}.")
        evenement = getattr(self._services, "evenement", None)
        if evenement is not None:
            try:
                evenement("audit", f"Correction : {geste.libelle}",
                          "reussite" if reussi else "probleme",
                          "Correction appliquée depuis l'Audit." if reussi
                          else "La correction n'a pas abouti.")
            except Exception:  # noqa: BLE001
                pass
        if reussi:
            self._bandeau.afficher("reussite", [
                f"« {geste.libelle} » a été appliqué.",
                "Relancez l'audit pour confirmer que la règle est bien passée "
                "au vert.",
            ])

    # ==================================================================
    #                              RAPPORT
    # ==================================================================
    def _rapport(self) -> str:
        maintenant = datetime.now().strftime("%d/%m/%Y %H:%M")
        lignes = [
            f"Rapport d'audit — {self._titre_courant}",
            f"Établi le {maintenant}",
            "",
            "⚠ Relisez ce rapport avant de le publier : il contient des noms de "
            "domaine, de conteneurs et des chemins de votre serveur.",
            "",
        ]
        evalues = [e for e in self._etats.values() if e.resultat is not None]
        if not evalues:
            lignes.append("Aucune règle n'a encore été évaluée.")
            return "\n".join(lignes)
        verdicts = [e.resultat.verdict for e in evalues]
        lignes.append(f"Synthèse : {diagnostic.texte_synthese_audit(verdicts)}.")
        lignes.append("")
        for domaine in ra.domaines_presents():
            regles = [e for e in evalues if e.regle.domaine == domaine]
            if not regles:
                continue
            lignes.append(f"== {domaine} ==")
            for etat in regles:
                lignes.append(f"[{etat.resultat.libelle.upper()}] "
                              f"{etat.regle.libelle} : {etat.resultat.resume}")
                if etat.resultat.detail:
                    lignes.append(etat.resultat.detail)
                if etat.resultat.correction:
                    lignes.append(f"Ligne à ajouter : {etat.resultat.correction}")
                lignes.append("")
        return "\n".join(lignes)


def get_page():
    from ui.main_window import PageDef

    # order=66 : juste après Dépannage (64) — numérotation de la phase
    # d'exploitation arrêtée dans `briques/21-postgres.md`.
    return PageDef("audit", "Audit", 66, AuditPage)
