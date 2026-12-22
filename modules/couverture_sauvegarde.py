"""modules/couverture_sauvegarde.py — onglet « Couverture » (brique 53).

Scanne les conteneurs présents sur le serveur, les compare aux recettes de
sauvegarde déjà connues du catalogue (`couverture_sauvegarde.specs_connues`,
brique 47) et au registre déclaré (`backup_sources.json`, brique 17). Pour
chaque manque, deux issues, jamais d'automatisme silencieux :

  * « Configurer moi-même » → bascule vers l'onglet « Sauvegarder &
    historique » (`_SourceForm`, déjà l'éditeur existant) ;
  * « Déclarer automatiquement » → rejoue EXACTEMENT la recette du catalogue
    via `core.backup_sources.declarer_source`, effet 100 % local (aucune
    commande serveur), idempotent — même geste qu'à l'installation (47).

**Brique 65 — le sens inverse.** Une source déclarée dont l'application a été
retirée (`sources_orphelines`) n'apparaissait nulle part : ni manque, ni
couverte. Elle a donc sa propre carte, avec le geste symétrique
(« Retirer la déclaration » → `core.backup_sources.retirer_source`), derrière
`confirm_action` comme la suppression de l'éditeur de sources. La méthode
complète pour retirer une application est enseignée, elle, par la fiche
« Utilisation de Dockge ».

Montée UNIQUEMENT comme 4ᵉ onglet de `modules/sauvegardes.py` (comme
`modules/disque.py`) : pas de page autonome, donc pas ajoutée à `MODULE_IDS`.
"""
from __future__ import annotations

from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from common_styles import COLORS, apply_button_style_to_widget
from core.backup_sources import charger_pour_config, declarer_source, retirer_source
from couverture_sauvegarde import (
    CMD_DOCKER_PS,
    calculer_couverture,
    conteneurs_requis,
    note_pour,
    sources_orphelines,
)
from ui.helpers import ZoneDefilante, carte, confirm_action, texte_carte


