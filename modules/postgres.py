"""modules/postgres.py — page « Postgres » (brique 21).

Comprendre et entretenir ses clusters, là où le reste de l'appli ne voit
Postgres que sous l'angle « sauvegarde » : quelles bases, quelle taille, qui est
connecté, pourquoi un VACUUM, et les deux ou trois écritures dont on a besoin
quand on installe une application à la main.

INTENTION, à garder en tête avant d'ajouter quoi que ce soit ici : si l'appli
permet un geste, son but premier est de l'EXPLIQUER. Chaque bouton porte un
« ? » qui déplie sa fiche, et affiche le SQL exact avant d'exécuter. Un bouton
sans fiche est un bug (c'est testé sur le catalogue).

Ce que la page ne fait pas, et pourquoi, est écrit à l'écran plutôt que
simplement absent : pas de SQL libre (c'est la page Console), pas de `DROP`,
pas de `VACUUM FULL`, pas de `SUPERUSER`, aucune modification de données.

Conventions respectées :
  * réseau jamais bloquant : tout passe par `ssh.run_async` ;
  * rien ne s'exécute à l'affichage de la page ni au changement d'un sélecteur —
    c'est un bouton explicite qui déclenche la lecture ;
  * écritures via `confirm_action` montrant le SQL exact ; le mot de passe d'un
    nouveau rôle part par l'entrée standard et s'affiche masqué ;
  * styles GUSH, couleurs via `COLORS`.

Le SQL vit dans `postgres_fiches.py` (donnée), les commandes et l'échappement
dans `core/postgres_admin.py` (pur, testé). Ce fichier n'assemble que l'écran.
Ses fonctions pures sont testées par `tests/test_postgres_page.py`.
"""
from __future__ import annotations

import time

from PySide6.QtCore import QSettings, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

import postgres_fiches as fiches
from common_styles import COLORS, apply_button_style_to_widget, get_table_style
from core import backup_sources, docker_api, pg_accounts, postgres_admin
from custom_widgets import SafeComboBox, SegmentedSwitch
from ui.helpers import (
    BlocFiche,
    CarteRepliable,
    DynamicTabWidget,
    FlowLayout,
    ZoneDefilante,
    bouton_fiche,
    carte,
    confirm_action,
    show_error,
    texte_carte,
)

# `docker ps` complet : on cherche aussi les conteneurs arrêtés, pour que le
# sélecteur propose un cluster éteint plutôt que de faire croire qu'il n'existe pas.
CMD_DOCKER_PS = "docker ps -a --no-trunc --format '{{json .}}'"

# Au-delà, une session `idle in transaction` est signalée : elle garde ses
# verrous et empêche le VACUUM de recycler quoi que ce soit (fiche `connexions`).
SEUIL_TRANSACTION_OUVERTE = 300  # secondes

# Une requête plus longue est coupée à l'affichage — le tableau doit rester
# lisible, la requête complète n'apporte rien de plus à l'œil.
LONGUEUR_REQUETE = 200

# L'entretien peut durer : un VACUUM sur une grosse base dépasse largement le
# délai par défaut de `run_async`.
TIMEOUT_ENTRETIEN = 900


# ============================================================================
#                       FONCTIONS PURES (testables)
# ============================================================================
def conteneurs_candidats(sortie_docker_ps: str, config, sources) -> list[str]:
    """Liste ordonnée des conteneurs Postgres à proposer dans le sélecteur.

    Trois provenances, fusionnées sans doublon et dans cet ordre de confiance :
      1. les conteneurs dont l'image ressemble à `postgres` (`docker ps -a`) ;
      2. celui déclaré dans les réglages (`postgres_container`) ;
      3. ceux des sources de sauvegarde déclarées (brique 17), qui pointent des
         clusters que l'utilisateur a déjà nommés lui-même.

    Le conteneur Nextcloud n'a rien à faire ici : il héberge l'application, pas
    la base. La saisie libre reste possible dans le sélecteur, donc cette liste
    n'a pas à être exhaustive — seulement utile.
    """
    noms: list[str] = []

    def ajouter(nom: str):
        nom = (nom or "").strip()
        if nom and nom not in noms:
            noms.append(nom)

    for conteneur in docker_api.parse_docker_ps(sortie_docker_ps or ""):
        image = conteneur.image.lower()
        if "postgres" in image or "postgis" in image or "timescale" in image:
            ajouter(conteneur.name)

    if config is not None:
        ajouter(str(config.get("postgres_container") or ""))

    for source in sources or []:
        if getattr(source, "base", None) is not None:
            ajouter(source.base.conteneur)

    return noms


def duree_lisible(secondes) -> str:
    """Durée d'une session, en français et sans fausse précision.

    `-1` marque une session sans `state_change` (un processus système qui n'a
    jamais changé d'état) : « — » plutôt qu'une durée inventée.
    """
    try:
        valeur = int(str(secondes).strip())
    except (TypeError, ValueError):
        return "—"
    if valeur < 0:
        return "—"
    if valeur < 60:
        return f"{valeur} s"
    if valeur < 3600:
        return f"{valeur // 60} min"
    heures, reste = divmod(valeur, 3600)
    return f"{heures} h {reste // 60:02d}"


def session_suspecte(etat: str, secondes, seuil: int = SEUIL_TRANSACTION_OUVERTE) -> bool:
    """Vrai pour une transaction laissée ouverte au-delà du seuil.

    Uniquement `idle in transaction` : une session `active` de dix minutes fait
    peut-être simplement un gros calcul, la signaler serait du bruit.
    """
    if (etat or "").strip() != "idle in transaction":
        return False
    try:
        return int(str(secondes).strip()) >= seuil
    except (TypeError, ValueError):
        return False


def tronquer_requete(sql: str, longueur: int = LONGUEUR_REQUETE) -> str:
    """Requête ramenée à une ligne courte pour la colonne du tableau."""
    texte = " ".join((sql or "").split())
    if len(texte) <= longueur:
        return texte
    return texte[: longueur - 1] + "…"


def peut_interrompre(backend_type: str) -> tuple[bool, str]:
    """Dit si une ligne d'activité peut être interrompue, et sinon pourquoi.

    Seules les sessions client se terminent : interrompre le `checkpointer` ou
    l'`autovacuum launcher` n'a pas de sens, PostgreSQL les relance aussitôt.

    Note sur « sa propre session » (demandée par la spec) : elle ne peut pas
    apparaître dans ce tableau. Chaque lecture ouvre un `psql` qui se termine
    immédiatement après, donc au moment où l'utilisateur clique, le processus
    qui a produit la liste n'existe plus depuis longtemps.
    """
    genre = (backend_type or "").strip()
    if genre and genre != "client backend":
        return False, f"processus système ({genre}) — PostgreSQL le relancerait aussitôt"
    return True, ""


def resume_verdict(lignes: list[list[str]]) -> str:
    """Phrase de synthèse du volet Activité."""
    if not lignes:
        return "Aucune session."
    clients = [l for l in lignes if len(l) > 5 and l[5].strip() == "client backend"]
    suspectes = [l for l in clients if len(l) > 4 and session_suspecte(l[3], l[4])]
    texte = f"{len(clients)} session(s) client sur {len(lignes)} processus"
    if suspectes:
        texte += f" — {len(suspectes)} transaction(s) laissée(s) ouverte(s)"
    return texte + "."


# --------------------------------------------------- préparation (brique 64)
def roles_modifiables(roles: list[list[str]]) -> list[str]:
    """Rôles dont la page accepte de changer le mot de passe.

    Les superutilisateurs en sont exclus, et c'est un refus assumé : leur mot de
    passe vit aussi dans le `.env` du compose (`POSTGRES_PASSWORD`), d'où le
    conteneur le lit au démarrage. Le changer ici seulement désynchronise les
    deux sans aucune erreur visible (fiche `mot_de_passe_role`).
    """
    return [ligne[0] for ligne in roles
            if ligne and ligne[0] and not (len(ligne) > 3 and ligne[3].strip() == "t")]


def motif_refus_mot_de_passe(role: str, roles: list[list[str]]) -> str:
    """Explique pourquoi un rôle n'est pas modifiable, ou chaîne vide."""
    if not role:
        return "Aucun rôle sélectionné."
    for ligne in roles:
        if ligne and ligne[0] == role:
            if len(ligne) > 3 and ligne[3].strip() == "t":
                return (
                    f"« {role} » est superutilisateur : son mot de passe vit "
                    "aussi dans le .env du compose. Voir la fiche."
                )
            return ""
    return f"Le rôle « {role} » n'est pas dans la liste lue au serveur."


def proprietaire_de(nom: str, lignes: list[list[str]]) -> str:
    """Propriétaire d'une base ou d'un schéma, d'après le tableau déjà lu.

    Les deux requêtes du catalogue mettent le propriétaire en colonne 2, ce qui
    permet de proposer le bon rôle par défaut plutôt que de le faire deviner —
    c'est LE paramètre que tout le monde se trompe dans un `ALTER DEFAULT
    PRIVILEGES` (fiche `privileges_par_defaut`).
    """
    for ligne in lignes:
        if ligne and ligne[0] == nom:
            return ligne[1] if len(ligne) > 1 else ""
    return ""


def script_sans_effet(sortie: str) -> bool:
    """Vrai quand psql n'a exécuté aucun ordre, alors qu'il sort en 0.

    `psql -f -` sur une entrée vide ne fait rien et rend 0 : c'est ce qui a
    rendu muet le bug du 29/08/2026 (`docker exec` sans `-i`, voir
    `core.postgres_admin.pg_exec`). Or psql écrit une étiquette par ordre
    exécuté (`CREATE ROLE`, `GRANT`…) : une sortie vide veut dire que le script
    n'est jamais arrivé jusqu'à lui.

    Le filet est volontairement bête — présence ou non de sortie — parce qu'il
    doit rester vrai pour tout script futur. Un code retour de 0 ne prouve rien
    quand rien n'a été lu.
    """
    return not (sortie or "").strip()


def motif_nom_pris(nom: str, existants: list[str], quoi: str) -> str:
    """Refus préalable quand un nom est déjà pris, avec la suite à donner.

    L'appli ne supprime jamais rien : un assistant qui échoue à mi-course sur un
    « already exists » laisserait un rôle créé et pas de base, sans rien pour
    rattraper. Mieux vaut refuser avant d'avoir commencé.
    """
    if nom and nom in existants:
        return (
            f"{quoi} « {nom} » existe déjà. L'assistant ne reprend pas un objet "
            "existant : donnez-lui un autre nom, ou utilisez les gestes du volet "
            "« Créer » un par un."
        )
    return ""


# ============================================================================
#                              DIALOGUES
# ============================================================================
# Tous les dialogues de cette page passent par `_dialogue_defilant` : leurs
# fiches font plusieurs paragraphes, et un dialogue à layout simple grandit
# quand on en déplie une. Voir la docstring pour ce que ça cassait.


# Plafond de politesse : même si un dialogue avait un contenu replié énorme, on
# ne l'ouvre pas plein écran. L'écran reste la borne dure, celle-ci est la borne
# de confort.
HAUTEUR_MAX_DIALOGUE = 780

# Marge sous la zone défilante : la rangée de boutons et ses marges. Approchée
# volontairement — elle ne sert qu'à choisir la hauteur d'OUVERTURE, une erreur
# de quelques pixels se voit à peine et ne casse rien (le corps défile).
_CHROME_DIALOGUE = 70


def _dialogue_defilant(dialog: QDialog, largeur: int):
    """Prépare un dialogue dont le CORPS défile et dont les boutons restent là.

    Problème constaté le 30/08/2026 par Yannis : déplier un « ? » agrandit le
    layout, donc le dialogue, et les boutons « Continuer… » / « Annuler »
    sortent par le bas de l'écran — sur un très grand écran comme sur un petit,
    puisque c'est le CONTENU qui décide de la hauteur. Il n'y a alors plus aucun
    moyen de valider : la fiche qu'on venait d'ouvrir pour comprendre est ce qui
    rend le formulaire inutilisable.

    La réponse est structurelle, pas cosmétique :

    * le corps vit dans un `QScrollArea`, dont la taille minimale est petite :
      quoi qu'on déplie, le dialogue ne grandit plus, le contenu défile ;
    * les boutons sont posés HORS de cette zone, donc toujours atteignables ;
    * la hauteur d'ouverture n'est pas donnée ici — elle est MESURÉE sur le
      contenu replié par `_terminer_dialogue`, puis bornée par l'écran réel.

    Returns:
        `(corps, exterieur)` — le layout où empiler le formulaire, et celui où
        poser les boutons (`_terminer_dialogue` prend le second).
    """
    exterieur = QVBoxLayout(dialog)
    exterieur.setContentsMargins(0, 0, 0, 0)
    exterieur.setSpacing(0)

    zone = QScrollArea()
    zone.setWidgetResizable(True)
    zone.setFrameShape(QScrollArea.NoFrame)
    contenu = QWidget()
    corps = QVBoxLayout(contenu)
    corps.setContentsMargins(16, 16, 16, 16)
    corps.setSpacing(10)
    zone.setWidget(contenu)
    exterieur.addWidget(zone, 1)

    ecran = dialog.screen() or QGuiApplication.primaryScreen()
    if ecran is not None:
        largeur = min(largeur, max(400, ecran.availableGeometry().width() - 80))
    dialog.resize(largeur, HAUTEUR_MAX_DIALOGUE)
    return corps, exterieur


