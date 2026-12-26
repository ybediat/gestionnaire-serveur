"""modules/depannage.py — page « Dépannage » (brique 31, lot H).

Symptôme → vérifications en lecture seule → interprétation → geste proposé.

Tous les parcours de l'assistant (briques 12-14) vont du vide vers un serveur
qui marche. Aucun ne part d'un serveur **qui marchait et ne marche plus** —
alors que c'est le moment où on a le plus besoin d'aide et le moins de
sang-froid. Cette page apprend à **chercher** plutôt qu'à taper.

Le contenu (symptômes, vérifications, gestes) est de la donnée, dans
`diagnostics.py` ; le jugement est dans `core/diagnostic.py`. Cette page ne
contient QUE de l'interface : on peut ajouter une vérification sans y toucher.

Trois règles tenues ici :

* **Rien ne bloque l'interface.** Les vérifications s'enchaînent une par une en
  `run_async`, chacune relancée par le retour de la précédente. Aucun
  `time.sleep`, aucune attente active.
* **Aucune vérification ne modifie le serveur** (garanti par
  `tests/test_diagnostics.py`). C'est ce qui permet à « Tout vérifier »
  d'exister : on lance un bilan complet sur un serveur en panne sans réfléchir.
* **Les gestes ne partent jamais seuls** : `confirm_action` affiche la commande
  exacte, et l'explication dit ce que le geste NE répare PAS.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QBoxLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

import diagnostics
from common_styles import COLORS, apply_button_style_to_widget, apply_title_style_to_label
from core import diagnostic
from core.parcours import substituer_jetons
from ui.helpers import (
    BandeauVerdict,
    CarteRepliable,
    FlowLayout,
    HauteurListeAuContenu,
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

# Avertissement affiché à côté du bouton « Copier le rapport ». Le rapport est
# fait pour être collé sur un forum : il faut dire, AVANT le clic, qu'il peut
# contenir des noms de domaine et des chemins.
_AVERTISSEMENT_RAPPORT = (
    "Le rapport contient les commandes, leurs sorties et les conclusions. "
    "Il peut donc porter des noms de domaine, des noms de conteneurs et des "
    "chemins de votre serveur : relisez-le avant de le publier quelque part."
)


@dataclass
class _Resultat:
    """Une vérification exécutée et son interprétation."""

    verif: object
    commande: str
    sortie: str
    code: int
    verdict: object
    jetons: dict[str, str]


class DepannagePage(QWidget):
    """Page de diagnostic guidé."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        self._resultats: list[_Resultat] = []
        self._file: list[object] = []          # vérifications restant à exécuter
        self._en_cours = False
        self._sudo_ok = True
        self._titre_courant = ""
        self._jetons_courants: dict[str, str] = {}
        self._build()

    # ==================================================================
    #                            CONSTRUCTION
    # ==================================================================
    def _build(self):
        enveloppe = QVBoxLayout(self)
        enveloppe.setContentsMargins(0, 0, 0, 0)
        defilement = ZoneDefilante()
        enveloppe.addWidget(defilement)
        racine = defilement.nouveau_contenu(marges=(16, 8, 16, 16), espacement=12)

        titre = QLabel("Dépannage")
        apply_title_style_to_label(titre)
        racine.addWidget(titre)

        intro = texte_carte(
            "Choisissez ce que vous CONSTATEZ, pas ce que vous soupçonnez. "
            "Les vérifications ne font que lire : aucune ne modifie le serveur, "
            "vous pouvez donc les lancer sans réfléchir.",
            secondaire=True,
        )
        racine.addWidget(intro)

        self._colonnes = QBoxLayout(QBoxLayout.LeftToRight)
        self._colonnes.setSpacing(12)
        self._colonnes.addWidget(self._construire_colonne_gauche(), 1)
        self._colonnes.addWidget(self._construire_colonne_droite(), 2)
        racine.addLayout(self._colonnes)
        self._appliquer_agencement()

    def _construire_colonne_gauche(self) -> QWidget:
        """Les symptômes, en langage d'utilisateur, et les deux saisies."""
        cadre = carte("Que constatez-vous ?")
        boite = cadre.layout()

        self._liste = QListWidget()
        self._liste.setStyleSheet(
            f"QListWidget {{ border:1px solid {COLORS['border']}; border-radius:6px; "
            f"background:{COLORS['bg_alt']}; padding:3px 8px; }}"
            # Marge horizontale sur la LISTE, pas sur les lignes : Qt calcule le
            # retour à la ligne sans la marge interne d'une ligne, puis la
            # peint plus étroite et rogne le texte (« redémarre en ... »).
            "QListWidget::item { padding:5px 0px; margin:1px 0px; }"
        )
        for symptome in diagnostics.SYMPTOMES:
            item = QListWidgetItem(symptome.titre)
            item.setData(Qt.UserRole, symptome.symptome_id)
            self._liste.addItem(item)
        # Libellés à la ligne plutôt que rognés avec une barre horizontale.
        self._liste.setWordWrap(True)
        self._liste.setTextElideMode(Qt.ElideNone)
        self._liste.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # Sans `Adjust`, la hauteur des lignes est calculée une fois pour la
        # largeur de départ : à la ligne prévue, Qt rognait quand même certains
        # libellés (« Un conteneur redémarre en ... ») une fois la colonne étroite.
        self._liste.setResizeMode(QListView.Adjust)
        self._liste.currentRowChanged.connect(self._on_symptome_change)
        boite.addWidget(self._liste)

        self._description = texte_carte("", secondaire=True)
        boite.addWidget(self._description)

        # Deux saisies, remplies aussi par `set_params` depuis le Tableau de bord.
        self._conteneur = QLineEdit()
        self._conteneur.setPlaceholderText("Conteneur concerné (ex. nextcloud-app-1)")
        boite.addWidget(self._conteneur)

        self._domaine = QLineEdit()
        self._domaine.setPlaceholderText("Domaine concerné (ex. cloud.exemple.fr)")
        boite.addWidget(self._domaine)

        boutons = FlowLayout(espacement=8)
        self._btn_diagnostiquer = QPushButton("Diagnostiquer")
        apply_button_style_to_widget(self._btn_diagnostiquer, "primary")
        self._btn_diagnostiquer.clicked.connect(self._diagnostiquer)
        boutons.addWidget(self._btn_diagnostiquer)

        self._btn_tout = QPushButton("Tout vérifier")
        apply_button_style_to_widget(self._btn_tout, "secondary")
        self._btn_tout.setToolTip(
            "Bilan de santé complet : toutes les vérifications en lecture seule, "
            "utile même quand rien ne va mal."
        )
        self._btn_tout.clicked.connect(self._tout_verifier)
        boutons.addWidget(self._btn_tout)
        boite.addLayout(boutons)

        HauteurListeAuContenu(self._liste)   # après le remplissage de la liste
        if diagnostics.SYMPTOMES:
            self._liste.setCurrentRow(0)
        return cadre

    def _construire_colonne_droite(self) -> QWidget:
        """Le déroulé des vérifications, la synthèse et le rapport."""
        colonne = QWidget()
        boite = QVBoxLayout(colonne)
        boite.setContentsMargins(0, 0, 0, 0)
        boite.setSpacing(10)

        self._bandeau = BandeauVerdict()
        boite.addWidget(self._bandeau)

        self._rapport_layout = QBoxLayout(QBoxLayout.LeftToRight)
        self._etat = texte_carte("", secondaire=True)
        self._rapport_layout.addWidget(self._etat, 1)
        self._btn_rapport = bouton_copier(
            self._rapport, "Copier le rapport", _AVERTISSEMENT_RAPPORT
        )
        self._btn_rapport.setEnabled(False)
        self._rapport_layout.addWidget(self._btn_rapport)
        boite.addLayout(self._rapport_layout)

        # Pas de zone défilante propre aux résultats : la page défile déjà.
        self._contenu = QWidget()
        self._pile = QVBoxLayout(self._contenu)
        self._pile.setContentsMargins(0, 0, 0, 0)
        self._pile.setSpacing(8)
        self._pile.addStretch(1)
        boite.addWidget(self._contenu, 1)
        return colonne

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._appliquer_agencement()

    def _appliquer_agencement(self):
        if not hasattr(self, "_colonnes") or not hasattr(self, "_rapport_layout"):
            return
        compacte = self.width() < 820
        self._colonnes.setDirection(
            QBoxLayout.TopToBottom if compacte else QBoxLayout.LeftToRight
        )
        self._rapport_layout.setDirection(
            QBoxLayout.TopToBottom if self.width() < 520 else QBoxLayout.LeftToRight
        )

    # ==================================================================
    #                         ENTRÉE DEPUIS AILLEURS
    # ==================================================================
    def set_params(self, symptome_id: str = "", conteneur: str = "",
                   container: str = "", domaine: str = "", **_ignores):
        """Point d'entrée depuis le Tableau de bord (« Diagnostiquer »).

        `container` est accepté en plus de `conteneur` : c'est le nom qu'emploie
        déjà `modules/logs.py`, et l'appelant ne devrait pas avoir à se souvenir
        de quelle page parle quelle langue.

        Le diagnostic n'est PAS lancé automatiquement : on sélectionne le
        symptôme et on pré-remplit la saisie, l'utilisateur garde le clic. Une
        page qui part toute seule en exécutant huit commandes sur un serveur
        déjà en panne serait une mauvaise surprise.
        """
        nom = (conteneur or container or "").strip()
        if nom:
            self._conteneur.setText(nom)
        if domaine:
            self._domaine.setText(domaine.strip())
        if symptome_id:
            for rang in range(self._liste.count()):
                if self._liste.item(rang).data(Qt.UserRole) == symptome_id:
                    self._liste.setCurrentRow(rang)
                    break

    # ==================================================================
    #                              LANCEMENT
    # ==================================================================
    def _symptome_courant(self):
        item = self._liste.currentItem()
        return diagnostics.symptome(item.data(Qt.UserRole)) if item else None

    def _on_symptome_change(self, _rang: int):
        symptome = self._symptome_courant()
        if symptome is None:
            return
        self._description.setText(symptome.description)
        self._btn_diagnostiquer.setEnabled(not symptome.manuel and not self._en_cours)
        self._btn_diagnostiquer.setToolTip(
            "Ce symptôme est une checklist à faire depuis ce PC : aucune "
            "commande ne peut être envoyée à un serveur injoignable."
            if symptome.manuel else ""
        )
        if symptome.manuel:
            self._afficher_checklist(symptome)

    def _diagnostiquer(self):
        symptome = self._symptome_courant()
        if symptome is None or self._en_cours:
            return
        if symptome.manuel:
            self._afficher_checklist(symptome)
            return
        self._lancer(symptome.titre, diagnostics.verifications_de(symptome.symptome_id))

    def _tout_verifier(self):
        if self._en_cours:
            return
        self._lancer("Bilan complet", diagnostics.toutes_verifications_automatiques())

    def _lancer(self, titre: str, verifs: list):
        """Vide l'affichage et enchaîne les vérifications, une par une."""
        try:
            jetons = self._jetons()
        except ValueError as exc:
            show_error(self, "Information invalide", str(exc))
            return
        self._vider()
        self._titre_courant = titre
        self._resultats = []
        # Une campagne garde sa cible du premier au dernier retour asynchrone.
        # Modifier un champ pendant l'exécution ne peut ainsi jamais déplacer
        # les commandes suivantes, ni le geste proposé, vers une autre ressource.
        self._jetons_courants = dict(jetons)
        self._file = [v for v in verifs if self._utilisable(v)]
        ignorees = [v for v in verifs if not self._utilisable(v)]
        for verif in ignorees:
            self._ajouter_carte_ignoree(verif)
        if not self._file:
            self._etat.setText(
                "Rien à vérifier : renseignez le conteneur ou le domaine concerné."
            )
            return
        # Mot de passe sudo demandé UNE fois, avant le premier envoi : six
        # vérifications lisent des choses réservées à root (journal du noyau,
        # journal systemd, fail2ban, pare-feu, fichiers de Docker, processus en
        # écoute). Refuser ne bloque rien : elles rendront « indéterminé ».
        self._sudo_ok = amorcer_sudo(
            self, [substituer_jetons(v.commande, jetons) for v in self._file], self._ssh
        )
        self._en_cours = True
        self._btn_diagnostiquer.setEnabled(False)
        self._btn_tout.setEnabled(False)
        self._suivante()

    def _utilisable(self, verif) -> bool:
        """Une vérification dont le jeton n'est pas renseigné n'est pas lancée.

        Elle est affichée quand même, en « indéterminé » : la faire disparaître
        laisserait croire qu'elle a été faite et qu'elle n'a rien donné.
        """
        if getattr(verif, "besoin_conteneur", False) and not self._conteneur.text().strip():
            return False
        if getattr(verif, "besoin_domaine", False) and not self._domaine.text().strip():
            return False
        return True

    def _jetons(self) -> dict:
        return diagnostics.jetons_shell(
            self._config,
            conteneur=self._conteneur.text().strip(),
            domaine=self._domaine.text().strip(),
        )

    def _suivante(self):
        """Lance la vérification suivante, ou conclut s'il n'en reste plus."""
        if not self._file:
            self._conclure()
            return
        verif = self._file.pop(0)
        jetons = dict(self._jetons_courants)
        commande = substituer_jetons(verif.commande, jetons)
        self._etat.setText(
            f"Vérification en cours : {verif.libelle} "
            f"({len(self._resultats) + 1}/{len(self._resultats) + 1 + len(self._file)})"
        )
        if self._sudo_ok:
            a_lancer, entree = preparer_sudo(self, commande, self._ssh)
            if a_lancer is None:          # refus en cours de route
                self._sudo_ok = False
                a_lancer, entree = sans_sudo(commande), None
        else:
            # Sans les droits root, la commande part quand même : elle rendra
            # « indéterminé », ce qui est une réponse honnête.
            a_lancer, entree = sans_sudo(commande), None
            commande = a_lancer
        self._ssh.run_async(
            a_lancer,
            lambda res, v=verif, c=commande, j=jetons: self._on_resultat(v, c, j, res),
            input_data=entree,
        )

    def _on_resultat(self, verif, commande, jetons, res):
        """Retour d'une vérification (thread UI) : on juge, on affiche, on enchaîne."""
        sortie = (res.stdout or "") + (res.stderr or "" if res.exit_code != 0 else "")
        verdict = diagnostic.evaluer(
            res.stdout or "", res.exit_code,
            motif_probleme=verif.motif_probleme,
            motif_ok=verif.motif_ok,
            seuil=verif.seuil,
            pour_information=verif.pour_information,
            libelle_motif=verif.libelle_motif,
            codes_valides=verif.codes_valides,
            etat_vide=verif.etat_vide,
        )
        resultat = _Resultat(verif, commande, sortie, res.exit_code, verdict, dict(jetons))
        self._resultats.append(resultat)
        self._ajouter_carte(resultat)
        self._suivante()

    # ==================================================================
    #                              AFFICHAGE
    # ==================================================================
    def _vider(self):
        """Retire toutes les cartes de la pile (la pousse finale est conservée)."""
        self._bandeau.masquer()
        self._btn_rapport.setEnabled(False)
        self._etat.setText("")
        while self._pile.count() > 1:
            item = self._pile.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()

    def _inserer(self, widget: QWidget):
        """Insère avant la pousse finale, pour que les cartes restent en haut."""
        self._pile.insertWidget(self._pile.count() - 1, widget)

    def _ajouter_carte(self, resultat: _Resultat):
        verif = resultat.verif
        volet = CarteRepliable(
            f"{verif.libelle} — {resultat.verdict.libelle}",
            deplie=resultat.verdict.etat == diagnostic.CONFIRMEE,
            niveau=resultat.verdict.niveau,
        )
        informative = resultat.verdict.etat == diagnostic.INFORMATIF
        corps = volet.corps()
        corps.addWidget(texte_carte(verif.explication, secondaire=True))
        corps.addWidget(self._monospace(resultat.commande))
        corps.addWidget(texte_carte("Ce que le serveur a répondu :", secondaire=True))
        corps.addWidget(self._monospace(self._sortie_courte(resultat) or "(aucune sortie)"))
        # Sur une carte informative, dire tout de suite CE QU'ON A CHERCHÉ, juste
        # sous l'extrait : c'est ce qui permet de se dire « j'ai bien une erreur,
        # mais ce n'est pas mon problème » — avant de lire quoi que ce soit d'autre.
        if informative and resultat.verdict.resume:
            corps.addWidget(texte_carte(f"À lire ainsi : {resultat.verdict.resume}."))
        corps.addWidget(texte_carte(f"Comment le lire : {verif.interpretation}",
                                    secondaire=True))
        if resultat.verdict.resume and not informative:
            corps.addWidget(texte_carte(f"Conclusion : {resultat.verdict.resume}"))
        self._ajouter_geste(corps, resultat)
        self._inserer(volet)

    def _ajouter_carte_ignoree(self, verif):
        """Vérification non lancée faute de conteneur ou de domaine."""
        manque = "un conteneur" if getattr(verif, "besoin_conteneur", False) else "un domaine"
        volet = CarteRepliable(f"{verif.libelle} — non lancée", niveau="info")
        volet.corps().addWidget(texte_carte(
            f"Cette vérification a besoin que vous indiquiez {manque} dans la "
            "colonne de gauche. Elle n'a donc pas été exécutée — ce n'est pas "
            "un résultat, c'est une question qui n'a pas été posée.",
            secondaire=True,
        ))
        self._inserer(volet)

    def _ajouter_geste(self, corps, resultat: _Resultat):
        """Le geste n'est proposé QUE si la piste est confirmée."""
        if resultat.verdict.etat != diagnostic.CONFIRMEE or not resultat.verif.geste_id:
            return
        # Une absence de sortie peut confirmer qu'une ressource n'existe pas,
        # mais aucune réparation générique ne doit alors être improvisée.
        if not resultat.sortie.strip():
            return
        geste = diagnostics.geste(resultat.verif.geste_id)
        if geste is None:
            return
        corps.addWidget(texte_carte(geste.explication, secondaire=True))
        bouton = QPushButton(geste.libelle)
        apply_button_style_to_widget(bouton, "danger" if geste.sensible else "secondary")
        bouton.clicked.connect(
            lambda _=False, g=geste, j=dict(resultat.jetons): self._executer_geste(g, j)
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
    def _sortie_courte(resultat: _Resultat, lignes_max: int = 25) -> str:
        """Tronque une sortie verbeuse en gardant les lignes qui accusent.

        Le motif de la vérification est passé à `diagnostic.extrait_pertinent` :
        c'est lui qui a rendu le verdict, c'est donc lui qui désigne les lignes
        que l'utilisateur doit voir.
        """
        return diagnostic.extrait_pertinent(
            resultat.sortie, resultat.verif.motif_probleme, lignes_max=lignes_max,
        )

    def _afficher_checklist(self, symptome):
        """Le cas SSH : une checklist locale, sans aucune commande envoyée."""
        self._vider()
        self._titre_courant = symptome.titre
        self._resultats = []
        self._etat.setText("Checklist à faire depuis ce PC — aucune commande envoyée.")
        volet = CarteRepliable(symptome.titre, deplie=True, niveau="info")
        volet.corps().addWidget(texte_carte(symptome.description, secondaire=True))
        for rang, etape in enumerate(symptome.checklist, start=1):
            volet.corps().addWidget(texte_carte(f"{rang}. {etape}"))
        self._inserer(volet)
        self._btn_rapport.setEnabled(True)

    # ==================================================================
    #                              CONCLUSION
    # ==================================================================
    def _conclure(self):
        self._en_cours = False
        self._btn_tout.setEnabled(True)
        symptome = self._symptome_courant()
        self._btn_diagnostiquer.setEnabled(symptome is None or not symptome.manuel)
        self._btn_rapport.setEnabled(True)

        verdicts = [r.verdict for r in self._resultats]
        resume = diagnostic.texte_synthese(verdicts)
        niveau = diagnostic.niveau_synthese(verdicts)
        self._etat.setText("")
        self._bandeau.afficher(niveau, [
            f"{self._titre_courant} : {resume}.",
            self._conseil(verdicts),
        ])
        self._tracer(resume, niveau)

    @staticmethod
    def _conseil(verdicts) -> str:
        """Une phrase d'orientation, pas un oracle."""
        confirmees, suspectes, ecartees, indetermines = diagnostic.synthese(verdicts)
        informatifs = diagnostic.compter_informatifs(verdicts)
        if not (confirmees or suspectes or ecartees or indetermines) and informatifs:
            return ("Ce diagnostic n'a rien tranché : il n'a rassemblé que des "
                    "éléments à lire. Dépliez-les, et comparez surtout les HEURES "
                    "avec le moment où vous constatez le problème.")
        if confirmees:
            return ("Dépliez les pistes confirmées ci-dessous : traitez d'abord le "
                    "disque et la mémoire s'ils en font partie, rien d'autre ne "
                    "sera fiable tant qu'ils ne sont pas réglés.")
        if suspectes:
            return ("Aucune piste franche. Dépliez les vérifications « à vérifier » "
                    "et lisez leur interprétation : c'est là qu'est la suite.")
        if indetermines:
            return ("Des commandes n'ont pas abouti (absentes du serveur ou refusées) : "
                    "ce sont des trous d'information, pas des pannes.")
        conseil = ("Toutes les pistes sont écartées. Si le problème persiste, il est "
                   "probablement en amont du serveur : box, fournisseur d'accès, ou "
                   "l'appareil depuis lequel vous regardez.")
        if informatifs:
            # Le cas qui trompe : des cartes « pour information » pleines de lignes
            # rouges alors que le bandeau est vert. Le dire ici évite de croire
            # que la page se contredit.
            conseil += (" Les cartes « pour information » peuvent contenir des "
                        "erreurs sans que ce soit votre panne : un serveur en bonne "
                        "santé en produit tous les jours.")
        return conseil

    def _tracer(self, resume: str, niveau: str):
        """UN événement d'historique par diagnostic, jamais un par vérification.

        Le libellé est rédigé : ni commande brute, ni sortie serveur (brique 24).
        """
        evenement = getattr(self._services, "evenement", None)
        if evenement is None:
            return
        try:
            evenement("depannage", f"Diagnostic « {self._titre_courant} »", niveau, resume)
        except Exception:  # noqa: BLE001 — l'historique ne fait jamais tomber une page
            pass

    # ==================================================================
    #                                GESTES
    # ==================================================================
    def _executer_geste(self, geste, jetons=None):
        """Aucun geste ne part sans `confirm_action` affichant la commande."""
        if geste.commande.lstrip().startswith("#"):
            self._geste_local(geste, jetons)
            return
        try:
            valeurs = dict(jetons) if jetons is not None else self._jetons()
        except ValueError as exc:
            show_error(self, "Information invalide", str(exc))
            return
        commande = substituer_jetons(geste.commande, valeurs)
        if any(jeton in commande for jeton in diagnostics.TOUS_JETONS):
            show_error(self, "Information manquante",
                       "Cette réparation a besoin d'une valeur que vous n'avez pas "
                       "renseignée (conteneur, stack, adresse ou port).")
            return
        if not confirm_action(self, geste.libelle, geste.explication, commande,
                              danger=geste.sensible):
            return
        # Plusieurs réparations touchent le pare-feu, fail2ban ou les fichiers de
        # /var/lib/docker : root est nécessaire, et l'utilisateur SSH ne l'est
        # pas forcément. `preparer_sudo` est le seul endroit qui sait fabriquer
        # `sudo -S -p '' …` et le mot de passe sur l'entrée standard.
        a_lancer, entree = preparer_sudo(self, commande, self._ssh)
        if a_lancer is None:
            return  # saisie annulée
        self._ssh.run_async(a_lancer, lambda res, g=geste: self._on_geste(g, res),
                            input_data=entree)

    def _geste_local(self, geste, jetons=None):
        """Les deux gestes de navigation : aucune commande n'atteint le serveur."""
        cible = "logs" if geste.geste_id == "voir_logs_conteneur" else "stockage"
        if not self._services.page_exists(cible):
            return
        if cible == "logs":
            conteneur = (jetons or {}).get(
                diagnostics.JETON_CONTENEUR, self._conteneur.text().strip()
            )
            self._services.open_page("logs", container=conteneur)
        else:
            # Espace occupé par Docker et ménage : onglet Docker de la page Stockage.
            self._services.open_page("stockage", onglet="docker")

    def _on_geste(self, geste, res):
        reussi = res.exit_code == 0
        if not reussi:
            show_error(self, f"« {geste.libelle} » a échoué",
                       (res.stderr or res.stdout or "").strip()[:500]
                       or f"Code retour {res.exit_code}.")
        evenement = getattr(self._services, "evenement", None)
        if evenement is not None:
            try:
                evenement(
                    "depannage", f"Réparation : {geste.libelle}",
                    "reussite" if reussi else "probleme",
                    "Geste appliqué depuis le Dépannage." if reussi
                    else "Le geste n'a pas abouti.",
                )
            except Exception:  # noqa: BLE001
                pass
        if reussi:
            self._bandeau.afficher("reussite", [
                f"« {geste.libelle} » a été appliqué.",
                "Relancez le diagnostic pour vérifier que la piste est bien écartée : "
                "un geste qui « marche » cinq minutes n'a rien réparé.",
            ])

    # ==================================================================
    #                               RAPPORT
    # ==================================================================
    def _rapport(self) -> str:
        """Texte à coller sur un forum pour demander de l'aide.

        C'est ce qui remplace le « ça marche pas » sans information. L'ordre est
        celui de l'enquête : ce qu'on cherchait, ce qu'on a tapé, ce que le
        serveur a répondu, ce qu'on en a conclu.
        """
        maintenant = datetime.now().strftime("%d/%m/%Y %H:%M")
        lignes = [
            f"Rapport de dépannage — {self._titre_courant or 'diagnostic'}",
            f"Établi le {maintenant}",
            "",
            "⚠ Relisez ce rapport avant de le publier : il contient des noms de "
            "domaine, de conteneurs et des chemins de votre serveur.",
            "",
        ]
        symptome = self._symptome_courant()
        if symptome is not None and symptome.manuel:
            lignes.append(f"Symptôme : {symptome.titre} (checklist locale, "
                          "aucune commande envoyée au serveur)")
            lignes.append("")
            for rang, etape in enumerate(symptome.checklist, start=1):
                lignes.append(f"{rang}. {etape}")
            return "\n".join(lignes)

        if not self._resultats:
            lignes.append("Aucune vérification n'a encore été exécutée.")
            return "\n".join(lignes)

        verdicts = [r.verdict for r in self._resultats]
        lignes.append(f"Synthèse : {diagnostic.texte_synthese(verdicts)}.")
        lignes.append("")
        for resultat in self._resultats:
            lignes.append("─" * 60)
            lignes.append(f"[{resultat.verdict.libelle.upper()}] {resultat.verif.libelle}")
            lignes.append(f"$ {resultat.commande}")
            lignes.append(f"(code retour {resultat.code})")
            lignes.append(self._sortie_courte(resultat) or "(aucune sortie)")
            if resultat.verdict.resume:
                lignes.append(f"→ {resultat.verdict.resume}")
            lignes.append("")
        return "\n".join(lignes)


def get_page():
    from ui.main_window import PageDef

    # order=64 : entre Postgres (62) et Audit (66) — numérotation de la phase
    # d'exploitation arrêtée dans `briques/21-postgres.md`.
    return PageDef("depannage", "Dépannage", 64, DepannagePage)