class CouverturePage(QWidget):
    """Page « Couverture » : scan, cartes de manques, deux boutons chacune."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        self._dernier_docker_ps_out = ""
        self._a_scanne = False
        self._build()

    # ------------------------------------------------------------------ UI
    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 8, 20, 16)
        layout.setSpacing(10)

        aide = QLabel(
            "Compare ce qui est INSTALLÉ (conteneurs présents sur le serveur) à ce "
            "qui est DÉCLARÉ (onglet « Sauvegarder & historique »), pour les "
            "applications dont le catalogue connaît déjà une recette de "
            "sauvegarde. Une application installée autrement (stack manuelle, "
            "compose trouvé sur internet) n'apparaît pas ici : déclarez-la à la "
            "main, comme aujourd'hui.\n\n"
            "Dans l'autre sens, toute source déclarée — y compris à la main — "
            "dont plus aucun conteneur n'existe est signalée : c'est ce qui "
            "reste quand une application a été retirée sans sa déclaration."
        )
        aide.setWordWrap(True)
        aide.setStyleSheet(
            f"background:{COLORS['bg_alt']}; color:{COLORS['text_secondary']}; "
            f"border:1px solid {COLORS['border']}; border-radius:6px; padding:8px;"
        )
        layout.addWidget(aide)

        scan_row = QHBoxLayout()
        self._scan_btn = QPushButton("Scanner")
        apply_button_style_to_widget(self._scan_btn, "reload")
        self._scan_btn.clicked.connect(self.scan)
        scan_row.addWidget(self._scan_btn)
        scan_row.addStretch(1)
        layout.addLayout(scan_row)

        # Défile : évite qu'un long tableau ne pousse la fenêtre au-delà de
        # l'écran, même remède que les autres onglets de cette page (37).
        scroll = ZoneDefilante()
        self._corps = scroll.nouveau_contenu(espacement=10)
        self._corps.addStretch(1)
        layout.addWidget(scroll, 1)

        self._rendre_message("Cliquez sur « Scanner » pour comparer.")

    # ------------------------------------------------- cycle de vie / scan
    def showEvent(self, event):
        super().showEvent(event)
        if not self._a_scanne and self._ssh.is_connected():
            self.scan()

    def scan(self):
        if not self._ssh.is_connected():
            self._rendre_message("Connectez-vous au serveur (menu Fichier → Se connecter) pour scanner.")
            return
        self._scan_btn.setEnabled(False)
        self._ssh.run_async(CMD_DOCKER_PS, self._on_docker_ps)

    def _on_docker_ps(self, result):
        self._scan_btn.setEnabled(True)
        self._a_scanne = True
        if result.exit_code != 0:
            self._rendre_message(
                "Le scan des conteneurs a échoué : " + (result.stderr.strip() or "erreur inconnue")
            )
            return
        self._dernier_docker_ps_out = result.stdout
        self._recalculer_et_rendre()

    # ------------------------------------------------- rendu
    def _recalculer_et_rendre(self):
        sources = charger_pour_config(self._config, [])
        manques, _couvertes = calculer_couverture(self._dernier_docker_ps_out, sources)
        orphelines = sources_orphelines(self._dernier_docker_ps_out, sources)
        self._vider_corps()
        if not manques and not orphelines:
            self._rendre_message(
                "✔ Tout ce que l'appli connaît est couvert par une source déclarée, "
                "et chaque source déclarée a bien son application."
                if self._a_scanne else "Cliquez sur « Scanner » pour comparer."
            )
            return
        for spec in manques:
            self._corps.insertWidget(self._corps.count() - 1, self._carte_manque(spec))
        for source in orphelines:
            self._corps.insertWidget(self._corps.count() - 1, self._carte_orpheline(source))

    def _carte_manque(self, spec) -> QWidget:
        cadre = carte(spec.libelle)
        cadre.layout().addWidget(
            texte_carte(
                "Conteneur(s) détecté(s) : " + ", ".join(conteneurs_requis(spec)),
                secondaire=True,
            )
        )
        note = note_pour(spec.id)
        if note:
            avertissement = texte_carte(note, secondaire=True)
            avertissement.setStyleSheet(
                avertissement.styleSheet() + f"color:{COLORS['warning']};"
            )
            cadre.layout().addWidget(avertissement)
        row = QHBoxLayout()
        configurer_btn = QPushButton("Configurer moi-même")
        apply_button_style_to_widget(configurer_btn, "secondary")
        configurer_btn.clicked.connect(lambda: self._configurer_moi_meme())
        row.addWidget(configurer_btn)

        declarer_btn = QPushButton("Déclarer automatiquement")
        apply_button_style_to_widget(declarer_btn, "success")
        declarer_btn.clicked.connect(lambda _c=False, s=spec: self._declarer_automatiquement(s))
        row.addWidget(declarer_btn)
        row.addStretch(1)
        cadre.layout().addLayout(row)
        return cadre

    def _carte_orpheline(self, source) -> QWidget:
        """Source déclarée dont l'application n'existe plus (brique 65).

        Le sens inverse d'un manque, donc une carte à part : ici on ne propose
        pas de déclarer, on propose de retirer. Le geste est local et se
        confirme, comme la suppression de l'éditeur de sources.
        """
        cadre = carte(f"{source.libelle or source.id} — application introuvable")
        cadre.layout().addWidget(
            texte_carte(
                "Conteneur(s) déclaré(s), absent(s) du serveur : "
                + ", ".join(conteneurs_requis(source)),
                secondaire=True,
            )
        )
        alerte = texte_carte(
            "Cette source est sauvegardée pour rien : chaque exécution échoue sur "
            "un conteneur qui n'existe plus, et l'Audit la comptera indéfiniment "
            "comme « sans sauvegarde récente ». Si l'application a été retirée "
            "volontairement, retirez sa déclaration. Si elle devrait être là, "
            "c'est le conteneur qu'il faut rétablir — pas la déclaration.",
            secondaire=True,
        )
        alerte.setStyleSheet(alerte.styleSheet() + f"color:{COLORS['warning']};")
        cadre.layout().addWidget(alerte)

        row = QHBoxLayout()
        editer_btn = QPushButton("Ouvrir l'éditeur de sources")
        apply_button_style_to_widget(editer_btn, "secondary")
        editer_btn.clicked.connect(lambda: self._configurer_moi_meme())
        row.addWidget(editer_btn)

        retirer_btn = QPushButton("Retirer la déclaration")
        apply_button_style_to_widget(retirer_btn, "danger")
        retirer_btn.clicked.connect(lambda _c=False, s=source: self._retirer_declaration(s))
        row.addWidget(retirer_btn)
        row.addStretch(1)
        cadre.layout().addLayout(row)
        return cadre

    def _rendre_message(self, texte: str):
        self._vider_corps()
        self._corps.insertWidget(0, texte_carte(texte, secondaire=True))

    def _vider_corps(self):
        # Seuls des widgets (cartes, message) sont insérés ici — jamais un
        # layout brut — donc `takeAt(0).widget()` suffit.
        while self._corps.count() > 1:
            widget = self._corps.takeAt(0).widget()
            if widget is not None:
                widget.deleteLater()

    # ------------------------------------------------- actions
    def _configurer_moi_meme(self):
        if self._services.page_exists("sauvegardes"):
            self._services.open_page("sauvegardes", onglet="historique")

    def _retirer_declaration(self, source):
        libelle = source.libelle or source.id
        if not confirm_action(
            self,
            "Retirer la déclaration",
            f"Retirer la source « {libelle} » du registre des sauvegardes ?\n\n"
            "Elle ne sera plus sauvegardée, ni comptée par l'Audit. Les archives "
            "et dumps DÉJÀ produits pour cette source restent sur le serveur : "
            "les supprimer, si vous le souhaitez, est un geste séparé (onglet "
            "« Sauvegarder & historique »).",
            "# action locale (sur ce PC) — aucune commande n'est envoyée au serveur",
            danger=True,
        ):
            return
        retiree = retirer_source(self._config, [], source.id)
        evenement = getattr(self._services, "evenement", None)
        if evenement is not None and retiree:
            evenement(
                "couverture_sauvegarde",
                f"Source « {libelle} » retirée du registre",
                "info",
                "Son application n'était plus installée (onglet Couverture).",
            )
        self._recalculer_et_rendre()

    def _declarer_automatiquement(self, spec):
        ajoutee = declarer_source(self._config, [], spec)
        evenement = getattr(self._services, "evenement", None)
        if evenement is not None and ajoutee:
            evenement(
                "couverture_sauvegarde",
                f"Source « {spec.libelle} » déclarée automatiquement",
                "reussite",
                "Depuis l'onglet Couverture de la page Sauvegardes.",
            )
        self._recalculer_et_rendre()


def get_page():
    """Descripteur de page (montée comme onglet, pas ajoutée à `MODULE_IDS`)."""
    from ui.main_window import PageDef

    return PageDef("couverture_sauvegarde", "Couverture", 40, CouverturePage)