def _hauteur_ouverture(dialog: QDialog) -> int:
    """Hauteur à laquelle ouvrir : celle du contenu REPLIÉ, bornée par l'écran.

    Mesurée, et pas écrite en dur, parce qu'une constante par dialogue devient
    fausse à la première retouche de texte — et que le symptôme (barre de
    défilement dès l'ouverture, ou grand vide sous le formulaire) est de ceux
    qu'on ne voit pas en relisant du code.

    La borne dure vient de `availableGeometry`, qui retire déjà la barre des
    tâches ; les 80 px de marge sont pour le cadre de la fenêtre, sans quoi un
    dialogue exactement à la hauteur disponible se retrouve à cheval sur le bord.
    """
    zone = dialog.findChild(QScrollArea)
    if zone is None or zone.widget() is None:
        return dialog.height()
    plafond = HAUTEUR_MAX_DIALOGUE
    ecran = dialog.screen() or QGuiApplication.primaryScreen()
    if ecran is not None:
        plafond = min(plafond, max(320, ecran.availableGeometry().height() - 80))

    # `sizeHint()` seul SOUS-ESTIME tout ce qui revient à la ligne : il est
    # calculé pour la largeur que le widget préférerait, pas pour celle qu'on
    # lui impose. Un texte de fiche déplié « rentre » donc sur le papier et
    # déborde à l'écran. `heightForWidth` pose la vraie question : quelle
    # hauteur, à CETTE largeur ?
    contenu = zone.widget()
    # Une marge pour la barre de défilement éventuelle : mieux vaut un dialogue
    # dix pixels trop haut qu'une barre qui apparaît et rétrécit encore le texte.
    largeur_utile = max(200, dialog.width() - 24)
    mise_en_page = contenu.layout()
    if mise_en_page is not None and mise_en_page.hasHeightForWidth():
        hauteur_contenu = mise_en_page.heightForWidth(largeur_utile)
    else:
        hauteur_contenu = contenu.sizeHint().height()
    return max(240, min(hauteur_contenu + _CHROME_DIALOGUE, plafond))


def _fiche_repliee(boite, fiche_id: str, libelle: str):
    """Ligne « libellé + ? » et sa fiche repliée, dans un dialogue.

    Repliée et non dépliée, contrairement aux trois dialogues de la brique 21 :
    les fiches de la 64 sont longues, et un formulaire qui commence par un mur
    de texte ne se remplit pas. L'explication reste à un clic.
    """
    bloc = BlocFiche(fiches.texte_fiche(fiche_id))
    ligne = QHBoxLayout()
    ligne.addWidget(texte_carte(libelle, secondaire=True))
    ligne.addWidget(bouton_fiche(bloc, libelle))
    ligne.addStretch(1)
    boite.addLayout(ligne)
    boite.addWidget(bloc)   # parenter AVANT d'afficher (voir _build_plus_loin)
    return bloc


def _label_erreur(boite) -> QLabel:
    """Le message de refus d'un dialogue : masqué tant qu'il n'y a rien à dire."""
    label = QLabel("")
    label.setWordWrap(True)
    label.setStyleSheet(f"color:{COLORS['danger']};")
    label.setVisible(False)
    boite.addWidget(label)
    return label


def _champ_mot_de_passe(form: QFormLayout, libelle: str = "Mot de passe :"):
    """Couple « mot de passe + confirmation », toujours ensemble."""
    mdp = QLineEdit()
    mdp.setEchoMode(QLineEdit.Password)
    form.addRow(libelle, mdp)
    mdp2 = QLineEdit()
    mdp2.setEchoMode(QLineEdit.Password)
    form.addRow("Confirmation :", mdp2)
    return mdp, mdp2


def _verifier_mot_de_passe(mdp: QLineEdit, mdp2: QLineEdit) -> str:
    """Message d'erreur du couple mot de passe/confirmation, ou chaîne vide."""
    if not mdp.text():
        return "Le mot de passe est vide."
    if mdp.text() != mdp2.text():
        return "Les deux mots de passe ne correspondent pas."
    return ""


def _terminer_dialogue(exterieur, sur_validation, sur_annulation,
                       libelle: str = "Continuer…", annulable: bool = True):
    """Dernière ligne de tout dialogue de cette page : les boutons, puis la taille.

    Deux gestes dans une fonction, et c'est voulu : ils vont toujours ensemble
    et se font toujours en dernier. Les boutons sont posés HORS de la zone
    défilante (d'où leurs marges à eux), et la hauteur d'ouverture ne peut être
    mesurée qu'une fois tout le contenu en place.

    `annulable=False` pour un écran de fin, qui n'a rien à annuler.
    """
    drapeaux = QDialogButtonBox.Ok
    if annulable:
        drapeaux |= QDialogButtonBox.Cancel
    boutons = QDialogButtonBox(drapeaux)
    boutons.button(QDialogButtonBox.Ok).setText(libelle)
    boutons.accepted.connect(sur_validation)
    if annulable:
        boutons.button(QDialogButtonBox.Cancel).setText("Annuler")
        boutons.rejected.connect(sur_annulation)
    ligne = QHBoxLayout()
    ligne.setContentsMargins(16, 8, 16, 16)
    ligne.addWidget(boutons)
    exterieur.addLayout(ligne)

    dialog = exterieur.parentWidget()
    if dialog is not None:
        dialog.resize(dialog.width(), _hauteur_ouverture(dialog))
    return boutons


class _CreerBaseDialog(QDialog):
    """Arguments de `CREATE DATABASE`. Aucune exécution ici."""

    def __init__(self, parent, roles: list[str], defaut: str):
        super().__init__(parent)
        self.setWindowTitle("Créer une base")
        self.setModal(True)
        boite, exterieur = _dialogue_defilant(self, 520)

        rappel = BlocFiche(fiches.texte_fiche("base_vs_schema"))
        boite.addWidget(rappel)   # parenter AVANT d'afficher (voir _build_plus_loin)
        rappel.setVisible(True)

        form = QFormLayout()
        self._nom = QLineEdit()
        self._nom.setPlaceholderText("minuscules, chiffres et « _ »")
        form.addRow("Nom de la base :", self._nom)
        self._proprietaire = SafeComboBox()
        for role in roles:
            self._proprietaire.addItem(role, role)
        index = self._proprietaire.findData(defaut)
        if index >= 0:
            self._proprietaire.setCurrentIndex(index)
        form.addRow("Propriétaire :", self._proprietaire)
        encodage = QLabel("UTF8 (non modifiable)")
        encodage.setStyleSheet(f"color:{COLORS['text_secondary']};")
        form.addRow("Encodage :", encodage)
        boite.addLayout(form)
        boite.addStretch(1)

        _terminer_dialogue(exterieur, self.accept, self.reject)

    def valeurs(self) -> tuple[str, str]:
        return self._nom.text().strip(), str(self._proprietaire.currentData() or "")


class _CreerRoleDialog(QDialog):
    """Arguments de `CREATE ROLE`. Pas de case SUPERUSER, et c'est expliqué."""

    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Créer un rôle applicatif")
        self.setModal(True)
        boite, exterieur = _dialogue_defilant(self, 560)

        rappel = BlocFiche(fiches.texte_fiche("roles_moindre_privilege"))
        boite.addWidget(rappel)   # parenter AVANT d'afficher (voir _build_plus_loin)
        rappel.setVisible(True)

        form = QFormLayout()
        self._nom = QLineEdit()
        self._nom.setPlaceholderText("ex. demo_app")
        form.addRow("Nom du rôle :", self._nom)
        self._mdp = QLineEdit()
        self._mdp.setEchoMode(QLineEdit.Password)
        form.addRow("Mot de passe :", self._mdp)
        self._mdp2 = QLineEdit()
        self._mdp2.setEchoMode(QLineEdit.Password)
        form.addRow("Confirmation :", self._mdp2)
        boite.addLayout(form)

        self._login = QCheckBox("LOGIN — le rôle peut se connecter")
        self._login.setChecked(True)
        boite.addWidget(self._login)
        self._createdb = QCheckBox("CREATEDB — le rôle peut créer ses propres bases")
        boite.addWidget(self._createdb)

        self._erreur = QLabel("")
        self._erreur.setWordWrap(True)
        self._erreur.setStyleSheet(f"color:{COLORS['danger']};")
        self._erreur.setVisible(False)
        boite.addWidget(self._erreur)
        boite.addStretch(1)

        _terminer_dialogue(exterieur, self._valider, self.reject)

    def _valider(self):
        erreur = postgres_admin.valider_nom_objet(self._nom.text().strip())
        if erreur is None and not self._mdp.text():
            erreur = "Le mot de passe est vide."
        elif erreur is None and self._mdp.text() != self._mdp2.text():
            erreur = "Les deux mots de passe ne correspondent pas."
        if erreur:
            self._erreur.setText(erreur)
            self._erreur.setVisible(True)
            return
        self.accept()

    def valeurs(self) -> tuple[str, str, bool, bool]:
        return (
            self._nom.text().strip(),
            self._mdp.text(),
            self._login.isChecked(),
            self._createdb.isChecked(),
        )


class _DroitsDialog(QDialog):
    """Donner à un rôle les droits sur une base : propriétaire ou GRANT."""

    _EXPLICATION = (
        "**Propriétaire** — le rôle possède la base : il peut tout y faire, y "
        "compris la supprimer. C'est ce qu'on veut pour l'application à qui la "
        "base appartient.\n\n"
        "**GRANT** — le rôle peut s'en servir sans la posséder. C'est ce qu'on "
        "veut pour un second rôle (outil de sauvegarde, accès en lecture) qui "
        "ne doit pas pouvoir la détruire."
    )

    def __init__(self, parent, bases: list[str], roles: list[str], base_defaut: str):
        super().__init__(parent)
        self.setWindowTitle("Donner des droits sur une base")
        self.setModal(True)
        boite, exterieur = _dialogue_defilant(self, 520)

        rappel = BlocFiche(self._EXPLICATION)
        boite.addWidget(rappel)   # parenter AVANT d'afficher (voir _build_plus_loin)
        rappel.setVisible(True)

        form = QFormLayout()
        self._base = SafeComboBox()
        for base in bases:
            self._base.addItem(base, base)
        index = self._base.findData(base_defaut)
        if index >= 0:
            self._base.setCurrentIndex(index)
        form.addRow("Base :", self._base)
        self._role = SafeComboBox()
        for role in roles:
            self._role.addItem(role, role)
        form.addRow("Rôle :", self._role)
        boite.addLayout(form)

        self._proprietaire = QRadioButton("En faire le propriétaire (ALTER DATABASE … OWNER TO)")
        self._proprietaire.setChecked(True)
        boite.addWidget(self._proprietaire)
        self._grant = QRadioButton("Lui donner les privilèges (GRANT ALL PRIVILEGES)")
        boite.addWidget(self._grant)
        boite.addStretch(1)

        _terminer_dialogue(exterieur, self.accept, self.reject)

    def valeurs(self) -> tuple[str, str, bool]:
        return (
            str(self._base.currentData() or ""),
            str(self._role.currentData() or ""),
            self._proprietaire.isChecked(),
        )


# ============================================================================
#                    ASSISTANTS DE PRÉPARATION (brique 64)
# ============================================================================
class _PreparerBaseDialog(QDialog):
    """La recette complète, en un formulaire. Aucune exécution ici.

    Tous les contrôles sont faits AVANT de sortir du dialogue : nom valide, nom
    pas déjà pris, mot de passe confirmé. La raison est dans
    `motif_nom_pris` — l'appli ne supprimant jamais rien, un script qui échoue à
    mi-course ne se rattrape pas.
    """

    def __init__(self, parent, bases: list[str], roles: list[str]):
        super().__init__(parent)
        self.setWindowTitle("Préparer une base pour une application")
        self.setModal(True)
        self._bases, self._roles = bases, roles
        self._base_modifiee = False
        self._role_modifie = False
        self._schema_modifie = False

        boite, exterieur = _dialogue_defilant(self, 640)

        boite.addWidget(texte_carte(
            "De rien à une base prête à recevoir un logiciel métier : un rôle, "
            "une base dont il est propriétaire, un endroit où poser ses tables. "
            "Le script complet s'affichera avant d'être exécuté.",
            secondaire=True,
        ))
        _fiche_repliee(boite, "preparer_base", "Ce que fait l'assistant, étape par étape")

        form = QFormLayout()
        self._app = QLineEdit()
        self._app.setPlaceholderText("ex. facturation")
        self._app.textEdited.connect(self._suggerer)
        form.addRow("Nom de l'application :", self._app)

        self._base = QLineEdit()
        self._base.textEdited.connect(lambda _: setattr(self, "_base_modifiee", True))
        form.addRow("Base à créer :", self._base)

        self._role = QLineEdit()
        self._role.textEdited.connect(lambda _: setattr(self, "_role_modifie", True))
        form.addRow("Rôle à créer :", self._role)

        self._mdp, self._mdp2 = _champ_mot_de_passe(form, "Mot de passe du rôle :")
        boite.addLayout(form)

        boite.addWidget(texte_carte("Où l'application posera ses tables :", secondaire=True))
        self._public = QRadioButton(
            "Le schéma « public » de la base (cas normal, à choisir en cas de doute)"
        )
        self._public.setChecked(True)
        boite.addWidget(self._public)
        self._dedie = QRadioButton("Un schéma dédié, au nom de votre choix :")
        boite.addWidget(self._dedie)
        self._schema = QLineEdit()
        self._schema.setPlaceholderText("ex. facturation")
        self._schema.setEnabled(False)
        self._schema.textEdited.connect(lambda _: setattr(self, "_schema_modifie", True))
        self._dedie.toggled.connect(self._schema.setEnabled)
        boite.addWidget(self._schema)
        _fiche_repliee(boite, "schema_public", "Pourquoi ce choix compte depuis PostgreSQL 15")

        boite.addWidget(texte_carte("Droits du rôle sur cette base :", secondaire=True))
        self._droits = SafeComboBox()
        self._droits.addItem(
            "Propriétaire — crée ses tables, possède la base (logiciel métier)",
            "proprietaire")
        self._droits.addItem(
            "Lecture et écriture — se sert des tables, sans en créer ni en supprimer",
            "ecriture")
        self._droits.addItem(
            "Lecture seule — consulte, ne modifie rien", "lecture")
        boite.addWidget(self._droits)
        boite.addWidget(texte_carte(
            "Hors « propriétaire », la base reste au compte d'administration : "
            "c'est lui qui devra créer les tables (le rôle les verra, y compris "
            "celles créées plus tard).",
            secondaire=True,
        ))

        self._createrole = QCheckBox(
            "Autoriser ce rôle à créer d'autres rôles (CREATEROLE)"
        )
        self._createrole.setToolTip(
            "Pour un logiciel qui crée lui-même les comptes de ses utilisateurs. "
            "Depuis PostgreSQL 16, il ne gère que les rôles qu'il a créés ; "
            "avant, CREATEROLE est un pouvoir plus large."
        )
        boite.addWidget(self._createrole)

        self._reserver = QCheckBox(
            "Fermer cette base aux autres rôles du serveur (REVOKE … FROM PUBLIC)"
        )
        boite.addWidget(self._reserver)

        boite.addWidget(texte_carte(
            "Extensions à installer (seulement si l'application les demande) :",
            secondaire=True,
        ))
        colonnes = QHBoxLayout()
        gauche, droite = QVBoxLayout(), QVBoxLayout()
        self._extensions: list[tuple[QCheckBox, str]] = []
        for index, ext in enumerate(fiches.EXTENSIONS):
            case = QCheckBox(ext.nom)
            case.setToolTip(ext.resume)
            (gauche if index % 2 == 0 else droite).addWidget(case)
            self._extensions.append((case, ext.nom))
        colonnes.addLayout(gauche)
        colonnes.addLayout(droite)
        boite.addLayout(colonnes)
        _fiche_repliee(boite, "extensions_de_confiance", "Pourquoi seulement celles-là")

        self._erreur = _label_erreur(boite)
        boite.addStretch(1)
        _terminer_dialogue(exterieur, self._valider, self.reject)

    def _suggerer(self, texte: str):
        """La base et le rôle suivent le nom de l'application, tant qu'on ne
        les a pas touchés soi-même."""
        if not self._schema_modifie:
            self._schema.setText(texte)
        if not self._base_modifiee:
            self._base.setText(texte)
        if not self._role_modifie:
            self._role.setText(texte)

    def _valider(self):
        base, role = self._base.text().strip(), self._role.text().strip()
        erreur = postgres_admin.valider_nom_objet(base)
        if erreur:
            erreur = f"Nom de base : {erreur}"
        if not erreur:
            erreur = postgres_admin.valider_nom_objet(role)
            if erreur:
                erreur = f"Nom du rôle : {erreur}"
        if not erreur:
            erreur = motif_nom_pris(base, self._bases, "La base")
        if not erreur:
            erreur = motif_nom_pris(role, self._roles, "Le rôle")
        if not erreur and self._dedie.isChecked():
            schema = self._schema.text().strip()
            erreur = postgres_admin.valider_nom_objet(schema)
            if erreur:
                erreur = f"Nom du schéma : {erreur}"
            elif schema == "public":
                erreur = "« public » n'est pas un nom de schéma dédié : c'est l'autre choix."
        if not erreur:
            erreur = _verifier_mot_de_passe(self._mdp, self._mdp2)
        if erreur:
            self._erreur.setText(erreur)
            self._erreur.setVisible(True)
            return
        self.accept()

    def valeurs(self) -> dict:
        return {
            "base": self._base.text().strip(),
            "role": self._role.text().strip(),
            "mot_de_passe": self._mdp.text(),
            "schema": self._schema.text().strip() if self._dedie.isChecked() else "",
            "createrole": self._createrole.isChecked(),
            "droits": str(self._droits.currentData() or "proprietaire"),
            "reserver": self._reserver.isChecked(),
            "extensions": tuple(nom for case, nom in self._extensions if case.isChecked()),
        }


class _CompteLectureDialog(QDialog):
    """Un second rôle qui lit la base sans pouvoir rien y casser."""

    def __init__(self, parent, bases: list[str], roles: list[str],
                 proprietaires: dict[str, str], base_defaut: str):
        super().__init__(parent)
        self.setWindowTitle("Ajouter un compte en lecture seule")
        self.setModal(True)
        self._roles = roles
        self._proprietaires = proprietaires

        boite, exterieur = _dialogue_defilant(self, 620)
        boite.addWidget(texte_carte(
            "Pour un outil de rapport, un tableau de bord, une extraction "
            "comptable : le compte voit les tables, ne les modifie pas, et ne "
            "peut pas les supprimer.",
            secondaire=True,
        ))
        _fiche_repliee(boite, "privileges_par_defaut",
                       "Le GRANT qui oublie les tables de demain")

        form = QFormLayout()
        self._base = SafeComboBox()
        for base in bases:
            self._base.addItem(base, base)
        index = self._base.findData(base_defaut)
        if index >= 0:
            self._base.setCurrentIndex(index)
        self._base.currentIndexChanged.connect(self._maj_proprietaire)
        form.addRow("Base :", self._base)

        self._schema = QLineEdit("public")
        form.addRow("Schéma :", self._schema)

        self._role = QLineEdit()
        self._role.setPlaceholderText("ex. facturation_lecture")
        form.addRow("Rôle à créer :", self._role)

        self._mdp, self._mdp2 = _champ_mot_de_passe(form)

        self._proprietaire = SafeComboBox()
        for role in roles:
            self._proprietaire.addItem(role, role)
        form.addRow("Rôle qui crée les tables :", self._proprietaire)
        boite.addLayout(form)

        boite.addWidget(texte_carte(
            "« Rôle qui crée les tables » est le propriétaire de l'application, "
            "pas le compte de lecture : c'est lui qu'il faut nommer pour que les "
            "tables créées plus tard soient visibles elles aussi.",
            secondaire=True,
        ))
        self._maj_proprietaire()

        self._erreur = _label_erreur(boite)
        boite.addStretch(1)
        _terminer_dialogue(exterieur, self._valider, self.reject)

    def _maj_proprietaire(self):
        """Propose le propriétaire réel de la base sélectionnée."""
        attendu = self._proprietaires.get(str(self._base.currentData() or ""), "")
        index = self._proprietaire.findData(attendu)
        if index >= 0:
            self._proprietaire.setCurrentIndex(index)

    def _valider(self):
        role = self._role.text().strip()
        erreur = postgres_admin.valider_nom_objet(role)
        if erreur:
            erreur = f"Nom du rôle : {erreur}"
        if not erreur:
            erreur = postgres_admin.valider_nom_objet(self._schema.text().strip())
            if erreur:
                erreur = f"Nom du schéma : {erreur}"
        if not erreur:
            erreur = motif_nom_pris(role, self._roles, "Le rôle")
        if not erreur:
            erreur = _verifier_mot_de_passe(self._mdp, self._mdp2)
        if erreur:
            self._erreur.setText(erreur)
            self._erreur.setVisible(True)
            return
        self.accept()

    def valeurs(self) -> dict:
        return {
            "base": str(self._base.currentData() or ""),
            "schema": self._schema.text().strip(),
            "role": self._role.text().strip(),
            "mot_de_passe": self._mdp.text(),
            "proprietaire": str(self._proprietaire.currentData() or ""),
        }


class _BilanPreparationDialog(QDialog):
    """Ce qu'il reste à faire une fois la base prête, et où le noter.

    Un `show_error` aurait suffi à afficher le texte ; ce dialogue existe pour
    la case à cocher, qui est la seule chose que l'appli puisse retenir du mot
    de passe qui vient d'être créé.
    """

    def __init__(self, parent, texte: str, proposer_compte: bool, motif_compte: str):
        super().__init__(parent)
        self.setWindowTitle("Base prête")
        self.setModal(True)
        boite, exterieur = _dialogue_defilant(self, 620)

        bloc = BlocFiche(texte)
        boite.addWidget(bloc)   # parenter AVANT d'afficher
        bloc.setVisible(True)

        self._declarer = QCheckBox("Déclarer ce compte pour les sauvegardes")
        self._declarer.setChecked(proposer_compte)
        self._declarer.setEnabled(proposer_compte)
        boite.addWidget(self._declarer)
        if motif_compte:
            boite.addWidget(texte_carte(motif_compte, secondaire=True))
        boite.addStretch(1)

        _terminer_dialogue(exterieur, self.accept, self.reject,
                          libelle="Terminer", annulable=False)

    def declarer_le_compte(self) -> bool:
        return self._declarer.isChecked() and self._declarer.isEnabled()


# ============================================================================
#                    GESTES UNITAIRES (brique 64)
# ============================================================================
class _CreerSchemaDialog(QDialog):
    """`CREATE SCHEMA … AUTHORIZATION …` dans la base sélectionnée."""

    def __init__(self, parent, base: str, roles: list[str], defaut: str):
        super().__init__(parent)
        self.setWindowTitle(f"Créer un schéma dans « {base} »")
        self.setModal(True)
        boite, exterieur = _dialogue_defilant(self, 580)

        boite.addWidget(texte_carte(
            f"Le schéma sera créé DANS la base « {base} », et nulle part "
            "ailleurs : une base est un univers isolé.",
            secondaire=True,
        ))
        _fiche_repliee(boite, "base_vs_schema", "Base ou schéma ?")

        form = QFormLayout()
        self._nom = QLineEdit()
        self._nom.setPlaceholderText("minuscules, chiffres et « _ »")
        form.addRow("Nom du schéma :", self._nom)
        self._proprietaire = SafeComboBox()
        for role in roles:
            self._proprietaire.addItem(role, role)
        index = self._proprietaire.findData(defaut)
        if index >= 0:
            self._proprietaire.setCurrentIndex(index)
        form.addRow("Propriétaire :", self._proprietaire)
        boite.addLayout(form)

        boite.addWidget(texte_carte(
            "Sans propriétaire explicite, le schéma appartiendrait au compte "
            "d'administration, et l'application ne pourrait rien y créer.",
            secondaire=True,
        ))

        self._erreur = _label_erreur(boite)
        boite.addStretch(1)
        _terminer_dialogue(exterieur, self._valider, self.reject)

    def _valider(self):
        erreur = postgres_admin.valider_nom_objet(self._nom.text().strip())
        if erreur:
            self._erreur.setText(erreur)
            self._erreur.setVisible(True)
            return
        self.accept()

    def valeurs(self) -> tuple[str, str]:
        return self._nom.text().strip(), str(self._proprietaire.currentData() or "")


class _DroitsSchemaDialog(QDialog):
    """Les quatre niveaux de droits d'un rôle sur un schéma."""

    _NIVEAUX = (
        ("proprietaire", "Propriétaire du schéma — il en fait ce qu'il veut "
                         "(ALTER SCHEMA … OWNER TO)"),
        ("creation", "Peut y créer ses propres tables (GRANT USAGE, CREATE) — "
                     "ce qu'attend un logiciel métier au premier démarrage"),
        ("ecriture", "Lit et modifie les tables existantes, sans en créer"),
        ("lecture", "Lit seulement"),
    )

    def __init__(self, parent, base: str, schemas: list[str], roles: list[str],
                 proprietaires: dict[str, str]):
        super().__init__(parent)
        self.setWindowTitle(f"Droits sur un schéma de « {base} »")
        self.setModal(True)
        self._proprietaires = proprietaires

        boite, exterieur = _dialogue_defilant(self, 620)
        boite.addWidget(texte_carte(
            f"Ces droits portent sur un schéma de la base « {base} ».",
            secondaire=True,
        ))

        form = QFormLayout()
        self._schema = SafeComboBox()
        for schema in schemas:
            self._schema.addItem(schema, schema)
        form.addRow("Schéma :", self._schema)
        self._role = SafeComboBox()
        for role in roles:
            self._role.addItem(role, role)
        form.addRow("Rôle :", self._role)
        boite.addLayout(form)

        self._boutons: list[tuple[str, QRadioButton]] = []
        for niveau, libelle in self._NIVEAUX:
            bouton = QRadioButton(libelle)
            boite.addWidget(bouton)
            self._boutons.append((niveau, bouton))
        self._boutons[1][1].setChecked(True)   # « creation » : le cas courant

        _fiche_repliee(boite, "privileges_par_defaut",
                       "Pourquoi les deux derniers niveaux ajoutent deux ordres")
        boite.addWidget(texte_carte(
            "Pour « lit » et « lit et modifie », l'appli ajoute les privilèges "
            "par défaut, sans lesquels le rôle ne verrait pas les tables créées "
            "après aujourd'hui.",
            secondaire=True,
        ))
        boite.addStretch(1)
        _terminer_dialogue(exterieur, self.accept, self.reject)

    def valeurs(self) -> tuple[str, str, str, str]:
        """(schéma, rôle, niveau, propriétaire du schéma).

        Le propriétaire n'est pas demandé : il est LU sur le serveur. C'est le
        rôle qui créera les futures tables, et le faire saisir serait offrir de
        se tromper sur le seul paramètre que personne ne comprend du premier
        coup (fiche `privileges_par_defaut`).
        """
        schema = str(self._schema.currentData() or "")
        niveau = next(n for n, bouton in self._boutons if bouton.isChecked())
        proprietaire = ""
        if niveau in ("lecture", "ecriture"):
            proprietaire = self._proprietaires.get(schema, "")
        return schema, str(self._role.currentData() or ""), niveau, proprietaire


class _MotDePasseDialog(QDialog):
    """`ALTER ROLE … PASSWORD`. Les superutilisateurs ne sont pas dans la liste."""

    def __init__(self, parent, roles: list[str], role_connexion: str):
        super().__init__(parent)
        self.setWindowTitle("Changer le mot de passe d'un rôle")
        self.setModal(True)
        self._role_connexion = role_connexion

        boite, exterieur = _dialogue_defilant(self, 600)
        _fiche_repliee(boite, "mot_de_passe_role", "Ce que ça coupe, et ce que ça ne coupe pas")

        form = QFormLayout()
        self._role = SafeComboBox()
        for role in roles:
            self._role.addItem(role, role)
        self._role.currentIndexChanged.connect(self._maj_avertissement)
        form.addRow("Rôle :", self._role)
        self._mdp, self._mdp2 = _champ_mot_de_passe(form, "Nouveau mot de passe :")
        boite.addLayout(form)

        self._avert = texte_carte("", secondaire=True)
        self._avert.setStyleSheet(f"color:{COLORS['warning']}; border:none;")
        self._avert.setVisible(False)
        boite.addWidget(self._avert)
        boite.addWidget(texte_carte(
            "Les rôles superutilisateurs ne sont pas proposés : leur mot de "
            "passe vit aussi dans le .env du compose (voir la fiche).",
            secondaire=True,
        ))
        self._maj_avertissement()

        self._erreur = _label_erreur(boite)
        boite.addStretch(1)
        _terminer_dialogue(exterieur, self._valider, self.reject)

    def _maj_avertissement(self):
        vise_la_connexion = str(self._role.currentData() or "") == self._role_connexion
        self._avert.setVisible(bool(self._role_connexion) and vise_la_connexion)
        if vise_la_connexion:
            self._avert.setText(
                "C'est le rôle avec lequel cette page est connectée : après le "
                "changement, il faudra mettre à jour le compte déclaré (page "
                "Sauvegardes) et le mot de passe mémorisé, sinon la prochaine connexion échouera."
            )

    def _valider(self):
        erreur = _verifier_mot_de_passe(self._mdp, self._mdp2)
        if not erreur and not str(self._role.currentData() or ""):
            erreur = "Aucun rôle sélectionné."
        if erreur:
            self._erreur.setText(erreur)
            self._erreur.setVisible(True)
            return
        self.accept()

    def valeurs(self) -> tuple[str, str]:
        return str(self._role.currentData() or ""), self._mdp.text()


class _ExtensionDialog(QDialog):
    """`CREATE EXTENSION` dans la base sélectionnée, depuis la liste blanche."""

    def __init__(self, parent, base: str, deja: list[str]):
        super().__init__(parent)
        self.setWindowTitle(f"Installer une extension dans « {base} »")
        self.setModal(True)
        boite, exterieur = _dialogue_defilant(self, 660)
        boite.addWidget(texte_carte(
            f"L'extension sera installée dans la base « {base} » uniquement.",
            secondaire=True,
        ))

        self._boutons: list[tuple[str, QRadioButton]] = []
        premier = True
        for ext in fiches.EXTENSIONS:
            installee = ext.nom in deja
            bouton = QRadioButton(
                f"{ext.nom} — {ext.resume}" + (" [déjà installée]" if installee else "")
            )
            bouton.setEnabled(not installee)
            if not installee and premier:
                bouton.setChecked(True)
                premier = False
            boite.addWidget(bouton)
            self._boutons.append((ext.nom, bouton))

        _fiche_repliee(boite, "extensions_de_confiance", "Pourquoi cette liste s'arrête là")
        boite.addStretch(1)
        _terminer_dialogue(exterieur, self.accept, self.reject)

    def valeurs(self) -> str:
        for nom, bouton in self._boutons:
            if bouton.isChecked() and bouton.isEnabled():
                return nom
        return ""


# ============================================================================
#                                 LA PAGE
# ============================================================================
class PostgresPage(QWidget):
    """Page « Postgres » : lecture, entretien, et les trois écritures de base."""

    def __init__(self, services):
        super().__init__()
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        self._vault = getattr(services, "vault", None)

        self._comptes: list = []
        self._sources: list = []
        self._pw_cache: dict[str, str] = {}
        self._connecte = False
        self._busy = False
        # Toute lecture distante est rattachée à la cible qui l'a lancée.
        # Changer de conteneur/compte invalide les retours encore en vol.
        self._generation_cible = 0
        self._generation_base = 0
        self._bases: list[list[str]] = []
        self._roles: list[list[str]] = []
        self._activite: list[list[str]] = []
        # Contenu de la base sélectionnée : gardé, et pas seulement affiché, pour
        # que les gestes de la brique 64 proposent des schémas et des extensions
        # réels plutôt que de les faire saisir.
        self._schemas: list[list[str]] = []
        self._extensions_base: list[list[str]] = []
        self._settings = QSettings("GestionnaireServeur", "GestionnaireServeur")
        # Boutons dont le SQL part par un SCRIPT sur l'entrée standard : ce sont
        # eux, et eux seuls, qu'un compte à mot de passe saisi rend impossibles
        # (stdin ne peut pas porter les deux). Une liste plutôt qu'un index dans
        # `_btns_creer` : l'ordre des boutons n'a pas à être une donnée.
        self._btns_script: list[QPushButton] = []
        # Conteneur demandé par la fiche d'une application (`set_params`), à
        # appliquer aussi quand la liste des conteneurs arrive après coup.
        self._conteneur_demande = ""

        self._build()
        self._ssh.state_changed.connect(self._on_ssh_state)

    # ------------------------------------------------------------ montage
    def _build(self):
        # TOUTE la page défile (sélecteur et sous-onglets compris) : avec un
        # sélecteur fixe en haut et un défilement par sous-onglet, la carte de
        # connexion était comprimée jusqu'à couper son bouton sur un petit écran.
        enveloppe = QVBoxLayout(self)
        enveloppe.setContentsMargins(0, 0, 0, 0)
        zone = ZoneDefilante()
        enveloppe.addWidget(zone)
        exterieur = zone.nouveau_contenu(marges=(20, 8, 20, 16), espacement=10)

        exterieur.addWidget(self._build_selecteur())

        # Rappel de la base ciblée : Entretien et une partie de Créer agissent
        # « sur la base sélectionnée dans le volet Bases » (voir _on_base_
        # selectionnee), qui vit maintenant dans un AUTRE onglet (Explorer).
        # Sans ce rappel, la sélection devient invisible depuis là où elle
        # sert — un widget par onglet, `texte_carte` ne peut vivre qu'à un
        # seul endroit à la fois.
        self._chip_base_ciblee = texte_carte("")
        self._chip_base_ciblee_2 = texte_carte("")

        titres_onglets = ["Explorer", "Entretenir", "Provisionner"]
        self._tabs = DynamicTabWidget()
        self._tabs.addTab(self._colonne_onglet(
            self._build_apercu(), self._build_bases(), self._build_activite(),
        ), titres_onglets[0])
        self._tabs.addTab(self._colonne_onglet(
            self._chip_base_ciblee, self._build_entretien(),
        ), titres_onglets[1])
        self._tabs.addTab(self._colonne_onglet(
            self._chip_base_ciblee_2, self._build_preparer(), self._build_plus_loin(),
        ), titres_onglets[2])

        # Barre d'onglets native masquée au profit d'un SegmentedSwitch, avec
        # repli en QComboBox sous une largeur étroite : même motif qu'AppsPage
        # (brique 38) un niveau au-dessus, pour la même raison.
        self._onglets_switch = SegmentedSwitch(titres_onglets)
        self._onglets_combo = SafeComboBox()
        self._onglets_combo.addItems(titres_onglets)
        self._tabs.tabBar().hide()
        self._onglets_switch.changed.connect(self._tabs.setCurrentIndex)
        self._onglets_combo.activated.connect(self._tabs.setCurrentIndex)
        self._tabs.currentChanged.connect(self._onglets_switch.set_index)
        self._tabs.currentChanged.connect(self._onglets_combo.setCurrentIndex)
        exterieur.addWidget(self._onglets_switch, 0, Qt.AlignLeft)
        exterieur.addWidget(self._onglets_combo)
        exterieur.addWidget(self._tabs, 1)
        self._appliquer_navigation_compacte()

        self._maj_chip_base_ciblee()
        self._set_actions_enabled(False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._appliquer_navigation_compacte()

    def _appliquer_navigation_compacte(self):
        if not hasattr(self, "_onglets_combo"):
            return
        compacte = self.width() < 680
        self._onglets_switch.setVisible(not compacte)
        self._onglets_combo.setVisible(compacte)

    @staticmethod
    def _colonne_onglet(*widgets) -> QWidget:
        """Le contenu d'un sous-onglet : une simple colonne, sans défilement propre
        (c'est la page entière qui défile)."""
        contenu = QWidget()
        corps = QVBoxLayout(contenu)
        corps.setContentsMargins(0, 0, 0, 0)
        corps.setSpacing(10)
        for widget in widgets:
            corps.addWidget(widget)
        corps.addStretch(1)
        return contenu

    def _maj_chip_base_ciblee(self):
        base = self._base_selectionnee()
        texte = (
            f"Base ciblée : « {base} »" if base else
            "Aucune base sélectionnée — choisis-en une dans Explorer → Bases."
        )
        self._chip_base_ciblee.setText(texte)
        self._chip_base_ciblee_2.setText(texte)

    def _build_selecteur(self) -> QWidget:
        cadre = carte()
        boite = cadre.layout()

        explication = texte_carte(
            "Choisissez le conteneur et le compte, puis « Se connecter ». Rien ne "
            "s'exécute tant que vous n'avez pas cliqué : changer un sélecteur "
            "n'envoie aucune commande au serveur.",
            secondaire=True,
        )
        boite.addWidget(explication)

        ligne_widget = QWidget()
        ligne = FlowLayout(ligne_widget, marge=0, espacement=8)
        ligne.addWidget(texte_carte("Conteneur Postgres :"))
        self._combo_conteneur = SafeComboBox()
        self._combo_conteneur.setEditable(True)
        self._combo_conteneur.setMinimumWidth(220)
        self._combo_conteneur.currentTextChanged.connect(self._on_cible_changee)
        ligne.addWidget(self._combo_conteneur)

        ligne.addWidget(texte_carte("Compte :"))
        self._combo_compte = SafeComboBox()
        self._combo_compte.setMinimumWidth(200)
        ligne.addWidget(self._combo_compte)

        self._chip_compte = texte_carte("", secondaire=True)
        ligne.addWidget(self._chip_compte)
        self._combo_compte.currentIndexChanged.connect(self._maj_chip_compte)
        self._combo_compte.currentIndexChanged.connect(self._on_cible_changee)

        self._btn_connecter = QPushButton("Se connecter / actualiser")
        apply_button_style_to_widget(self._btn_connecter, "primary")
        self._btn_connecter.clicked.connect(self._connecter)
        ligne.addWidget(self._btn_connecter)
        boite.addWidget(ligne_widget)

        self._etat = texte_carte("Non connecté.", secondaire=True)
        boite.addWidget(self._etat)
        return cadre

    def _build_apercu(self) -> QWidget:
        self._volet_apercu = CarteRepliable("Vue d'ensemble", deplie=True)
        self._tuiles: dict[str, QLabel] = {}
        req = fiches.REQUETES["apercu"]
        for index, colonne in enumerate(req.colonnes):
            ligne = QHBoxLayout()
            libelle = texte_carte(colonne + " :", secondaire=True)
            libelle.setMinimumWidth(140)
            ligne.addWidget(libelle)
            valeur = texte_carte("—")
            valeur.setStyleSheet(
                f"color:{COLORS['text_primary']}; font-weight:700; border:none;"
            )
            self._tuiles[str(index)] = valeur
            ligne.addWidget(valeur)
            ligne.addStretch(1)
            self._volet_apercu.ajouter_layout(ligne)
        self._ajouter_fiche(self._volet_apercu, "cache_hit", "Comprendre le ratio de cache")
        self._ajouter_fiche(self._volet_apercu, "connexions", "Comprendre les connexions")
        return self._volet_apercu

    def _build_bases(self) -> QWidget:
        self._volet_bases = CarteRepliable("Bases")
        self._arbre_bases = self._faire_arbre(fiches.REQUETES["bases"].colonnes)
        self._arbre_bases.itemSelectionChanged.connect(self._on_base_selectionnee)
        self._volet_bases.ajouter(self._arbre_bases)
        self._ajouter_fiche(self._volet_bases, "taille_bases", "Ce que mesure la taille")

        self._detail = texte_carte("Sélectionne une base pour voir son contenu.", secondaire=True)
        self._volet_bases.ajouter(self._detail)

        self._arbre_schemas = self._faire_arbre(fiches.REQUETES["schemas"].colonnes)
        self._volet_bases.ajouter(texte_carte("Schémas", secondaire=True))
        self._volet_bases.ajouter(self._arbre_schemas)
        self._ajouter_fiche(self._volet_bases, "base_vs_schema", "Base ou schéma ?")

        self._arbre_tables = self._faire_arbre(fiches.REQUETES["tables"].colonnes)
        self._volet_bases.ajouter(texte_carte("15 plus grosses tables", secondaire=True))
        self._volet_bases.ajouter(self._arbre_tables)
        self._ajouter_fiche(self._volet_bases, "vacuum", "À quoi servent les lignes mortes")

        self._arbre_extensions = self._faire_arbre(fiches.REQUETES["extensions"].colonnes)
        self._volet_bases.ajouter(texte_carte("Extensions", secondaire=True))
        self._volet_bases.ajouter(self._arbre_extensions)
        self._ajouter_fiche(self._volet_bases, "extensions", "Ce qu'est une extension")
        return self._volet_bases

    def _build_activite(self) -> QWidget:
        self._volet_activite = CarteRepliable("Activité")
        self._resume_activite = texte_carte("—", secondaire=True)
        self._volet_activite.ajouter(self._resume_activite)

        self._arbre_activite = self._faire_arbre(fiches.REQUETES["activite"].colonnes)
        self._arbre_activite.itemSelectionChanged.connect(self._maj_bouton_interrompre)
        self._volet_activite.ajouter(self._arbre_activite)

        ligne = QHBoxLayout()
        self._btn_interrompre = QPushButton("Interrompre cette session")
        apply_button_style_to_widget(self._btn_interrompre, "danger")
        self._btn_interrompre.setEnabled(False)
        self._btn_interrompre.clicked.connect(self._interrompre)
        ligne.addWidget(self._btn_interrompre)
        self._motif_interrompre = texte_carte("", secondaire=True)
        ligne.addWidget(self._motif_interrompre)
        ligne.addStretch(1)
        self._volet_activite.ajouter_layout(ligne)
        self._ajouter_fiche(self._volet_activite, "connexions",
                            "Pourquoi « idle in transaction » compte")
        return self._volet_activite

    def _build_entretien(self) -> QWidget:
        self._volet_entretien = CarteRepliable("Entretien")
        self._volet_entretien.ajouter(texte_carte(
            "Ces gestes portent sur la base sélectionnée dans le volet « Bases ».",
            secondaire=True,
        ))
        self._btns_entretien: list[QPushButton] = []
        for requete_id in ("analyze", "vacuum", "reindex"):
            req = fiches.REQUETES[requete_id]
            ligne = QHBoxLayout()
            bouton = QPushButton(req.libelle)
            apply_button_style_to_widget(bouton, "secondary")
            bouton.clicked.connect(lambda _=False, r=requete_id: self._entretien(r))
            ligne.addWidget(bouton)
            self._btns_entretien.append(bouton)
            bloc = BlocFiche(fiches.texte_fiche(req.fiche_id))
            ligne.addWidget(bouton_fiche(bloc))
            ligne.addStretch(1)
            self._volet_entretien.ajouter_layout(ligne)
            self._volet_entretien.ajouter(bloc)

        self._duree_entretien = texte_carte("", secondaire=True)
        self._volet_entretien.ajouter(self._duree_entretien)

        # Le refus le plus important de la page : dit, pas seulement absent.
        absent = BlocFiche(fiches.texte_fiche("vacuum_full"))
        self._volet_entretien.ajouter(absent)   # parenter AVANT d'afficher
        absent.setVisible(True)
        return self._volet_entretien

    def _ligne_geste(self, volet: CarteRepliable, libelle: str, action, fiche_id: str,
                     liste: list, *, script: bool = False,
                     style: str = "secondary") -> QPushButton:
        """Une ligne « bouton + ? » et sa fiche, dans un volet.

        `script=True` inscrit le bouton parmi ceux qui écrivent par l'entrée
        standard (voir `_btns_script`). Un bouton sans fiche est un bug — c'est
        la règle de la brique 21, et `fiche_id` est donc obligatoire.
        """
        ligne = QHBoxLayout()
        bouton = QPushButton(libelle)
        apply_button_style_to_widget(bouton, style)
        bouton.clicked.connect(lambda _=False, a=action: a())
        ligne.addWidget(bouton)
        liste.append(bouton)
        if script:
            self._btns_script.append(bouton)
        bloc = BlocFiche(fiches.texte_fiche(fiche_id))
        ligne.addWidget(bouton_fiche(bloc, libelle))
        ligne.addStretch(1)
        volet.ajouter_layout(ligne)
        volet.ajouter(bloc)
        return bouton

    def _build_preparer(self) -> QWidget:
        """Volet « Préparer une application » (brique 64).

        Déplié par défaut, contrairement aux autres : c'est le geste pour lequel
        on ouvre cette page quand on installe un logiciel métier, et le laisser
        replié revenait à le cacher — c'est ce qui poussait à installer un
        gestionnaire de base pour une seule initialisation.
        """
        self._volet_preparer = CarteRepliable("Préparer une application", deplie=True)
        self._volet_preparer.ajouter(texte_carte(
            "Initialiser une base AVANT de lancer un logiciel métier : le rôle, "
            "la base dont il est propriétaire, l'endroit où poser ses tables et "
            "les extensions, en une fois. Le script complet s'affiche avant "
            "d'être exécuté, et rien n'est jamais supprimé.",
            secondaire=True,
        ))
        self._btns_preparer: list[QPushButton] = []
        self._ligne_geste(
            self._volet_preparer, "Préparer une base pour une application…",
            self._preparer_base, "preparer_base", self._btns_preparer,
            script=True, style="primary",
        )
        self._ligne_geste(
            self._volet_preparer, "Ajouter un compte en lecture seule…",
            self._compte_lecture, "privileges_par_defaut", self._btns_preparer,
            script=True,
        )
        self._volet_preparer.ajouter(self._build_creer())
        return self._volet_preparer

    def _build_creer(self) -> QWidget:
        """Options avancées de « Préparer » : les mêmes gestes, un par un.

        Fusionné dans le volet « Préparer une application » (et non plus une
        section à part) : les deux répondaient au même besoin — préparer une
        base pour une appli — et une nouvelle personne ne savait pas laquelle
        ouvrir. Repliée par défaut, pour la même raison que « Préparer » est
        dépliée : le formulaire du dessus couvre le cas courant, ceci est le
        recours pour une étape isolée ou un cas qu'il ne couvre pas.
        """
        self._volet_creer = CarteRepliable("Options avancées (gestes un par un)")
        self._volet_creer.ajouter(texte_carte(
            "Ce que l'assistant ci-dessus fait en une fois, geste par geste : "
            "utile pour une seule étape isolée (changer un mot de passe, "
            "ajouter juste un schéma), ou un cas que le formulaire ne couvre pas.",
            secondaire=True,
        ))
        self._btns_creer: list[QPushButton] = []
        self._btns_base: list[QPushButton] = []
        for libelle, action, fiche_id, script in (
            ("Créer une base…", self._creer_base, "base_vs_schema", False),
            ("Créer un rôle applicatif…", self._creer_role,
             "roles_moindre_privilege", True),
            ("Donner des droits sur une base…", self._donner_droits,
             "roles_moindre_privilege", False),
            ("Changer le mot de passe d'un rôle…", self._changer_mot_de_passe,
             "mot_de_passe_role", True),
        ):
            self._ligne_geste(self._volet_creer, libelle, action, fiche_id,
                              self._btns_creer, script=script)

        # Les trois suivants vivent DANS une base : ils attendent une sélection
        # dans le volet « Bases », comme les gestes d'entretien.
        self._volet_creer.ajouter(texte_carte(
            "Dans la base sélectionnée dans le volet « Bases » :", secondaire=True))
        for libelle, action, fiche_id in (
            ("Créer un schéma…", self._creer_schema, "base_vs_schema"),
            ("Donner des droits sur un schéma…", self._droits_schema, "schema_public"),
            ("Installer une extension…", self._installer_extension,
             "extensions_de_confiance"),
        ):
            self._ligne_geste(self._volet_creer, libelle, action, fiche_id,
                              self._btns_base, script=True)

        self._avert_creer = texte_carte("", secondaire=True)
        self._avert_creer.setStyleSheet(f"color:{COLORS['warning']}; border:none;")
        self._avert_creer.setVisible(False)
        self._volet_creer.ajouter(self._avert_creer)
        return self._volet_creer

    def _build_plus_loin(self) -> QWidget:
        cadre = carte("Pour aller plus loin")
        boite = cadre.layout()
        bloc = BlocFiche(fiches.texte_fiche("pourquoi_pas_ici"))
        # Parenter AVANT d'afficher : un BlocFiche naît sans parent et masqué ;
        # le rendre visible avant son ajout au layout en fait une fenêtre de
        # premier niveau, qui « flashe » à l'écran le temps du reparentage.
        boite.addWidget(bloc)
        bloc.setVisible(True)

        boite.addWidget(texte_carte("Ce que cette page ne fait pas :", secondaire=True))
        for libelle, motif, _fiche_id in fiches.REFUS:
            boite.addWidget(texte_carte(f"• {libelle} — {motif}", secondaire=True))
        return cadre

    # ---------------------------------------------------------- petits outils
    def _faire_arbre(self, colonnes) -> QTreeWidget:
        arbre = QTreeWidget()
        arbre.setColumnCount(len(colonnes))
        arbre.setHeaderLabels(list(colonnes))
        arbre.setStyleSheet(get_table_style())
        arbre.setRootIsDecorated(False)
        arbre.setSelectionMode(QAbstractItemView.SingleSelection)
        arbre.setMinimumHeight(120)
        arbre.header().setSectionResizeMode(0, QHeaderView.Stretch)
        return arbre

    def _ajouter_fiche(self, volet: CarteRepliable, fiche_id: str, libelle: str):
        """Ajoute au volet une ligne « libellé + bouton ? » et sa fiche."""
        bloc = BlocFiche(fiches.texte_fiche(fiche_id))
        ligne = QHBoxLayout()
        ligne.addWidget(texte_carte(libelle, secondaire=True))
        ligne.addWidget(bouton_fiche(bloc, libelle))
        ligne.addStretch(1)
        volet.ajouter_layout(ligne)
        volet.ajouter(bloc)

    @staticmethod
    def _remplir(arbre: QTreeWidget, lignes: list[list[str]]):
        arbre.clear()
        for ligne in lignes:
            item = QTreeWidgetItem(arbre)
            for index, valeur in enumerate(ligne[: arbre.columnCount()]):
                item.setText(index, valeur if valeur else "—")

    def _evenement(self, titre: str, niveau: str, detail: str = ""):
        evenement = getattr(self._services, "evenement", None)
        if evenement is not None:
            evenement("postgres", titre, niveau, detail)

    def _script_indisponible(self) -> str:
        """Motif pour lequel les gestes « script » sont impossibles, ou "".

        Le verdict se lit sur le COMPTE déclaré, jamais sur `_identifiants()` :
        cette méthode est appelée à chaque changement de sélection dans l'arbre
        des bases, et `_identifiants()` peut ouvrir un dialogue de saisie — il
        surgirait alors tout seul sur un simple clic de liste.
        """
        compte = pg_accounts.trouver(self._comptes, self._compte_id())
        if compte is not None and compte.requiert_mdp and not compte.mdp_env:
            return (
                "Les gestes qui écrivent par script (préparer une application, "
                "créer un rôle ou un schéma, donner des droits sur un schéma, "
                "changer un mot de passe, installer une extension) sont "
                "indisponibles avec ce compte : son mot de passe occupe déjà "
                "l'entrée standard, par laquelle le SQL doit passer pour rester "
                "hors du journal. Utilisez un compte sans mot de passe ou en "
                "mode $VAR."
            )
        return ""

    def _set_actions_enabled(self, actif: bool):
        base_ok = bool(self._base_selectionnee())
        for bouton in getattr(self, "_btns_entretien", []):
            bouton.setEnabled(actif and base_ok)
        for bouton in getattr(self, "_btns_base", []):
            bouton.setEnabled(actif and base_ok)
        for bouton in getattr(self, "_btns_creer", []):
            bouton.setEnabled(actif)
        for bouton in getattr(self, "_btns_preparer", []):
            bouton.setEnabled(actif)

        motif = self._script_indisponible() if actif else ""
        self._avert_creer.setVisible(bool(motif))
        if motif:
            self._avert_creer.setText(motif)
            for bouton in self._btns_script:
                bouton.setEnabled(False)

    # ------------------------------------------------- sélecteurs et comptes
    def _recharger_comptes(self):
        self._comptes = pg_accounts.charger(pg_accounts.pg_accounts_json_path(self._config))
        try:
            self._sources = backup_sources.charger_pour_config(self._config, self._comptes)
        except Exception:  # noqa: BLE001 — un registre absent ne doit rien casser
            self._sources = []

        memorise = str(self._settings.value("postgres/compte", "") or "")
        self._combo_compte.blockSignals(True)
        self._combo_compte.clear()
        self._combo_compte.addItem("(défaut du conteneur)", "")
        for compte in self._comptes:
            self._combo_compte.addItem(compte.libelle or compte.id, compte.id)
        index = self._combo_compte.findData(memorise)
        self._combo_compte.setCurrentIndex(index if index >= 0 else 0)
        self._combo_compte.blockSignals(False)
        self._maj_chip_compte()

    def _maj_chip_compte(self):
        """Chip 🔑 / $VAR, comme sur la page Sauvegardes."""
        compte = pg_accounts.trouver(self._comptes, self._compte_id())
        if compte is None:
            self._chip_compte.setText("")
        elif compte.mdp_env:
            self._chip_compte.setText(f"🔑 ${compte.mdp_env}")
        elif compte.requiert_mdp:
            self._chip_compte.setText("🔑 mémorisé/saisi")
        else:
            self._chip_compte.setText("sans mot de passe")

    def _compte_id(self) -> str:
        return str(self._combo_compte.currentData() or "")

    def _conteneur(self) -> str:
        return self._combo_conteneur.currentText().strip()

    def _identifiants(self):
        """(user, mot de passe, base de connexion, variable d'env), ou None si annulé.

        Même ordre que la page Sauvegardes : sans mot de passe → `mdp_env` →
        cache mémoire → coffre → saisie. Le secret n'est jamais écrit ici.
        """
        account_id = self._compte_id()
        if not account_id:
            return ("", "", "postgres", "")
        compte = pg_accounts.trouver(self._comptes, account_id)
        if compte is None:
            return ("", "", "postgres", "")
        base = compte.base_connexion or "postgres"
        if not compte.requiert_mdp:
            return (compte.user, "", base, "")
        if compte.mdp_env:
            return (compte.user, "", base, compte.mdp_env)
        if account_id in self._pw_cache:
            return (compte.user, self._pw_cache[account_id], base, "")
        if self._vault is not None and self._vault.is_unlocked():
            secret = self._vault.get_secret(pg_accounts.vault_key(account_id))
            if secret:
                self._pw_cache[account_id] = secret
                return (compte.user, secret, base, "")
        from PySide6.QtWidgets import QInputDialog

        mdp, ok = QInputDialog.getText(
            self,
            "Mot de passe Postgres",
            f"Mot de passe du rôle « {compte.user} » :",
            QLineEdit.Password,
        )
        if not ok:
            return None
        self._pw_cache[account_id] = mdp
        return (compte.user, mdp, base, "")

    # --------------------------------------------------------- cycle de vie
    def recharger_donnees_locales(self):
        """Relit les données du profil gardées en mémoire (état du serveur
        relu à la connexion, 14/12/2026) : sinon le prochain enregistrement
        de cette page réécrirait l'ancienne version. Aucune lecture réseau."""
        self._recharger_comptes()

    def showEvent(self, event):
        super().showEvent(event)
        self._recharger_comptes()
        if not self._combo_conteneur.count() and self._ssh.is_connected():
            self._charger_conteneurs()

    def set_params(self, conteneur: str = "", **_ignore):
        """Présélectionne un conteneur choisi ailleurs (fiche d'une application).

        Ne lance RIEN (§Sélecteur) : si la cible change, la connexion en cours
        est invalidée comme pour un choix à la main, et l'utilisateur clique
        « Se connecter ». Si c'est déjà la cible, rien ne bouge.
        """
        nom = (conteneur or "").strip()
        if not nom:
            return
        self._conteneur_demande = nom
        self._selectionner_conteneur(nom)

    def _selectionner_conteneur(self, nom: str):
        index = self._combo_conteneur.findData(nom)
        if index < 0:
            index = self._combo_conteneur.findText(nom)
        if index >= 0:
            self._combo_conteneur.setCurrentIndex(index)
        elif self._combo_conteneur.currentText() != nom:
            self._combo_conteneur.setEditText(nom)

    def refresh(self):
        """F5 : relit ce qui est affiché, mais seulement si on s'est connecté.

        Une page d'administration ne lance rien toute seule (§Sélecteur) : tant
        que l'utilisateur n'a pas cliqué « Se connecter », F5 ne fait rien.
        """
        if self._connecte and not self._busy:
            self._connecter()

    def _on_ssh_state(self, state: str):
        if state == "connecté" and not self._combo_conteneur.count():
            self._charger_conteneurs()
        elif state != "connecté":
            # Même règle que le mot de passe sudo : un secret saisi n'a pas à
            # survivre à la session — ni, surtout, à un changement de profil,
            # où le même identifiant de compte peut désigner un autre serveur.
            self._pw_cache.clear()
            self._conteneur_demande = ""
            self._invalider_cible("Serveur déconnecté.")

    def _charger_conteneurs(self):
        generation = self._generation_cible
        self._ssh.run_async(
            CMD_DOCKER_PS,
            lambda result, g=generation: self._on_docker_ps(result, g),
        )

    def _on_docker_ps(self, result, generation=None):
        if generation is not None and generation != self._generation_cible:
            return
        # Une demande venue d'une fiche d'application passe avant le dernier
        # conteneur mémorisé : c'est le choix le plus récent de l'utilisateur.
        memorise = self._conteneur_demande or str(
            self._settings.value("postgres/conteneur", "") or ""
        )
        self._conteneur_demande = ""
        noms = conteneurs_candidats(
            result.stdout if result.exit_code == 0 else "", self._config, self._sources
        )
        self._combo_conteneur.blockSignals(True)
        self._combo_conteneur.clear()
        for nom in noms:
            self._combo_conteneur.addItem(nom, nom)
        if memorise:
            index = self._combo_conteneur.findData(memorise)
            if index >= 0:
                self._combo_conteneur.setCurrentIndex(index)
            else:
                self._combo_conteneur.setEditText(memorise)
        self._combo_conteneur.blockSignals(False)

    def _on_cible_changee(self, *_args):
        self._invalider_cible(
            "Cible modifiée : cliquez sur « Se connecter / actualiser » pour la valider."
        )

    def _invalider_cible(self, message: str):
        """Oublie tout état lu sur l'ancienne combinaison conteneur/compte."""
        self._generation_cible += 1
        self._generation_base += 1
        self._connecte = False
        self._busy = False
        self._btn_connecter.setEnabled(True)
        self._bases = []
        self._roles = []
        self._activite = []
        self._schemas = []
        self._extensions_base = []
        for arbre in (
            self._arbre_bases,
            self._arbre_activite,
            self._arbre_schemas,
            self._arbre_tables,
            self._arbre_extensions,
        ):
            arbre.clear()
        for tuile in self._tuiles.values():
            tuile.setText("—")
        self._set_actions_enabled(False)
        self._maj_chip_base_ciblee()
        self._etat.setText(message)

    def _require_connected(self) -> bool:
        if not self._ssh.is_connected():
            show_error(self, "Pas de connexion",
                       "Connectez-vous au serveur avant d'interroger Postgres.")
            return False
        return True

    # ------------------------------------------------------------- lecture
    def _commande(self, requete_id: str, *, base: str = "", sql: str = ""):
        """Commande prête à lancer pour une requête du catalogue, ou None."""
        identifiants = self._identifiants()
        if identifiants is None:
            return None
        user, mdp, base_connexion, env = identifiants
        req = fiches.REQUETES[requete_id]
        cible = base or (base_connexion if not req.sur_base_selectionnee else "")
        cmd = postgres_admin.build_psql_query_cmd(
            self._conteneur(),
            user,
            sql or req.sql,
            base=cible or base_connexion,
            with_password=bool(mdp) and not env,
            password_env=env,
        )
        return cmd, (mdp + "\n" if mdp and not env else None)

    def _lancer(self, requete_id: str, on_done, *, base: str = "", sql: str = "",
                timeout: int = 60, generation_base: int | None = None) -> bool:
        prepare = self._commande(requete_id, base=base, sql=sql)
        if prepare is None:
            return False
        cmd, stdin = prepare
        generation_cible = self._generation_cible

        def terminer(result):
            if generation_cible != self._generation_cible:
                return
            if generation_base is not None and generation_base != self._generation_base:
                return
            on_done(result)

        self._ssh.run_async(cmd, terminer, timeout=timeout, input_data=stdin)
        return True

    def _connecter(self):
        if not self._require_connected():
            return
        conteneur = self._conteneur()
        if not conteneur:
            show_error(self, "Conteneur manquant",
                       "Choisissez ou saisissez le nom du conteneur Postgres.")
            return
        # Un nouveau cycle de connexion rend caducs tous les retours du cycle
        # précédent, même si la cible n'a pas changé.
        self._generation_cible += 1
        self._generation_base += 1
        self._connecte = False
        self._set_actions_enabled(False)
        self._settings.setValue("postgres/conteneur", conteneur)
        self._settings.setValue("postgres/compte", self._compte_id())
        self._etat.setText("Lecture en cours…")
        self._busy = True
        self._btn_connecter.setEnabled(False)
        if not self._lancer("apercu", self._on_apercu):
            self._busy = False
            self._btn_connecter.setEnabled(True)
            self._etat.setText("Lecture annulée.")

    def _on_apercu(self, result):
        self._busy = False
        self._btn_connecter.setEnabled(True)
        if result.exit_code != 0:
            self._connecte = False
            self._set_actions_enabled(False)
            self._etat.setText("Échec de la connexion au cluster.")
            show_error(self, "Postgres injoignable",
                       result.stderr.strip() or "psql n'a rien renvoyé.")
            self._evenement("Cluster Postgres injoignable", "probleme",
                            f"conteneur {self._conteneur()}")
            return
        lignes = postgres_admin.parse_resultat(result.stdout)
        if lignes:
            for index, valeur in enumerate(lignes[0]):
                tuile = self._tuiles.get(str(index))
                if tuile is not None:
                    tuile.setText(valeur if valeur else "—")
        self._connecte = True
        self._etat.setText(f"Connecté à « {self._conteneur()} ».")
        self._set_actions_enabled(True)
        self._lancer("bases", self._on_bases)
        self._lancer("roles", self._on_roles)
        self._lancer("activite", self._on_activite)

    def _on_bases(self, result):
        self._bases = postgres_admin.parse_resultat(result.stdout) if result.exit_code == 0 else []
        self._remplir(self._arbre_bases, self._bases)
        self._volet_bases.set_titre(f"Bases ({len(self._bases)})")

    def _on_roles(self, result):
        self._roles = postgres_admin.parse_resultat(result.stdout) if result.exit_code == 0 else []

    def _on_activite(self, result):
        self._activite = (
            postgres_admin.parse_resultat(result.stdout) if result.exit_code == 0 else []
        )
        lignes = []
        for ligne in self._activite:
            if len(ligne) < 7:
                continue
            pid, base, role, etat, secondes, genre, requete = ligne[:7]
            marque = "⚠ " if session_suspecte(etat, secondes) else ""
            lignes.append([pid, base, role, marque + etat, duree_lisible(secondes),
                           genre, tronquer_requete(requete)])
        self._remplir(self._arbre_activite, lignes)
        self._resume_activite.setText(resume_verdict(self._activite))
        self._volet_activite.set_titre(f"Activité ({len(lignes)})")
        self._maj_bouton_interrompre()

    # --------------------------------------------------------- volet Bases
    def _base_selectionnee(self) -> str:
        item = self._arbre_bases.currentItem()
        if item is None or not self._arbre_bases.selectedItems():
            return ""
        return item.text(0)

    def _on_base_selectionnee(self):
        self._generation_base += 1
        generation_base = self._generation_base
        base = self._base_selectionnee()
        self._set_actions_enabled(self._connecte)
        self._maj_chip_base_ciblee()
        if not base:
            self._detail.setText("Sélectionne une base pour voir son contenu.")
            return
        self._detail.setText(f"Contenu de « {base} » :")
        # Schémas et extensions sont GARDÉS, pas seulement affichés : les gestes
        # de la brique 64 les proposent au lieu de les faire saisir — dont le
        # propriétaire d'un schéma, seul paramètre vraiment piégeux d'un
        # `ALTER DEFAULT PRIVILEGES`.
        self._lancer(
            "schemas", self._on_schemas, base=base,
            generation_base=generation_base,
        )
        self._lancer("tables", lambda r: self._remplir(
            self._arbre_tables, postgres_admin.parse_resultat(r.stdout)
            if r.exit_code == 0 else []), base=base,
            generation_base=generation_base)
        self._lancer(
            "extensions", self._on_extensions, base=base,
            generation_base=generation_base,
        )

    def _on_schemas(self, result):
        self._schemas = (
            postgres_admin.parse_resultat(result.stdout) if result.exit_code == 0 else []
        )
        self._remplir(self._arbre_schemas, self._schemas)

    def _on_extensions(self, result):
        self._extensions_base = (
            postgres_admin.parse_resultat(result.stdout) if result.exit_code == 0 else []
        )
        self._remplir(self._arbre_extensions, self._extensions_base)

    # ------------------------------------------------------ volet Activité
    def _ligne_activite(self):
        item = self._arbre_activite.currentItem()
        if item is None or not self._arbre_activite.selectedItems():
            return None
        index = self._arbre_activite.indexOfTopLevelItem(item)
        if 0 <= index < len(self._activite):
            return self._activite[index]
        return None

    def _maj_bouton_interrompre(self):
        ligne = self._ligne_activite()
        if ligne is None or len(ligne) < 7:
            self._btn_interrompre.setEnabled(False)
            self._motif_interrompre.setText("")
            return
        possible, motif = peut_interrompre(ligne[5])
        self._btn_interrompre.setEnabled(possible and self._connecte and not self._busy)
        self._motif_interrompre.setText("" if possible else motif)

    def _interrompre(self):
        ligne = self._ligne_activite()
        if ligne is None or not self._require_connected():
            return
        pid, base, role, etat, secondes, _genre, requete = ligne[:7]
        try:
            sql = postgres_admin.remplir_gabarit(
                fiches.REQUETES["terminer_session"].sql, pid=pid
            )
        except ValueError as erreur:
            show_error(self, "Session illisible", str(erreur))
            return
        description = (
            f"Interrompre la session {pid} du rôle « {role} » sur la base "
            f"« {base or '—'} » ({etat}, {duree_lisible(secondes)}).\n\n"
            f"Requête en cours : {tronquer_requete(requete) or '—'}\n\n"
            "La transaction en cours est annulée ; l'application cliente verra "
            "sa connexion coupée et devra se reconnecter."
        )
        if not confirm_action(self, "Interrompre une session", description, sql, danger=True):
            return
        if self._lancer("terminer_session", self._on_interrompue, sql=sql):
            self._evenement(f"Session Postgres {pid} interrompue", "info",
                            f"rôle {role}, base {base or '—'}")

    def _on_interrompue(self, result):
        if result.exit_code != 0:
            show_error(self, "Interruption impossible",
                       result.stderr.strip() or "psql n'a rien renvoyé.")
            return
        self._lancer("activite", self._on_activite)

    # ------------------------------------------------------ volet Entretien
    def _entretien(self, requete_id: str):
        base = self._base_selectionnee()
        if not base or not self._require_connected():
            return
        req = fiches.REQUETES[requete_id]
        try:
            sql = postgres_admin.remplir_gabarit(req.sql, ident=base)
        except ValueError as erreur:
            show_error(self, "Base illisible", str(erreur))
            return
        description = (
            f"Lancer « {req.libelle} » sur la base « {base} ».\n\n"
            + fiches.texte_fiche(req.fiche_id).split("\n\n")[0]
        )
        if not confirm_action(self, req.libelle, description, sql):
            return
        self._duree_entretien.setText(f"{req.libelle} en cours sur « {base} »…")
        debut = time.monotonic()
        self._lancer(
            requete_id,
            lambda r: self._on_entretien(r, req.libelle, base, debut),
            base=base, sql=sql, timeout=TIMEOUT_ENTRETIEN,
        )

    def _on_entretien(self, result, libelle: str, base: str, debut: float):
        duree = time.monotonic() - debut
        if result.exit_code != 0:
            self._duree_entretien.setText(f"{libelle} : échec après {duree:.1f} s.")
            show_error(self, f"{libelle} — échec",
                       result.stderr.strip() or "psql n'a rien renvoyé.")
            self._evenement(f"{libelle} en échec sur la base {base}", "probleme")
            return
        self._duree_entretien.setText(f"{libelle} terminé en {duree:.1f} s sur « {base} ».")
        self._evenement(f"{libelle} terminé sur la base {base}", "reussite",
                        f"durée {duree:.1f} s")
        self._lancer("bases", self._on_bases)

    # --------------------------------------------------------- volet Créer
    def _noms_roles(self) -> list[str]:
        return [ligne[0] for ligne in self._roles if ligne and ligne[0]]

    def _noms_bases(self) -> list[str]:
        return [ligne[0] for ligne in self._bases if ligne and ligne[0]]

    def _creer_base(self):
        if not self._require_connected():
            return
        roles = self._noms_roles()
        if not roles:
            show_error(self, "Rôles inconnus",
                       "La liste des rôles n'a pas pu être lue : reconnectez-vous.")
            return
        identifiants = self._identifiants()
        defaut = identifiants[0] if identifiants else ""
        dialog = _CreerBaseDialog(self, roles, defaut or roles[0])
        if dialog.exec() != QDialog.Accepted:
            return
        nom, proprietaire = dialog.valeurs()
        erreur = postgres_admin.valider_nom_objet(nom)
        if erreur:
            show_error(self, "Nom refusé", erreur)
            return
        sql = postgres_admin.sql_creer_base(nom, proprietaire)
        description = (
            f"Créer la base « {nom} », propriété du rôle « {proprietaire} ».\n\n"
            "Une base par application : c'est ce qui permet de la sauvegarder, "
            "la restaurer et la déplacer sans toucher aux autres."
        )
        if not confirm_action(self, "Créer une base", description, sql):
            return
        self._lancer("apercu", lambda r: self._on_ecriture(r, f"Base {nom} créée"), sql=sql)

    def _creer_role(self):
        if not self._require_connected():
            return
        dialog = _CreerRoleDialog(self)
        if dialog.exec() != QDialog.Accepted:
            return
        nom, mdp, login, createdb = dialog.valeurs()
        try:
            sql = postgres_admin.sql_creer_role(nom, mdp, login=login, createdb=createdb)
        except ValueError as erreur:
            show_error(self, "Nom refusé", str(erreur))
            return
        description = (
            f"Créer le rôle « {nom} ».\n\n"
            "Le mot de passe part par l'entrée standard : il n'apparaît ni dans "
            "la commande, ni dans le journal, ni dans l'historique. Notez-le "
            "maintenant, l'appli ne le mémorise pas."
        )
        # Un seul chemin d'écriture par script pour toute la page (unifié le
        # 29/08/2026) : ce geste avait sa propre copie du montage `run_async`,
        # et c'est elle qui a porté le bug du `docker exec` sans `-i` sans que
        # le filet « rien n'a été exécuté » ne puisse l'attraper. Le SQL est
        # montré masqué — le dialogue reste ouvert le temps qu'on lise, et son
        # bouton « Copier » mettrait sinon le secret au presse-papiers.
        self._executer_script(
            [sql], "Créer un rôle", description,
            f"Rôle Postgres {nom} créé",
            echec=f"Échec de la création du rôle {nom}",
            on_ok=lambda: self._apres_role(nom),
        )

    def _apres_role(self, nom: str):
        show_error(
            self,
            f"Rôle « {nom} » créé",
            "Note son mot de passe : l'appli ne l'a pas mémorisé. S'il doit "
            "servir aux sauvegardes, déclarez un compte correspondant dans la "
            "page Sauvegardes, ou passez par une variable d'environnement du "
            "conteneur ($VAR).",
        )

    def _donner_droits(self):
        if not self._require_connected():
            return
        bases, roles = self._noms_bases(), self._noms_roles()
        if not bases or not roles:
            show_error(self, "Listes incomplètes",
                       "Les bases ou les rôles n'ont pas pu être lus : reconnectez-vous.")
            return
        dialog = _DroitsDialog(self, bases, roles, self._base_selectionnee())
        if dialog.exec() != QDialog.Accepted:
            return
        base, role, proprietaire = dialog.valeurs()
        sql = postgres_admin.sql_donner_droits(base, role, proprietaire)
        description = (
            f"Donner au rôle « {role} » "
            + ("la propriété de" if proprietaire else "les privilèges sur")
            + f" la base « {base} ».\n\n"
            + ("Propriétaire : contrôle total, y compris la suppression."
               if proprietaire else
               "GRANT : le rôle s'en sert sans pouvoir la détruire.")
        )
        if not confirm_action(self, "Donner des droits", description, sql):
            return
        self._lancer("apercu", lambda r: self._on_ecriture(
            r, f"Droits accordés à {role} sur la base {base}"), sql=sql)

    def _on_ecriture(self, result, libelle: str):
        if result.exit_code != 0:
            show_error(self, "Échec", result.stderr.strip() or "psql n'a rien renvoyé.")
            self._evenement(f"Échec : {libelle.lower()}", "probleme")
            return
        self._evenement(libelle, "reussite")
        self._lancer("bases", self._on_bases)
        self._lancer("roles", self._on_roles)

    # ------------------------------------------------ volet Préparer (64)
    def _fabriquer(self, fabrique):
        """Construit une liste d'ordres, ou None si un nom a été refusé.

        La validation vit dans `core.postgres_admin` et LÈVE plutôt que de
        produire un ordre échappé mais absurde : ce qui remonte ici est déjà le
        message français, il n'y a qu'à le montrer.
        """
        try:
            return fabrique()
        except ValueError as erreur:
            show_error(self, "Nom refusé", str(erreur))
            return None

    def _executer_script(self, ordres: list[str], titre: str, description: str,
                         libelle: str, *, base: str = "", on_ok=None,
                         echec: str = ""):
        """Chemin d'écriture commun de la brique 64 : un script sur l'entrée standard.

        Jamais `-c`, et ce n'est pas un choix de style : `CREATE DATABASE` ne
        peut pas s'exécuter dans un bloc de transaction, or `psql -c "a; b"`
        envoie ses ordres en une seule transaction implicite.

        `base` vide = le script part sur la base de connexion du compte ; il
        contient alors son propre `\\c` s'il a besoin d'entrer quelque part.
        """
        if not self._require_connected():
            return
        motif = self._script_indisponible()
        if motif:
            show_error(self, "Geste indisponible avec ce compte", motif)
            return
        script = postgres_admin.assembler_script(ordres)
        # Le script est montré en entier — c'est tout l'intérêt d'une page qui
        # explique — mais avec les mots de passe masqués : le dialogue reste
        # ouvert le temps qu'on lise, et son bouton « Copier » mettrait sinon le
        # secret au presse-papiers.
        if not confirm_action(self, titre, description,
                              postgres_admin.masquer_mot_de_passe(script)):
            return
        identifiants = self._identifiants()
        if identifiants is None:
            return
        user, _mdp, base_connexion, env = identifiants
        cmd = postgres_admin.build_psql_script_cmd(
            self._conteneur(), user, base=base or base_connexion, password_env=env
        )
        generation_cible = self._generation_cible

        def terminer(result):
            if generation_cible == self._generation_cible:
                self._on_script(result, libelle, on_ok, echec)

        self._ssh.run_async(
            cmd, terminer,
            input_data=script + "\n",
        )

    def _on_script(self, result, libelle: str, on_ok=None, echec: str = ""):
        if result.exit_code != 0:
            show_error(self, "Échec", result.stderr.strip() or "psql n'a rien renvoyé.")
            self._evenement(echec or f"Échec : {libelle.lower()}", "probleme")
            return
        # Un code 0 ne suffit pas : `psql -f -` qui n'a rien lu rend 0 lui aussi.
        # Sans ce filet, l'appli annonce une réussite là où rien n'a été écrit —
        # c'est exactement la panne du 29/08/2026.
        if script_sans_effet(result.stdout):
            show_error(
                self, "Rien n'a été exécuté",
                "psql n'a renvoyé aucune étiquette d'ordre : le script n'est pas "
                "arrivé jusqu'à lui, et RIEN n'a été écrit sur le serveur. "
                "L'objet que vous vouliez créer n'existe pas.",
            )
            self._evenement(echec or f"Échec : {libelle.lower()}", "probleme",
                            "le script n'a atteint aucun ordre")
            return
        self._evenement(libelle, "reussite")
        self._lancer("bases", self._on_bases)
        self._lancer("roles", self._on_roles)
        if on_ok is not None:
            on_ok()

    def _preparer_base(self):
        if not self._require_connected():
            return
        if not self._roles:
            show_error(self, "Rôles inconnus",
                       "La liste des rôles n'a pas pu être lue : reconnectez-vous. "
                       "Sans elle, l'assistant ne peut pas vérifier qu'un nom "
                       "n'est pas déjà pris.")
            return
        dialog = _PreparerBaseDialog(self, self._noms_bases(), self._noms_roles())
        if dialog.exec() != QDialog.Accepted:
            return
        valeurs = dialog.valeurs()
        ordres = self._fabriquer(lambda: postgres_admin.script_preparer_base(
            valeurs["base"], valeurs["role"], valeurs["mot_de_passe"],
            schema=valeurs["schema"], extensions=valeurs["extensions"],
            reserver=valeurs["reserver"], droits=valeurs["droits"],
            createrole=valeurs["createrole"],
        ))
        if ordres is None:
            return
        schema = valeurs["schema"] or "public"
        quoi = {
            "proprietaire": "dont il sera propriétaire, et lui ouvrir le schéma",
            "ecriture": "et lui donner la lecture et l'écriture sur le schéma",
            "lecture": "et lui donner la lecture seule sur le schéma",
        }[valeurs["droits"]]
        description = (
            f"Créer le rôle « {valeurs['role']} », la base « {valeurs['base']} » "
            f"{quoi} « {schema} ».\n\n"
            "Le mot de passe part par l'entrée standard : il n'apparaît ni dans "
            "la commande, ni dans le journal, ni dans l'historique.\n\n"
            "Aucune table n'est créée : c'est le logiciel métier qui posera les "
            "siennes au premier démarrage."
        )
        self._executer_script(
            ordres, "Préparer une base", description,
            f"Base Postgres {valeurs['base']} préparée pour une application",
            on_ok=lambda: self._bilan_preparation(valeurs),
        )

    def _bilan_preparation(self, valeurs: dict):
        """Ce qu'il reste à faire, et la seule chose que l'appli puisse retenir."""
        base, role = valeurs["base"], valeurs["role"]
        schema = valeurs["schema"] or "public"
        coffre_ouvert = self._vault is not None and self._vault.is_unlocked()
        texte = (
            f"**La base « {base} » est prête.**\n\n"
            "Paramètres à donner au logiciel métier :\n\n"
            f"- base : `{base}`\n"
            f"- rôle : `{role}`\n"
            f"- schéma : `{schema}`\n"
            "- mot de passe : celui que vous venez de saisir — l'appli ne le "
            "réaffichera jamais.\n\n"
            "**Depuis où s'y connecter :**\n\n"
            "- une application qui tourne dans un conteneur du même réseau "
            f"Docker vise l'hôte `{self._conteneur()}`, port `5432` ;\n"
            "- un poste extérieur passe par le tunnel SSH du parcours "
            "PostgreSQL (page **Installation & guides**), et non par un port "
            "5432 ouvert sur la box.\n\n"
            "**À ne pas oublier :** déclarer cette base dans **Sauvegardes → "
            "Mes applications**. Tant qu'elle n'y est pas, elle n'est sauvegardée par "
            "rien."
        )
        motif = (
            "Le compte sera ajouté à la page Sauvegardes, et son mot de passe "
            "mémorisé (chiffré sur ce PC)."
            if coffre_ouvert else
            "Le verrou de l'application est fermé : le compte sera déclaré, mais son mot de "
            "passe devra être saisi à la première utilisation."
        )
        dialog = _BilanPreparationDialog(self, texte, True, motif)
        dialog.exec()
        if dialog.declarer_le_compte():
            self._declarer_compte(base, role, valeurs["mot_de_passe"])

    def _declarer_compte(self, base: str, role: str, mot_de_passe: str):
        """Ajoute le rôle créé au registre des comptes, secret dans le coffre.

        Séparation habituelle du projet : le NOM du rôle va dans
        `pg_accounts.json`, le mot de passe UNIQUEMENT dans le coffre. Coffre
        verrouillé : on déclare quand même le compte — il sera demandé à la
        première utilisation — plutôt que d'écrire le secret ailleurs.
        """
        chemin = pg_accounts.pg_accounts_json_path(self._config)
        comptes = pg_accounts.charger(chemin)
        libelle = f"{base} ({role})"
        identifiant = pg_accounts.slug_depuis(libelle, [c.id for c in comptes])
        comptes.append(pg_accounts.PgAccount(
            id=identifiant, libelle=libelle, user=role,
            requiert_mdp=True, base_connexion=base,
        ))
        erreurs = pg_accounts.valider(comptes)
        if erreurs:
            show_error(self, "Compte non déclaré", "\n".join(erreurs))
            return
        pg_accounts.enregistrer(chemin, comptes)
        au_coffre = self._vault is not None and self._vault.is_unlocked()
        if au_coffre:
            self._vault.set_secret(pg_accounts.vault_key(identifiant), mot_de_passe)
        self._recharger_comptes()
        self._evenement(
            f"Compte Postgres « {libelle} » déclaré pour les sauvegardes", "info",
            "mot de passe mémorisé" if au_coffre
            else "mot de passe non mémorisé (verrou de l'application fermé)",
        )
        show_error(
            self, "Compte déclaré",
            f"Le compte « {libelle} » apparaît maintenant dans le sélecteur de "
            "cette page et dans la page Sauvegardes."
            + ("" if au_coffre else " Son mot de passe n'a pas été mémorisé : "
               "le coffre était verrouillé."),
        )

    def _compte_lecture(self):
        if not self._require_connected():
            return
        bases, roles = self._noms_bases(), self._noms_roles()
        if not bases or not roles:
            show_error(self, "Listes incomplètes",
                       "Les bases ou les rôles n'ont pas pu être lus : reconnectez-vous.")
            return
        proprietaires = {ligne[0]: proprietaire_de(ligne[0], self._bases)
                         for ligne in self._bases if ligne}
        dialog = _CompteLectureDialog(self, bases, roles, proprietaires,
                                      self._base_selectionnee() or bases[0])
        if dialog.exec() != QDialog.Accepted:
            return
        valeurs = dialog.valeurs()
        ordres = self._fabriquer(lambda: postgres_admin.script_compte_lecture(
            valeurs["base"], valeurs["schema"], valeurs["role"],
            valeurs["mot_de_passe"], valeurs["proprietaire"],
        ))
        if ordres is None:
            return
        description = (
            f"Créer le rôle « {valeurs['role']} » et lui donner la LECTURE du "
            f"schéma « {valeurs['schema']} » de la base « {valeurs['base']} ».\n\n"
            "Il ne pourra ni modifier ni supprimer quoi que ce soit.\n\n"
            f"Les privilèges par défaut sont posés au nom de "
            f"« {valeurs['proprietaire']} » : sans eux, ce compte ne verrait pas "
            "les tables créées après aujourd'hui."
        )
        self._executer_script(
            ordres, "Ajouter un compte en lecture seule", description,
            f"Compte de lecture {valeurs['role']} créé sur la base {valeurs['base']}",
        )

    # -------------------------------------------- gestes unitaires (64)
    def _creer_schema(self):
        base = self._base_selectionnee()
        if not base or not self._require_connected():
            return
        roles = self._noms_roles()
        if not roles:
            show_error(self, "Rôles inconnus",
                       "La liste des rôles n'a pas pu être lue : reconnectez-vous.")
            return
        dialog = _CreerSchemaDialog(self, base, roles, proprietaire_de(base, self._bases))
        if dialog.exec() != QDialog.Accepted:
            return
        nom, proprietaire = dialog.valeurs()
        ordres = self._fabriquer(
            lambda: [postgres_admin.sql_creer_schema(nom, proprietaire)]
        )
        if ordres is None:
            return
        description = (
            f"Créer le schéma « {nom} » dans la base « {base} », propriété du "
            f"rôle « {proprietaire} ».\n\n"
            "Un schéma range les tables d'une même application ; il ne remplace "
            "pas une base, qui isole des applications entre elles."
        )
        self._executer_script(
            ordres, "Créer un schéma", description,
            f"Schéma {nom} créé dans la base {base}",
            base=base, on_ok=self._on_base_selectionnee,
        )

    def _droits_schema(self):
        base = self._base_selectionnee()
        if not base or not self._require_connected():
            return
        schemas = [ligne[0] for ligne in self._schemas if ligne and ligne[0]]
        roles = self._noms_roles()
        if not schemas or not roles:
            show_error(self, "Listes incomplètes",
                       "Les schémas de cette base ou les rôles n'ont pas encore "
                       "été lus : resélectionnez la base et laissez la lecture finir.")
            return
        proprietaires = {ligne[0]: proprietaire_de(ligne[0], self._schemas)
                         for ligne in self._schemas if ligne}
        dialog = _DroitsSchemaDialog(self, base, schemas, roles, proprietaires)
        if dialog.exec() != QDialog.Accepted:
            return
        schema, role, niveau, proprietaire = dialog.valeurs()
        ordres = self._fabriquer(lambda: postgres_admin.ordres_droits_schema(
            schema, role, niveau, proprietaire
        ))
        if ordres is None:
            return
        description = (
            f"Donner au rôle « {role} » le niveau « {niveau} » sur le schéma "
            f"« {schema} » de la base « {base} »."
            + ("\n\nLes deux derniers ordres sont les privilèges par défaut : "
               f"ils valent pour les tables que « {proprietaire} » créera "
               "plus tard." if proprietaire else "")
        )
        self._executer_script(
            ordres, "Droits sur un schéma", description,
            f"Droits « {niveau} » accordés à {role} sur le schéma {schema} "
            f"de la base {base}",
            base=base, on_ok=self._on_base_selectionnee,
        )

    def _changer_mot_de_passe(self):
        if not self._require_connected():
            return
        roles = roles_modifiables(self._roles)
        if not roles:
            show_error(self, "Aucun rôle modifiable",
                       "Aucun rôle non superutilisateur n'a été lu sur ce "
                       "cluster. Le mot de passe d'un superutilisateur ne se "
                       "change pas depuis cette page (voir la fiche).")
            return
        compte = pg_accounts.trouver(self._comptes, self._compte_id())
        dialog = _MotDePasseDialog(self, roles, compte.user if compte else "")
        if dialog.exec() != QDialog.Accepted:
            return
        role, mot_de_passe = dialog.valeurs()
        # Deuxième barrière, après la liste : le refus ne doit pas dépendre du
        # seul remplissage d'un combo.
        motif = motif_refus_mot_de_passe(role, self._roles)
        if motif:
            show_error(self, "Rôle refusé", motif)
            return
        ordres = self._fabriquer(
            lambda: [postgres_admin.sql_changer_mot_de_passe(role, mot_de_passe)]
        )
        if ordres is None:
            return
        description = (
            f"Remplacer le mot de passe du rôle « {role} ».\n\n"
            "Les connexions déjà ouvertes ne sont pas coupées : l'application "
            "continuera de fonctionner jusqu'à sa prochaine reconnexion, où "
            "elle échouera si sa configuration n'a pas été mise à jour."
        )
        self._executer_script(ordres, "Changer un mot de passe", description,
                              f"Mot de passe du rôle Postgres {role} changé")

    def _installer_extension(self):
        base = self._base_selectionnee()
        if not base or not self._require_connected():
            return
        deja = [ligne[0] for ligne in self._extensions_base if ligne and ligne[0]]
        dialog = _ExtensionDialog(self, base, deja)
        if dialog.exec() != QDialog.Accepted:
            return
        nom = dialog.valeurs()
        if not nom:
            show_error(self, "Rien à installer",
                       "Toutes les extensions proposées sont déjà présentes "
                       "dans cette base.")
            return
        ordres = self._fabriquer(lambda: [postgres_admin.sql_installer_extension(nom)])
        if ordres is None:
            return
        resume = getattr(fiches.extension(nom), "resume", "")
        description = (
            f"Installer l'extension « {nom} » dans la base « {base} », et dans "
            "elle seule : une extension ne se partage pas entre bases.\n\n"
            + resume
        )
        self._executer_script(
            ordres, "Installer une extension", description,
            f"Extension {nom} installée dans la base {base}",
            base=base, on_ok=self._on_base_selectionnee,
        )


def get_page():
    from ui.main_window import PageDef

    return PageDef("postgres", "Postgres", 62, PostgresPage)
