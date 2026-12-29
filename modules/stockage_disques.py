"""modules/stockage_disques.py — onglet « Disques » de la page Stockage (brique 77).

Montée dans l'onglet Disques de la page Stockage (`modules/stockage.py`) depuis
le 26/11/2026 ; avant, en tête de l'onglet Stockage du tableau de bord.
Ce n'est pas une page (pas de `get_page()`) : une section, qui reçoit du tableau
de bord ce qu'il lit déjà (montages liés, volumes, conteneurs) pour dire QUI
utilise chaque disque, et lit elle-même le reste (`lsblk`, `/etc/fstab`, `df`,
racine de Docker) — sans sudo, donc sans aucun dialogue au rafraîchissement.

Une carte par disque, classée par rôle (voir `core.montages`) :
  * système et sauvegarde : lecture seule (la sauvegarde renvoie vers sa page) ;
  * vierge : « Formater… » (ext4, en clair ou chiffré) ;
  * données : verdict en une phrase + les gestes qui y répondent — monter,
    démonter, rendre permanent, corriger ou retirer une ligne de fstab, explorer,
    formater ; déverrouiller / verrouiller s'il est chiffré ;
  * sauvegarde : « Formater… » aussi (26/11/2026), avec la saisie du nom.

Formatage (décision de Yannis du 26/11/2026) : un simple avertissement pour un
disque vierge ou de données, la saisie du nom en plus pour le disque attendu
comme disque de sauvegarde. Jamais le disque système, jamais un disque monté,
ouvert ou encore déclaré au démarrage (`montages.garde_formatage`, garde
rejouée sur le serveur). Chiffrement au choix, en clair par défaut.

Chaque geste montre sa commande (`confirm_action`) ; l'écriture de fstab montre
le DIFF et l'anatomie de la ligne, et passe par le moteur de l'éditeur de
fichier (brique 70). Une série de commandes demande le mot de passe sudo AVANT
de commencer (`amorcer_sudo`) et s'arrête à la première erreur, en la disant.

Toute la logique vit dans `core/montages.py` (testée) ; ici, l'affichage et
l'enchaînement.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import posixpath
import unicodedata
from types import SimpleNamespace

import html

import shiboken6
from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from common_styles import (
    COLORS,
    MONO_FAMILY,
    PAD_V,
    apply_button_style_to_widget,
    apply_title_style_to_label,
)
from core import chemins_serveur, mediatheque, montages, smart
from custom_widgets import SafeComboBox
from core.backup_storage import destination_sauvegarde, noms_disque_sauvegarde
from core.edition_fichier import (
    ErreurEdition,
    analyser_ecriture,
    analyser_lecture,
    build_ecriture_cmd,
    build_lecture_cmd,
    empreinte,
    resume_diff,
    resume_ecriture,
)
from modules.disque import (
    build_findmnt_root_cmd,
    build_luksuuid_cmd,
    human_size,
    parse_findmnt_source,
    parse_lsblk,
    system_disk_name,
)
from ui.champ_emplacement import demander_emplacement
from ui.helpers import (
    CamembertDisque,
    CarteRepliable,
    FlowLayout,
    amorcer_sudo,
    carte,
    confirm_action,
    preparer_sudo,
    show_error,
    texte_carte,
)

_FSTAB = "/etc/fstab"
# Largeur de la section à partir de laquelle chaque carte montre son camembert
# (un 13 pouces en 1280 px l'affiche ; en dessous, le texte seul suffit).
_LARGEUR_CAMEMBERT = 900


def _taille_fr(octets) -> str:
    """Taille lisible à virgule française : « 46,5 Go »."""
    return human_size(octets)  # déjà à la virgule (core/tailles.py)
_SOURCE_HISTORIQUE = "dashboard"

_COULEURS_NIVEAU = {
    "ok": "success",
    "warning": "warning",
    "danger": "danger",
    "info": "text_secondary",
}

_TEXTE_COMPRENDRE = (
    "Un disque n'est utilisable qu'une fois <b>monté</b> : rattaché à un dossier, "
    "son <i>point de montage</i> (par exemple /mnt/donnees). Tout ce qu'on écrit "
    "dans ce dossier va alors sur ce disque.<br><br>"
    "Monter ne vaut que <b>jusqu'au prochain redémarrage</b>. Pour que le disque "
    "revienne tout seul, il faut le <b>déclarer</b> dans /etc/fstab, la liste des "
    "montages du démarrage.<br><br>"
    "Premier piège : un disque monté à la main et jamais déclaré. Après un "
    "redémarrage, le dossier existe toujours, mais vide — et les applications y "
    "écrivent quand même, sur le disque système, qui se remplit sans rien dire.<br>"
    "Second piège : une déclaration fragile. Un disque désigné par /dev/sdc peut "
    "changer de nom d'un démarrage à l'autre (on utilise son UUID, qui ne change "
    "jamais), et une ligne sans <b>nofail</b> bloque le démarrage si le disque "
    "manque — sur un serveur distant, cela veut dire plus d'accès SSH.<br><br>"
    "L'appli fait ces gestes avec vous : chaque commande est montrée avant d'être "
    "lancée, et fstab est toujours sauvegardé (copie .bak) et vérifié avant d'être "
    "remplacé."
)


@dataclass
class _Etape:
    libelle: str
    cmd: str
    resume: str | None = None
    timeout: int = 60
    # Entrée standard destinée AU PROGRAMME (passphrase LUKS), jamais à sudo :
    # `preparer_sudo` la place après le mot de passe sudo. Jamais journalisée.
    entree: str | None = None
    # Appelé avec le résultat dès que CETTE étape a réussi, avant la suivante :
    # ce qui doit être retenu même si une étape plus loin échoue (relecture du
    # 26/11/2026 : l'UUID LUKS d'un disque tout juste chiffré).
    apres: object = None


def _date_du_jour() -> str:
    return datetime.now().strftime("%d/%m/%Y")


# Infobulles des boutons de l'onglet (27/11/2026, demande de Yannis) : ce qui
# se passe, et ce qui n'est PAS touché. Clé = libellé sans « … » final ; les
# libellés variables (« Explorer /mnt/x ») se rattachent par leur début.
AIDES_BOUTONS = {
    "Monter": "Rend le disque accessible dans un dossier choisi, pour cette "
              "session seulement : après un redémarrage, il ne sera pas remonté.",
    "Monter maintenant": "Monte le disque comme le prévoit sa ligne de "
                         "/etc/fstab. Rien n'est écrit.",
    "Rendre permanent": "Ajoute une ligne à /etc/fstab (avec « nofail ») pour "
                        "que le disque soit remonté à chaque démarrage. Vous "
                        "verrez la ligne avant qu'elle soit écrite.",
    "Corriger la ligne": "Réécrit sa ligne de /etc/fstab (UUID stable, "
                         "« nofail ») ; l'original est gardé en copie.",
    "Explorer": "Parcourir les fichiers du disque.",
    "Démonter": "Détache le disque. Ses données restent intactes ; refusé si "
                "une application en marche l'utilise.",
    "Retirer du démarrage": "Met la ligne de /etc/fstab en commentaire (elle "
                            "n'est jamais supprimée) : le disque ne sera plus "
                            "monté au démarrage.",
    "Formater": "EFFACE tout le disque puis le prépare en ext4, en clair ou "
                "chiffré. Refusé pour le disque système ou un disque monté.",
    "Éjecter": "Démonte, referme s'il est chiffré, vide les caches puis coupe "
               "l'alimentation. Rien n'est effacé : rebranché, il revient tel quel.",
    "Déverrouiller": "Ouvre le disque chiffré avec sa phrase secrète, pour "
                     "cette session. Rien n'est effacé.",
    "Verrouiller": "Referme le disque chiffré : son contenu redevient "
                   "illisible. Rien n'est effacé.",
    "Faire attendre Docker": "Au démarrage du serveur, Docker attendra ce "
                             "disque ; s'il manque, Docker ne démarre pas (et "
                             "rien n'écrit dans le dossier vide).",
    "Ne plus faire attendre Docker": "Docker démarrera même si ce disque "
                                     "manque. Rien n'est redémarré maintenant.",
    "Démarrer Docker": "Démarre Docker : les applications réglées pour "
                       "redémarrer seules repartent.",
    "Reprendre la copie": "Relance la copie : seul ce qui manque ou diffère "
                          "est copié. Rien n'est supprimé.",
    "Recopier les différences": "Recopie ce qui a changé depuis la fin de la "
                                "copie (une application a pu écrire). Rien "
                                "n'est supprimé.",
    "Terminer le déplacement": "Vérifie la copie, change le chemin dans les "
                               "compose concernés (copie de sauvegarde gardée) "
                               "puis redémarre les applications.",
    "Terminer le remplacement": "Vérifie la copie puis démonte les deux "
                                "disques ; ensuite, le nouveau est déclaré au "
                                "démarrage à la place de l'ancien.",
    "Déclarer le nouveau disque": "Commente la ligne de l'ancien disque dans "
                                  "/etc/fstab et ajoute celle du nouveau au même "
                                  "endroit, puis relance les applications.",
    "Formater et monter": "EFFACE ce disque vierge, le prépare en ext4 et le "
                          "monte : il devient le disque d'arrivée du transfert.",
    "Lancer la copie": "Arrête les applications qui utilisent les données, puis "
                       "copie en arrière-plan sur le serveur (la copie continue "
                       "si l'appli est fermée). L'original n'est pas touché.",
    "Abandonner": "Arrête là : tout reprend comme avant le transfert, et les "
                  "applications sont relancées. La copie déjà faite n'est pas "
                  "supprimée.",
    "Régler dans Sauvegardes → Où vont les copies": "Ce disque se gère depuis la page "
                                             "Sauvegardes.",
}


def aide_bouton(libelle: str) -> str:
    """Infobulle d'un bouton, d'après son libellé (normalisé), ou ""."""
    # NFKC change « … » en « ... » : on retire les deux formes.
    cle = unicodedata.normalize("NFKC", libelle or "").strip().rstrip(".…").strip()
    if cle in AIDES_BOUTONS:
        return AIDES_BOUTONS[cle]
    # Libellés variables : « Explorer /mnt/films ».
    for debut, aide in AIDES_BOUTONS.items():
        if cle.startswith(debut + " "):
            return aide
    return ""


# Relecture bêta du 21/12/2026 : Docker muet (arrêté…) = utilisateurs inconnus.
MSG_DOCKER_INCONNU = 'Docker ne répond pas (arrêté ?) : les applications et volumes qui utilisent ce disque ne sont pas connus.'


def lectures_disques_actionnables(reponses: dict, racine: str, systeme: str | None) -> bool:
    """Vrai seulement si les deux lectures qui protègent les gestes sont sûres."""
    return bool(
        reponses["racine"].exit_code == 0
        and racine
        and systeme
        and reponses["fstab"].exit_code == 0
    )


class SectionDisques(QWidget):
    """Disques de l'hôte, leurs montages et leur déclaration au démarrage."""

    def __init__(self, services, parent=None, avec_entete: bool = True):
        super().__init__(parent)
        self._services = services
        self._ssh = services.ssh
        self._config = services.config
        # Sans en-tête (titre « Disques » + « Relire les disques ») : onglet
        # Disques de la page Stockage, qui porte déjà le titre et un bouton
        # « Rafraîchir » commun.
        self._avec_entete = avec_entete

        # Dernière lecture complète.
        self._devices = []
        self._extras: dict = {}
        self._systeme: str | None = None
        self._fstab_texte = ""
        self._fstab: list[montages.LigneFstab] = []
        self._crypttab: list | None = None
        self._df: dict = {}
        self._docker_root = ""
        self._docker_inconnu = False   # Docker installé mais muet à la dernière lecture
        # Ce que Docker attend avant de démarrer (`montages.AttenteDocker`) ;
        # None : lecture impossible, le réglage n'est alors pas proposé.
        self._attente = None
        # Déplacement de la médiathèque : dernier état lu de la copie
        # (`mediatheque.Suivi`), et la minuterie qui le relit pendant la copie.
        self._suivi = None
        self._suivi_label = None
        self._minuterie_copie = QTimer(self)
        self._minuterie_copie.setInterval(10_000)
        self._minuterie_copie.timeout.connect(self._lire_suivi_copie)
        # Carte « Transférer des données » : ce que l'utilisateur a choisi
        # (quoi, depuis, vers), gardé d'une relecture des disques à l'autre.
        self._choix_transfert: dict = {}
        self._carte_transfert_widget = None
        self._charge = False
        # Les gestes restent interdits tant que l'identification du disque
        # système ET la lecture de fstab ne sont pas toutes deux certaines.
        self._actions_autorisees = False
        # Lecture en cours : réponses reçues pour la génération courante.
        self._generation = 0
        self._reponses: dict = {}
        self._attendues = 0
        # Contexte fourni par le tableau de bord.
        self._binds = []
        self._volumes = []
        self._conteneurs = []
        self._signature_contexte = None
        # Série de commandes en cours (un seul geste à la fois).
        self._occupe = False
        self._apres_lecture = None
        self._explorateurs = []
        # État physique (S.M.A.R.T.) fourni par le tableau de bord, qui le tient
        # de la partie santé (lecture sudo, seuils, historique) : None tant
        # qu'aucune lecture n'a abouti, `_smart_message` dit alors pourquoi.
        self._smart = None
        self._smart_message = ""
        self._camemberts: list = []
        self._grand_ecran = False

        self._build()
        # Hauteur naturelle, jamais étirée : sous elle, les tableaux de volumes
        # et de montages liés prennent la place restante de l'onglet.
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        self._ssh.state_changed.connect(self._on_ssh_state)

    # ------------------------------------------------------------------ UI
    def _build(self):
        boite = QVBoxLayout(self)
        boite.setContentsMargins(0, 0, 0, 0)
        boite.setSpacing(10)

        entete = QHBoxLayout()
        titre = QLabel("Disques")
        apply_title_style_to_label(titre, "h2")
        titre.setStyleSheet(
            f"color:{COLORS['text_light']}; font-weight:bold; margin-top:8px;"
        )
        entete.addWidget(titre)
        entete.addStretch(1)
        self._rafraichir_btn = QPushButton("Relire les disques")
        apply_button_style_to_widget(self._rafraichir_btn, "reload")
        self._rafraichir_btn.clicked.connect(self.rafraichir)
        entete.addWidget(self._rafraichir_btn)
        if self._avec_entete:
            boite.addLayout(entete)
        else:
            # Construits quand même (d'autres méthodes s'en servent), rattachés
            # et cachés pour ne jamais flotter en fenêtre.
            titre.setParent(self)
            titre.hide()
            self._rafraichir_btn.setParent(self)
            self._rafraichir_btn.hide()

        comprendre = CarteRepliable("Comprendre : monter, démonter, déclarer au démarrage")
        explication = texte_carte(_TEXTE_COMPRENDRE)
        explication.setTextFormat(Qt.RichText)
        comprendre.ajouter(explication)
        boite.addWidget(comprendre)

        self._statut = QLabel("Lecture des disques…")
        self._statut.setWordWrap(True)
        self._statut.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:12px;")
        boite.addWidget(self._statut)

        # État physique, quand il ne se dit pas disque par disque : lecture
        # impossible sans sudo, outil absent, machine virtuelle…
        self._smart_info = QLabel("")
        self._smart_info.setWordWrap(True)
        self._smart_info.setStyleSheet(f"color:{COLORS['text_secondary']}; font-size:12px;")
        boite.addWidget(self._smart_info)
        self._smart_info.setVisible(False)
        # Commande d'installation de smartmontools : AFFICHÉE, jamais exécutée.
        self._smart_install = QLabel(smart.COMMANDE_INSTALLATION)
        self._smart_install.setTextFormat(Qt.PlainText)
        self._smart_install.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._smart_install.setStyleSheet(
            f"color:{COLORS['text_primary']}; background:{COLORS['bg_alt']}; "
            f"font-family:{MONO_FAMILY}; padding:{PAD_V}px;"
        )
        boite.addWidget(self._smart_install)
        self._smart_install.setVisible(False)

        self._cartes = QWidget()
        self._cartes_layout = QVBoxLayout(self._cartes)
        self._cartes_layout.setContentsMargins(0, 0, 0, 0)
        self._cartes_layout.setSpacing(10)
        boite.addWidget(self._cartes)

        # Phrase de prudence S.M.A.R.T., une seule fois sous toutes les cartes.
        self._smart_prudence = QLabel(smart.PHRASE_PRUDENCE)
        self._smart_prudence.setWordWrap(True)
        self._smart_prudence.setStyleSheet(f"color:{COLORS['text_light']}; font-size:12px;")
        boite.addWidget(self._smart_prudence)
        self._smart_prudence.setVisible(False)

    # ------------------------------------------------------ rafraîchissement
    def _on_ssh_state(self, state: str):
        if state == "connecté":
            self.rafraichir()
        else:
            self._generation += 1
            self._charge = False
            self._actions_autorisees = False
            self._occupe = False
            self._vider_cartes()
            self._statut.setText("Non connecté.")
            self._minuterie_copie.stop()
            self._suivi = None
            self.definir_smart(None, "")

    def showEvent(self, event):
        super().showEvent(event)
        self.rafraichir()

    def geste_en_cours(self) -> str:
        """Libellé du geste qu'une fermeture couperait, "" s'il n'y en a pas
        (relecture bêta lot 4, M1) : une série d'étapes sur un disque."""
        return "une opération sur les disques" if self._occupe else ""

    def rafraichir(self):
        """Sept lectures sans sudo ; l'affichage attend qu'elles soient toutes là."""
        if not self._ssh.is_connected():
            return
        self._generation += 1
        generation = self._generation
        self._actions_autorisees = False
        self._reponses = {}
        if self._charge and not self._occupe:
            # Désactive immédiatement les boutons de l'ancien rendu pendant la
            # nouvelle lecture ; aucun clic ne doit partir sur un état périmé.
            self._rendre()
        self._statut.setText("Lecture des disques…")
        lectures = {
            "lsblk": montages.build_lsblk_cmd(),
            "racine": build_findmnt_root_cmd(),
            "fstab": montages.build_fstab_lecture_cmd(),
            "df": montages.build_df_cmd(),
            "docker": montages.build_docker_root_cmd(),
            "crypttab": montages.build_crypttab_lecture_cmd(),
            "attente": montages.build_attente_docker_lecture_cmd(),
        }
        self._attendues = len(lectures)
        for cle, cmd in lectures.items():
            self._ssh.run_async(
                cmd,
                lambda resultat, c=cle, g=generation: self._on_lecture(c, resultat, g),
            )

    def _on_lecture(self, cle: str, resultat, generation: int):
        if generation != self._generation:
            return
        self._reponses[cle] = resultat
        if len(self._reponses) < self._attendues:
            return
        r = self._reponses
        if r["lsblk"].exit_code != 0:
            self._devices = []
            self._extras = {}
            self._systeme = None
            self._fstab_texte = ""
            self._fstab = []
            self._attente = None
            self._charge = False
            self._vider_cartes()
            self._statut.setText("Impossible de lister les disques (voir le journal).")
            return
        self._devices = parse_lsblk(r["lsblk"].stdout)
        self._extras = montages.parse_lsblk_extras(r["lsblk"].stdout)
        racine = parse_findmnt_source(r["racine"].stdout) if r["racine"].exit_code == 0 else ""
        self._systeme = system_disk_name(self._devices, racine) if racine else None
        self._fstab_texte = r["fstab"].stdout if r["fstab"].exit_code == 0 else ""
        self._fstab = montages.parse_fstab(self._fstab_texte)
        self._crypttab = (
            montages.parse_crypttab(r["crypttab"].stdout)
            if r["crypttab"].exit_code == 0 else None
        )
        self._df = montages.parse_df(r["df"].stdout) if r["df"].exit_code == 0 else {}
        self._docker_root = (
            montages.parse_docker_root(r["docker"].stdout)
            if r["docker"].exit_code == 0 else ""
        )
        # Relecture bêta du 21/12/2026 : Docker installé mais qui ne répond pas
        # (arrêté, droits) = utilisateurs du disque INCONNUS, pas « aucun ».
        # 127 : la commande docker n'existe pas, rien ne peut utiliser le disque.
        self._docker_inconnu = r["docker"].exit_code not in (0, 127)
        self._attente = (
            montages.parse_attente_docker(r["attente"].stdout)
            if r["attente"].exit_code == 0 else None
        )
        self._actions_autorisees = lectures_disques_actionnables(
            r, racine, self._systeme
        )
        self._charge = True
        self._rendre()
        if not self._actions_autorisees:
            self._statut.setText(
                "Lecture de sécurité incomplète (disque système ou /etc/fstab inconnu) : "
                "les actions sont désactivées."
            )
        # Une copie de la médiathèque en cours (même lancée lors d'une session
        # précédente) : suivre son avancement.
        if self._deplacement_en_cours():
            if not self._minuterie_copie.isActive():
                self._minuterie_copie.start()
                self._lire_suivi_copie()
        else:
            self._minuterie_copie.stop()
        suite, self._apres_lecture = self._apres_lecture, None
        if suite is not None and self._actions_autorisees:
            suite()

    def definir_contexte(self, binds=None, volumes=None, conteneurs=None):
        """Appelée par le tableau de bord quand ses propres lectures arrivent."""
        if binds is not None:
            self._binds = list(binds)
        if volumes is not None:
            self._volumes = list(volumes)
        if conteneurs is not None:
            self._conteneurs = list(conteneurs)
        # Le tableau de bord relit toutes les 10 s : ne reconstruire les cartes
        # que si ce qui s'y affiche a changé (sinon, un clic en cours de survol
        # tombe sur une carte détruite).
        signature = (
            tuple((b.container, b.source, b.destination) for b in self._binds),
            tuple((v.name, v.mountpoint) for v in self._volumes),
            tuple(sorted(c.name for c in self._conteneurs if c.running)),
        )
        if signature != self._signature_contexte:
            self._signature_contexte = signature
            # Pas pendant un geste : ses dialogues tiennent des références aux
            # cartes, et la relecture finale les reconstruira de toute façon.
            if self._charge and not self._occupe:
                self._rendre()

    # ------------------------------------------------ état physique (SMART)
    def definir_smart(self, etat, message: str = ""):
        """Reçoit la dernière lecture S.M.A.R.T. (`core.smart.EtatSmart`), ou
        None + la raison de son absence. Chaque disque affiche alors son état
        dans SA carte : une seule place pour tout ce qui concerne un disque."""
        self._smart = etat
        self._smart_message = str(message or "")
        self._maj_infos_smart()
        if self._charge and not self._occupe:
            self._rendre()

    def _maj_infos_smart(self):
        etat = self._smart
        texte = self._smart_message
        installer = False
        if etat is not None:
            if etat.outil_absent:
                texte = ("smartmontools n'est pas installé sur ce serveur : l'état "
                         "physique des disques ne peut pas être lu. Pour l'installer, "
                         "tapez dans un terminal du serveur :")
                installer = True
            elif etat.virtualise and not etat.lisibles:
                texte = smart.PHRASE_VM
            elif not etat.disques:
                texte = "Aucun disque n'a répondu à la lecture de l'état physique."
            else:
                texte = ""
        self._smart_info.setText(texte)
        self._smart_info.setVisible(bool(texte))
        self._smart_install.setVisible(installer)
        self._smart_prudence.setVisible(bool(etat is not None and etat.lisibles))

    def _smart_du_disque(self, nom: str):
        if self._smart is None:
            return None
        return next((d for d in self._smart.disques if d.nom == nom), None)

    def _bloc_smart(self, boite, nom: str):
        """Ligne « État physique » du disque + son détail repliable."""
        lu = self._smart_du_disque(nom)
        if lu is None:
            return
        niveau = smart.niveau_disque(lu)
        couleur = COLORS[_COULEURS_NIVEAU.get(niveau, "text_light")]
        texte = (
            f"<span style='color:{couleur};'>&#9679;</span>&nbsp; "
            f"<b>État physique :</b> {html.escape(smart.verdict_disque(lu))}"
        )
        secondaire = smart.ligne_secondaire(lu)
        if secondaire:
            texte += (f"<br><span style='color:{COLORS['text_light']};'>"
                      f"{html.escape(secondaire)}</span>")
        ligne = texte_carte("")
        ligne.setTextFormat(Qt.RichText)
        ligne.setText(texte)
        boite.addWidget(ligne)

        compteurs = smart.compteurs_expliques(lu)
        vie = smart.details_vie(lu)
        if not (compteurs or vie or lu.autotests):
            return
        detail = CarteRepliable("Détail de l'état physique (survolez une ligne)")
        boite.addWidget(detail)
        # Texte brut, une ligne par compteur : l'explication longue en infobulle.
        lignes = [(f"• {libelle} : {valeur} — {explication}", smart.INFOBULLES.get(libelle, ""))
                  for libelle, valeur, explication in [*compteurs, *vie]]
        if lu.autotests:
            lignes.append(("• autotests déjà faits par le disque :", smart.INFOBULLES["autotests"]))
            lignes.extend(("    – " + smart.ligne_autotest(t, lu.heures), smart.INFOBULLES["autotests"])
                          for t in lu.autotests)
        for texte_ligne, bulle in lignes:
            label = texte_carte(texte_ligne, secondaire=True)
            label.setTextFormat(Qt.PlainText)
            if bulle:
                label.setToolTip(bulle)
            detail.ajouter(label)

    # ------------------------------------------------- grand écran / petit
    def resizeEvent(self, event):
        super().resizeEvent(event)
        grand = self.width() >= _LARGEUR_CAMEMBERT
        if grand != self._grand_ecran:
            self._grand_ecran = grand
            for camembert in self._camemberts:
                if shiboken6.isValid(camembert):
                    camembert.setVisible(grand)

    # ------------------------------------------------------------- rendu
    def _vider_cartes(self):
        self._camemberts = []
        while self._cartes_layout.count():
            item = self._cartes_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()

    def _sauvegarde(self) -> set[str]:
        return montages.disques_sauvegarde(self._config, self._devices)

    def _destination(self) -> str:
        try:
            return destination_sauvegarde(self._config).dir
        except Exception:
            return ""

    def _rendre(self):
        self._vider_cartes()
        bandeau = self._carte_docker_arrete()
        if bandeau is not None:
            self._cartes_layout.addWidget(bandeau)
        sauvegarde = self._sauvegarde()
        liste = montages.disques(self._devices)
        compte = {r: 0 for r in montages.LIBELLES_ROLE}
        for disque in liste:
            role = montages.role_disque(
                self._devices, self._extras, disque.name, self._systeme, sauvegarde
            )
            compte[role] += 1
            self._cartes_layout.addWidget(self._carte_disque(disque, role))
        orphelines = montages.lignes_orphelines(self._fstab, self._devices, self._extras)
        if orphelines:
            self._cartes_layout.addWidget(self._carte_orphelines(orphelines))
        # Transférer des données (27/11/2026, choix de Yannis) : une seule carte,
        # en DERNIER — c'est un geste rare, l'état des disques passe avant.
        self._carte_transfert_widget = self._carte_transfert()
        self._cartes_layout.addWidget(self._carte_transfert_widget)
        morceaux = [f"{len(liste)} disque{'s' if len(liste) > 1 else ''}"]
        if compte[montages.ROLE_DONNEES]:
            morceaux.append(f"{compte[montages.ROLE_DONNEES]} de données")
        if compte[montages.ROLE_VIERGE]:
            morceaux.append(f"{compte[montages.ROLE_VIERGE]} vierge(s)")
        if orphelines:
            morceaux.append(f"{len(orphelines)} ligne(s) du démarrage sans disque")
        self._statut.setText(" · ".join(morceaux))

    def _ligne_verdict(self, niveau: str, message: str) -> QLabel:
        couleur = COLORS[_COULEURS_NIVEAU.get(niveau, "text_secondary")]
        label = texte_carte("")
        label.setTextFormat(Qt.RichText)
        label.setText(
            f"<span style='color:{couleur};'>&#9679;</span>&nbsp; {_echapper(message)}"
        )
        return label

    def _bouton(
        self, libelle: str, style: str, action, *, lecture_seule: bool = False
    ) -> QPushButton:
        bouton = QPushButton(libelle)
        apply_button_style_to_widget(bouton, style)
        aide = aide_bouton(libelle)
        if aide:
            bouton.setToolTip(aide)
        bouton.clicked.connect(action)
        if not lecture_seule:
            bouton.setEnabled(self._actions_autorisees)
        return bouton

    def _ligne_remplissage(self, point: str) -> QLabel | None:
        remplissage = self._df.get(point)
        if remplissage is None:
            return None
        return texte_carte(
            f"{point} — {_taille_fr(remplissage.utilise)} utilisés sur "
            f"{_taille_fr(remplissage.taille)} ({remplissage.pourcentage} %), "
            f"{_taille_fr(remplissage.libre)} libres",
            secondaire=True,
        )

    def _carte_disque(self, disque, role: str):
        details = [disque.name, _taille_fr(disque.size)]
        if disque.tran:
            details.append(disque.tran)
        cadre = carte(f"{montages.LIBELLES_ROLE[role]} — {' · '.join(details)}")
        # Camembert à gauche (grand écran seulement), tout le texte à droite :
        # la suite remplit `boite`, la colonne de droite.
        rangee = QWidget()
        cadre.layout().addWidget(rangee)
        disposition = QHBoxLayout(rangee)
        disposition.setContentsMargins(0, 0, 0, 0)
        disposition.setSpacing(18)
        parts = montages.parts_camembert(self._devices, self._df, disque.name)
        if parts:
            camembert = CamembertDisque(parts, _taille_fr)
            disposition.addWidget(camembert, 0, Qt.AlignTop)
            camembert.setVisible(self._grand_ecran)
            self._camemberts.append(camembert)
        colonne = QWidget()
        disposition.addWidget(colonne, 1)
        boite = QVBoxLayout(colonne)
        boite.setContentsMargins(0, 0, 0, 0)
        boite.setSpacing(cadre.layout().spacing())
        self._bloc_smart(boite, disque.name)
        volumes = montages.volumes_du_disque(self._devices, disque.name)

        if role in (montages.ROLE_SYSTEME, montages.ROLE_SAUVEGARDE):
            if role == montages.ROLE_SYSTEME:
                boite.addWidget(texte_carte(
                    "Le disque qui porte le système (« / »). Affiché pour son "
                    "remplissage ; l'appli n'y fait aucun geste.", secondaire=True,
                ))
            else:
                boite.addWidget(texte_carte(
                    "Géré par la page Sauvegardes → Où vont les copies (chiffrement, "
                    "montage, démontage, retour au démarrage).", secondaire=True,
                ))
                # Reviendra-t-il seul après un redémarrage ? (révision du
                # 27/09/2026) — ici seulement l'état ; le geste vit sur SA page.
                etat = montages.etat_demarrage_sauvegarde(
                    self._config, self._devices, self._fstab, self._crypttab, None
                )
                if etat is not None:
                    boite.addWidget(self._ligne_verdict(
                        etat.niveau, "Au démarrage : " + etat.message
                    ))
            montes = [v for v in self._tous_volumes_montes(disque.name)]
            for volume in montes:
                ligne = self._ligne_remplissage(volume.mountpoint)
                if ligne is not None:
                    boite.addWidget(ligne)
            actions_widget = QWidget()
            actions = FlowLayout(actions_widget, marge=0, espacement=8)
            if role == montages.ROLE_SAUVEGARDE and self._services.page_exists("sauvegardes"):
                actions.addWidget(self._bouton(
                    "Régler dans Sauvegardes → Où vont les copies", "secondary",
                    lambda: self._services.open_page("sauvegardes", onglet="destination"),
                    lecture_seule=True,
                ))
            # /boot et /boot/efi : rien à y explorer pour un débutant.
            for volume in (v for v in montes if not v.mountpoint.startswith("/boot")):
                actions.addWidget(self._bouton(
                    f"Explorer {volume.mountpoint}", "secondary",
                    lambda _=False, p=volume.mountpoint: self._explorer(p),
                    lecture_seule=True,
                ))
            # Disque de sauvegarde démonté : il peut être reformaté ici (choix
            # de Yannis du 26/11/2026), avec la saisie de son nom en plus.
            if role == montages.ROLE_SAUVEGARDE and not montes:
                actions.addWidget(self._bouton(
                    "Formater…", "danger",
                    lambda _=False, n=disque.name: self._formater(n, renforce=True),
                ))
            if actions.count():
                boite.addWidget(actions_widget)
            return cadre

        if role == montages.ROLE_VIERGE:
            boite.addWidget(self._ligne_verdict(
                "info",
                "Aucun système de fichiers : ce disque est neuf. Le formater (ext4, "
                "en clair ou chiffré) permet d'y ranger des données.",
            ))
            actions_widget = QWidget()
            actions = FlowLayout(actions_widget, marge=0, espacement=8)
            actions.addWidget(self._bouton(
                "Formater…", "warning",
                lambda _=False, n=disque.name: self._formater(n, renforce=False),
            ))
            self._ajouter_ejecter(boite, disque, actions)
            boite.addWidget(actions_widget)
            return cadre

        # Disque de données chiffré par l'appli : verrouillé ou ouvert.
        if montages.est_donnees_chiffre(self._config, self._devices, disque.name):
            self._bloc_chiffre(boite, disque)
            self._ajouter_ejecter(boite, disque)
            return cadre

        # Disque de données.
        if not volumes:
            boite.addWidget(self._ligne_verdict(
                "info",
                "Aucun système de fichiers reconnu (table de partitions vide, ou "
                "format inconnu) : le formater permet de l'utiliser.",
            ))
        for volume in volumes:
            self._bloc_volume(boite, disque, volume, len(volumes) > 1)
        self._ajouter_formater(boite, disque, renforce=False)
        self._ajouter_ejecter(boite, disque)
        return cadre

    def _tous_volumes_montes(self, nom_disque: str):
        from modules.disque import descendants

        disque = next((d for d in self._devices if d.name == nom_disque), None)
        volumes = [d for d in descendants(self._devices, nom_disque) if d.mountpoint]
        if disque is not None and disque.mountpoint:
            volumes.insert(0, disque)
        return volumes

    def _bloc_volume(self, boite, disque, volume, plusieurs: bool):
        label = (self._extras.get(volume.name) or {}).get("label", "")
        verdict = montages.analyser_volume(volume, self._fstab, label, disque.tran)
        entete = f"{volume.path} · {volume.fstype or '?'}"
        if label:
            entete += f" · étiquette « {label} »"
        if plusieurs or volume.name != disque.name:
            boite.addWidget(texte_carte(entete))
        else:
            boite.addWidget(texte_carte(entete, secondaire=True))
        boite.addWidget(self._ligne_verdict(verdict.niveau, verdict.message))
        for probleme in verdict.problemes:
            boite.addWidget(self._ligne_verdict("warning", probleme))
        if verdict.ligne is not None:
            code = texte_carte(f"Ligne {verdict.ligne.index + 1} de /etc/fstab : "
                               f"{verdict.ligne.brute.strip()}", secondaire=True)
            code.setStyleSheet(code.styleSheet() + " font-family:Consolas,monospace;")
            boite.addWidget(code)
        attente_docker = self._bloc_attente_docker(boite, verdict.ligne)
        if volume.mountpoint:
            ligne = self._ligne_remplissage(volume.mountpoint)
            if ligne is not None:
                boite.addWidget(ligne)
            utilisateurs = self._utilisateurs(volume.mountpoint)
            resume = montages.resume_utilisateurs(utilisateurs)
            if self._docker_inconnu:
                resume = (f"{resume} — " if utilisateurs else "") + MSG_DOCKER_INCONNU
            boite.addWidget(texte_carte(resume, secondaire=True))

        libelles = {
            montages.GESTE_MONTER: ("Monter…", "primary"),
            montages.GESTE_MONTER_FSTAB: ("Monter maintenant", "primary"),
            montages.GESTE_PERMANENT: ("Rendre permanent…", "success"),
            montages.GESTE_CORRIGER: ("Corriger la ligne…", "warning"),
            montages.GESTE_EXPLORER: ("Explorer", "secondary"),
            montages.GESTE_DEMONTER: ("Démonter", "danger"),
            montages.GESTE_DESACTIVER: ("Retirer du démarrage…", "secondary"),
        }
        actions_widget = QWidget()
        actions = FlowLayout(actions_widget, marge=0, espacement=8)
        for geste in verdict.gestes:
            texte, style = libelles[geste]
            actions.addWidget(self._bouton(
                texte, style,
                lambda _=False, g=geste, d=disque, v=volume, vd=verdict:
                    self._geste(g, d, v, vd),
                lecture_seule=geste == montages.GESTE_EXPLORER,
            ))
        if attente_docker is not None:
            actions.addWidget(attente_docker)
        if actions.count():
            boite.addWidget(actions_widget)

    def _remplacable(self, disque, volume, ligne) -> bool:
        """Disque de DONNÉES monté par sa ligne de /etc/fstab : on peut le
        remplacer par un autre, monté ensuite au même endroit."""
        if ligne is None or not volume.mountpoint or self._deplacement_en_cours():
            return False
        if posixpath.normpath(volume.mountpoint) != ligne.point:
            return False
        return montages.role_disque(
            self._devices, self._extras, disque.name, self._systeme, self._sauvegarde()
        ) == montages.ROLE_DONNEES

    def _carte_orphelines(self, orphelines):
        cadre = carte("Lignes du démarrage sans disque")
        boite = cadre.layout()
        boite.addWidget(texte_carte(
            "Ces lignes de /etc/fstab visent un disque que le serveur ne voit pas "
            "(retiré, détaché, ou jamais attaché).", secondaire=True,
        ))
        for ligne in orphelines:
            code = texte_carte(f"Ligne {ligne.index + 1} : {ligne.brute.strip()}")
            code.setStyleSheet(code.styleSheet() + " font-family:Consolas,monospace;")
            boite.addWidget(code)
            if ligne.a_nofail:
                boite.addWidget(self._ligne_verdict(
                    "info", "Porte « nofail » : le démarrage continue sans ce disque."
                ))
            else:
                boite.addWidget(self._ligne_verdict(
                    "danger",
                    "Sans « nofail » : au prochain redémarrage, le serveur attendra "
                    "ce disque puis s'arrêtera en mode de secours — sans accès SSH.",
                ))
            actions_widget = QWidget()
            actions = FlowLayout(actions_widget, marge=0, espacement=8)
            actions.addWidget(self._bouton(
                "Retirer du démarrage…", "warning",
                lambda _=False, l=ligne: self._desactiver(l, None),
            ))
            boite.addWidget(actions_widget)
        return cadre

    def _utilisateurs(self, point: str):
        return montages.utilisateurs_du_montage(
            point, self._binds, self._volumes, self._conteneurs,
            self._docker_root, self._destination(),
        )

    # ------------------------------------------------------------ gestes
    def _geste(self, geste: str, disque, volume, verdict):
        if geste == montages.GESTE_EXPLORER:
            # Disque de données : gestes d'écriture permis (16/11/2026), sauf
            # s'il porte aussi Docker, un volume, des sauvegardes ou un autre
            # disque monté dedans (relecture bêta du 21/12/2026).
            motif = self._motif_lecture_seule(volume.mountpoint)
            if motif:
                QMessageBox.information(
                    self, "Explorer",
                    f"{motif}\n\nL'explorateur s'ouvre en lecture seule : un fichier "
                    "supprimé ou renommé là pourrait abîmer une application ou une "
                    "sauvegarde.")
            self._explorer(volume.mountpoint, ecriture=not motif)
        elif geste == montages.GESTE_MONTER:
            self._monter(disque, volume)
        elif geste == montages.GESTE_MONTER_FSTAB:
            self._monter_fstab(volume, verdict.ligne)
        elif geste == montages.GESTE_DEMONTER:
            self._demonter(volume)
        elif geste == montages.GESTE_PERMANENT:
            self._rendre_permanent(disque, volume)
        elif geste == montages.GESTE_CORRIGER:
            self._corriger(disque, volume, verdict.ligne)
        elif geste == montages.GESTE_DESACTIVER:
            self._desactiver(verdict.ligne, volume)

    def _motif_lecture_seule(self, point: str) -> str:
        """Pourquoi ce disque de données ne s'explore qu'en lecture, ou ""."""
        if not point:
            return ""
        if self._docker_inconnu:
            return MSG_DOCKER_INCONNU
        speciaux = [u.nom for u in self._utilisateurs(point)
                    if u.nom in ("Docker", "Sauvegardes") or u.nom.startswith("volume ")]
        if speciaux:
            return f"Ce disque porte aussi : {', '.join(speciaux)}."
        point = posixpath.normpath(point)
        imbriques = sorted({posixpath.normpath(d.mountpoint) for d in self._devices
                            if d.mountpoint and posixpath.normpath(d.mountpoint) != point
                            and montages.sous(point, d.mountpoint)})
        if imbriques:
            return f"Un autre disque est monté à l'intérieur : {', '.join(imbriques)}."
        return ""

    def _libre(self) -> bool:
        if not self._actions_autorisees:
            QMessageBox.warning(
                self,
                "Disques",
                "Action indisponible : relisez les disques et attendez que le "
                "disque système et /etc/fstab soient identifiés avec certitude.",
            )
            return False
        if self._occupe:
            QMessageBox.information(
                self, "Disques", "Une opération sur les disques est déjà en cours."
            )
            return False
        return True

    def _reserves(self) -> list[str]:
        try:
            stacks = str(self._config.get("stacks_dir") or "")
        except KeyError:
            stacks = ""
        # Le point de montage du disque de sauvegarde (12/12/2026) : un ancien
        # disque de sauvegarde, étiqueté « sauvegardes », se voyait proposer
        # /mnt/sauvegardes comme disque de DONNÉES ; le vrai disque de
        # sauvegarde ne pouvait alors plus s'y monter.
        return [stacks, self._docker_root, noms_disque_sauvegarde(self._config).point]

    def _explorer(self, point: str, ecriture: bool = False):
        """Ouvre l'explorateur sur `point`.

        `ecriture` (disque de DONNÉES seulement, choix de Yannis du 16/11/2026) :
        envoyer, renommer et supprimer un fichier y sont permis, avec un rappel
        des conteneurs qui utilisent l'endroit. Disque système et disque de
        sauvegarde restent en lecture seule. Jamais « Supprimer le stockage »
        (`suppression=False`) : ce serait effacer tout le disque."""
        if not point:
            return
        from modules.applications_v1 import ExplorateurStockage

        explorateur = ExplorateurStockage(
            self._ssh, point, self, services=self._services, suppression=False,
            zone_disque=point if ecriture else "",
        )
        # Une fenêtre fermée est détruite (WA_DeleteOnClose) : son objet Python
        # survit mais n'est plus utilisable, isVisible() lèverait RuntimeError.
        self._explorateurs = [
            e for e in self._explorateurs if shiboken6.isValid(e) and e.isVisible()
        ]
        self._explorateurs.append(explorateur)
        explorateur.show()

    def _proposer_point(self, volume) -> str:
        label = (self._extras.get(volume.name) or {}).get("label", "")
        candidats = []
        if label:
            candidats.append(f"/mnt/{label}")
        candidats.append(montages.POINT_PAR_DEFAUT)
        candidats += [f"{montages.POINT_PAR_DEFAUT}{i}" for i in range(2, 10)]
        for candidat in candidats:
            try:
                point = montages.valider_point_montage(candidat, self._reserves())
            except montages.ErreurMontage:
                continue
            if not montages.point_deja_pris(point, self._devices, self._fstab):
                return point
        return montages.POINT_PAR_DEFAUT

    def _demander_point(self, volume, titre: str) -> str | None:
        propose = self._proposer_point(volume)
        while True:
            # Champ avec « Parcourir le serveur… » (22/12/2026) : la règle
            # (sous /mnt ou /srv, dossiers réservés) est affichée en direct et
            # grise les dossiers interdits du sélecteur.
            point = demander_emplacement(
                self, titre, "Dossier où le disque apparaîtra (sous /mnt/ ou /srv/) :",
                propose, usage=chemins_serveur.POINT_MONTAGE, ssh=self._ssh,
                contexte=lambda: {"reserves": self._reserves()},
                raccourcis=[("/mnt", "/mnt"), ("/srv", "/srv")],
                depart="/mnt",
            )
            if point is None:
                return None
            try:
                point = montages.valider_point_montage(point, self._reserves())
            except montages.ErreurMontage as exc:
                show_error(self, "Point de montage refusé", str(exc))
                propose = point
                continue
            pris = montages.point_deja_pris(point, self._devices, self._fstab)
            if pris:
                show_error(self, "Point de montage refusé", pris)
                propose = point
                continue
            return point

    def _monter(self, disque, volume, apres=None):
        if not self._libre():
            return
        point = self._demander_point(volume, "Monter le disque")
        if point is None:
            return
        etapes = [
            _Etape("création du dossier", montages.build_mkdir_point_cmd(point)),
            _Etape("vérification que le dossier est libre",
                   montages.build_point_libre_cmd(point)),
            _Etape("montage", montages.build_mount_volume_cmd(volume.path, point)),
        ]
        if not confirm_action(
            self, "Monter le disque",
            f"Rattacher {volume.path} au dossier {point}.\n\n"
            "Le montage vaut pour cette session seulement : pour qu'il revienne "
            "après un redémarrage, il faudra ensuite le rendre permanent.\n"
            "Le montage est refusé si le dossier n'est pas vide — monter "
            "par-dessus en cacherait le contenu.",
            "\n".join(e.cmd for e in etapes),
        ):
            return

        def fini():
            self._evenement(f"Disque {disque.name} monté sur {point}", "reussite")
            if apres is not None:
                apres()
                return
            QMessageBox.information(
                self, "Disque monté",
                f"{volume.path} est monté sur {point}, pour cette session.\n\n"
                "Pour qu'il revienne tout seul après un redémarrage : "
                "« Rendre permanent… » sur sa carte.",
            )

        self._executer(etapes, "Montage", fini,
                       lambda: self._evenement(
                           f"Échec du montage de {disque.name}", "probleme"))

    def _monter_fstab(self, volume, ligne):
        if ligne is None or not self._libre():
            return
        point = ligne.point
        etapes = [
            _Etape("création du dossier", montages.build_mkdir_point_cmd(point)),
            _Etape("vérification que le dossier est libre",
                   montages.build_point_libre_cmd(point)),
            _Etape("montage par /etc/fstab", montages.build_mount_fstab_cmd(point)),
        ]
        if not confirm_action(
            self, "Monter maintenant",
            f"Monter ce que /etc/fstab déclare pour {point} (ligne "
            f"{ligne.index + 1}). « mount {point} » sans autre précision fait "
            "exactement ce que le démarrage ferait : si la ligne est fausse, "
            "c'est maintenant qu'on le saura.",
            "\n".join(e.cmd for e in etapes),
        ):
            return
        def fini():
            self._evenement(f"{point} monté (déclaration du démarrage)", "reussite")
            # Après la relecture : si Docker attendait ce disque, le proposer.
            self._apres_lecture = self._proposer_demarrer_docker

        self._executer(
            etapes, "Montage", fini,
            lambda: self._evenement(f"Échec du montage de {point}", "probleme"),
        )

    def _demonter(self, volume):
        if not self._libre():
            return
        point = volume.mountpoint
        utilisateurs = self._utilisateurs(point)
        bloquants = montages.bloquants_demontage(utilisateurs)
        if bloquants:
            QMessageBox.warning(
                self, "Démontage impossible",
                f"{point} est utilisé par : {', '.join(bloquants)}.\n\n"
                "Arrêtez d'abord ces applications (Vue rapide). Démonter sous leurs "
                "pieds échouerait de toute façon (« target is busy ») — et si cela "
                "réussissait, elles écriraient ensuite dans le dossier vide, sur le "
                "disque système.",
            )
            return
        arretes = [u.nom for u in utilisateurs if not u.bloquant]
        avertissement = (f"\n\n{MSG_DOCKER_INCONNU} Si une application s'en sert "
                         "encore, le démontage sera refusé." if self._docker_inconnu else "")
        if arretes:
            avertissement += (
                f"\n\nÀ noter : {', '.join(arretes)} utilise(nt) ce dossier. Arrêtés "
                "pour l'instant, mais redémarrés sans le disque, ils écriraient dans "
                "le dossier vide, sur le disque système."
            )
        if posixpath.normpath(point) in montages.points_attendus(self._attente, self._fstab):
            avertissement += (
                "\n\nDocker attend ce disque au démarrage : le démonter peut aussi "
                "arrêter Docker, donc toutes les applications. Il faudra remonter "
                "le disque puis démarrer Docker depuis cette page."
            )
        etapes = [_Etape("démontage", montages.build_umount_cmd(volume.path, point))]
        if not confirm_action(
            self, "Démonter le disque",
            f"Détacher {volume.path} du dossier {point}. Les données restent sur "
            "le disque ; le dossier redevient un dossier vide du disque système."
            + avertissement,
            etapes[0].cmd, danger=True,
        ):
            return
        self._executer(
            etapes, "Démontage",
            lambda: self._evenement(f"{point} démonté", "info"),
            lambda: self._evenement(f"Échec du démontage de {point}", "probleme"),
        )

    # ------------------------------------------ Docker attend les disques
    # (26/11/2026, choix de Yannis) Voir `core.montages`, section « Docker
    # attend les disques » : si un disque attendu manque, Docker ne démarre pas.
    def _bloc_attente_docker(self, boite, ligne):
        """Ajoute à `boite` la ligne « Docker attend / n'attend pas ce disque »
        d'un volume déclaré au démarrage ; rend le bouton qui bascule le
        réglage (à placer avec les autres gestes), ou None."""
        attente = self._attente
        if ligne is None or attente is None:
            return None
        # Docker installé ? Sa racine se lit seulement quand il tourne : un
        # réglage déjà écrit suffit à dire qu'il existe (et qu'il est arrêté).
        if not self._docker_root and not attente.points:
            return None
        try:
            point = montages.valider_point_montage(ligne.point)
        except montages.ErreurMontage:
            return None            # hors /mnt et /srv : l'appli n'y touche pas
        if point in montages.points_attendus(attente, self._fstab):
            boite.addWidget(self._ligne_verdict(
                "ok",
                "Docker attend ce disque au démarrage : s'il manque, Docker ne "
                "démarre pas, et rien n'écrit dans le dossier vide.",
            ))
            return self._bouton(
                "Ne plus faire attendre Docker…", "secondary",
                lambda _=False, p=point: self._attendre_docker(p, False),
            )
        boite.addWidget(self._ligne_verdict(
            "info",
            "Docker n'attend pas ce disque : s'il manque ou arrive en retard au "
            "démarrage, les applications qui s'en servent écrivent dans le dossier "
            "vide, sur le disque système.",
        ))
        return self._bouton(
            "Faire attendre Docker…", "secondary",
            lambda _=False, p=point: self._attendre_docker(p, True),
        )

    def _carte_docker_arrete(self):
        """Bandeau en tête de l'onglet quand Docker est arrêté alors qu'il
        attend des disques : lequel manque, ou le bouton pour le démarrer."""
        attente = self._attente
        if attente is None or attente.etat not in (
            montages.DOCKER_ARRETE, montages.DOCKER_DEMARRAGE
        ):
            return None
        if not montages.points_attendus(attente, self._fstab):
            return None
        absents = montages.points_attendus_absents(attente, self._devices, self._fstab)
        if absents:
            cadre = carte("Docker attend un disque")
            debut = ("Docker démarre et attend" if attente.etat == montages.DOCKER_DEMARRAGE
                     else "Docker ne démarre pas : il attend")
            cadre.layout().addWidget(self._ligne_verdict(
                "danger",
                f"{debut} {', '.join(absents)} (pas monté). Aucune application ne "
                "tourne. Rebranchez le disque s'il le faut, puis « Monter "
                "maintenant » sur sa carte ci-dessous (après « Déverrouiller… » "
                "s'il est chiffré) : l'appli proposera ensuite de démarrer Docker.",
            ))
            return cadre
        cadre = carte("Docker est arrêté")
        cadre.layout().addWidget(self._ligne_verdict(
            "warning",
            "Les disques que Docker attend sont tous montés, mais Docker est "
            "arrêté : aucune application ne tourne.",
        ))
        actions_widget = QWidget()
        actions = FlowLayout(actions_widget, marge=0, espacement=8)
        actions.addWidget(self._bouton("Démarrer Docker…", "primary", self._demarrer_docker))
        cadre.layout().addWidget(actions_widget)
        return cadre

    def _attendre_docker(self, point: str, attendre: bool):
        if not self._libre():
            return
        nouveaux = montages.points_attente_modifies(
            montages.points_attendus(self._attente, self._fstab), point, attendre
        )
        try:
            cmd = montages.build_attente_docker_ecriture_cmd(nouveaux)
        except montages.ErreurMontage as exc:
            show_error(self, "Réglage de Docker impossible", str(exc))
            return
        if attendre:
            titre = "Faire attendre Docker"
            texte = (
                f"Au démarrage du serveur, Docker ne démarrera qu'une fois {point} "
                "monté.\n\nSi ce disque manque (débranché, en panne, ou chiffré et "
                "pas encore déverrouillé), Docker ne démarre PAS : aucune "
                "application ne tourne, mais rien n'écrit dans le dossier vide du "
                "disque système, et Jellyfin ne vide pas sa bibliothèque. Il "
                "suffit alors de monter le disque, puis de démarrer Docker depuis "
                "cette page.\n\nLe réglage vaut au prochain démarrage de Docker : "
                "rien n'est redémarré maintenant."
            )
        else:
            titre = "Ne plus faire attendre Docker"
            texte = (
                f"Docker n'attendra plus {point} au démarrage. Si ce disque "
                "manque, les applications qui s'en servent écriront dans le "
                "dossier vide, sur le disque système."
            )
        if not confirm_action(self, titre, texte, cmd):
            return
        message = (f"Docker attend désormais {point} au démarrage" if attendre
                   else f"Docker n'attend plus {point} au démarrage")
        self._executer(
            [_Etape("réglage de Docker", cmd)], "Réglage de Docker",
            lambda: self._evenement(message, "reussite"),
            lambda: self._evenement("Échec du réglage du démarrage de Docker", "probleme"),
        )

    def _demarrer_docker(self, _=False, apres_montage: bool = False):
        if not self._libre():
            return
        cmd = montages.build_demarrer_docker_cmd()
        texte = ("Les disques que Docker attend sont maintenant tous montés.\n\n"
                 if apres_montage else "")
        texte += ("Démarrer Docker : les applications réglées pour redémarrer "
                  "seules repartent.")
        if not confirm_action(self, "Démarrer Docker", texte, cmd):
            return
        self._executer(
            # Docker peut mettre un moment à relancer toutes les applications.
            [_Etape("démarrage de Docker", cmd, timeout=180)], "Démarrage de Docker",
            lambda: self._evenement("Docker démarré", "reussite"),
            lambda: self._evenement("Échec du démarrage de Docker", "probleme"),
        )

    def _proposer_demarrer_docker(self):
        """Après un montage : si Docker était arrêté faute de ses disques et
        qu'ils sont maintenant tous là, proposer de le démarrer."""
        attente = self._attente
        if attente is None or attente.etat != montages.DOCKER_ARRETE:
            return
        if not montages.points_attendus(attente, self._fstab):
            return
        if montages.points_attendus_absents(attente, self._devices, self._fstab):
            return
        self._demarrer_docker(apres_montage=True)

    # -------------------------------------------- éjecter un disque externe
    # (26/11/2026, choix de Yannis) Disque de données ou vierge branché en USB
    # (ou à chaud) : tout démonter, refermer, puis mettre hors tension. Voir
    # `core.montages.etapes_ejection` et la garde rejouée sur le serveur.
    def _ajouter_ejecter(self, boite, disque, actions=None):
        """Bouton « Éjecter… » d'un disque externe, dans la rangée `actions`
        quand l'appelant en a une, sinon sur une rangée à lui."""
        if not disque.is_external:
            return
        bouton = self._bouton(
            "Éjecter…", "secondary",
            lambda _=False, n=disque.name: self._ejecter(n),
        )
        if actions is not None:
            actions.addWidget(bouton)
            return
        actions_widget = QWidget()
        rangee = FlowLayout(actions_widget, marge=0, espacement=8)
        rangee.addWidget(bouton)
        boite.addWidget(actions_widget)

    def _ejecter(self, nom: str):
        if not self._libre():
            return
        disque = next((d for d in self._devices if d.name == nom and d.dtype == "disk"), None)
        if disque is None:
            return
        points = montages.points_du_disque(self._devices, nom)
        bloquants, arretes = [], []
        for point in points:
            utilisateurs = self._utilisateurs(point)
            bloquants += montages.bloquants_demontage(utilisateurs)
            arretes += [u.nom for u in utilisateurs if not u.bloquant]
        bloquants = sorted(set(bloquants))
        if bloquants:
            QMessageBox.warning(
                self, "Éjection impossible",
                f"Ce disque est utilisé par : {', '.join(bloquants)}.\n\nArrêtez "
                "d'abord ces applications : le débrancher sous leurs pieds peut "
                "abîmer ce qu'elles écrivent.",
            )
            return
        # Déclaré au démarrage sans « nofail » : un redémarrage sans lui
        # laisserait le serveur en mode de secours, sans SSH. Refus motivé.
        fragiles = [l.point for l in self._fstab if l.point in points and not l.a_nofail]
        if fragiles:
            QMessageBox.warning(
                self, "Éjection refusée",
                f"{', '.join(fragiles)} est déclaré au démarrage sans « nofail » : "
                "si le serveur redémarre sans ce disque, il s'arrête en mode de "
                "secours, sans accès SSH.\n\nCorrigez d'abord la ligne (« Corriger "
                "la ligne… » sur la carte), puis éjectez.",
            )
            return
        try:
            etapes = montages.etapes_ejection(self._devices, nom)
        except montages.ErreurMontage as exc:
            show_error(self, "Éjection impossible", str(exc))
            return
        from modules.disque import descendants

        chiffre = any(v.dtype == "crypt" for v in descendants(self._devices, nom))
        morceaux = []
        if points:
            morceaux.append("démonter " + ", ".join(points))
        if chiffre:
            morceaux.append("refermer son volume chiffré")
        morceaux += ["vider les caches", "le mettre hors tension"]
        texte = (
            f"Préparer {disque.path} ({_taille_fr(disque.size)}) à être débranché : "
            + ", ".join(morceaux) + ".\n\nRien n'est effacé : rebranché, il "
            "réapparaît tel quel, à remonter (et à déverrouiller s'il est chiffré)."
        )
        attendus = set(montages.points_attendus(self._attente, self._fstab))
        if any(p in attendus for p in points):
            texte += (
                "\n\nDocker attend ce disque : il peut s'arrêter maintenant, et ne "
                "démarrera pas au prochain redémarrage tant que le disque ne sera "
                "pas rebranché et monté."
            )
        if arretes:
            texte += (
                f"\n\nÀ noter : {', '.join(sorted(set(arretes)))} utilise(nt) ce "
                "disque. Arrêtés pour l'instant, mais redémarrés sans lui, ils "
                "écriraient dans le dossier vide, sur le disque système."
            )
        if not confirm_action(self, "Éjecter le disque", texte,
                              "\n".join(cmd for _l, cmd in etapes)):
            return

        def fini():
            self._evenement(f"Disque {nom} éjecté", "info")
            QMessageBox.information(
                self, "Disque éjecté",
                f"{disque.path} est hors tension : vous pouvez le débrancher.",
            )

        self._executer(
            [_Etape(libelle, cmd) for libelle, cmd in etapes], "Éjection", fini,
            lambda: self._evenement(f"Échec de l'éjection de {nom}", "probleme"),
        )

    # ------------------------------------------ déplacer la médiathèque
    # (26/11/2026, choix de Yannis) Copier vers un disque de données, vérifier,
    # basculer les stacks ; l'ancienne médiathèque reste intacte. Logique et
    # commandes : `core.mediatheque`.
    def _deplacement(self) -> dict:
        try:
            etat = self._config.get(mediatheque.CLE_DEPLACEMENT)
        except KeyError:
            return {}
        return etat if isinstance(etat, dict) and etat.get("point") else {}

    def _deplacement_en_cours(self) -> bool:
        return bool(self._deplacement())

    def _points_candidats(self, source: str) -> list[tuple[str, str]]:
        """(point, description) des disques de DONNÉES montés qui peuvent
        recevoir la médiathèque."""
        from modules.disque import disk_of

        sauvegarde = self._sauvegarde()
        # Relecture du 26/11/2026 : seulement un disque DÉCLARÉ au démarrage.
        # Monté pour la session seulement, il manquerait au prochain
        # redémarrage, et Jellyfin, les *arr… écriraient dans le dossier vide,
        # sur le disque système (Docker ne peut pas non plus l'attendre).
        declares = {l.point for l in self._fstab}
        candidats = []
        for d in self._devices:
            if not d.mountpoint or posixpath.normpath(d.mountpoint) not in declares:
                continue
            disque = disk_of(self._devices, d.name)
            if disque is None or montages.role_disque(
                self._devices, self._extras, disque, self._systeme, sauvegarde
            ) != montages.ROLE_DONNEES:
                continue
            if mediatheque.garde_destination(source, d.mountpoint) is not None:
                continue
            libre = self._df.get(d.mountpoint)
            texte = f"{d.mountpoint} (disque {disque}"
            if libre is not None:
                texte += f", {_taille_fr(libre.libre)} libres"
            candidats.append((d.mountpoint, texte + ")"))
        return candidats

    # ------------------------------------------ transférer des données
    # (27/11/2026, demande de Yannis) Remplacer un disque ou déplacer la
    # médiathèque se faisait avec des boutons dispersés (carte de l'ancien
    # disque, carte du nouveau, carte de suivi) : il fallait deviner l'ordre.
    # Une carte unique, en étapes numérotées ; seule l'étape en cours agit.
    MODE_DISQUE = "disque"
    MODE_MEDIATHEQUE = "mediatheque"

    def _point_source_mediatheque(self, source: str) -> str:
        """Point déclaré dans fstab qui porte la médiathèque, ou "" (disque
        système) : il devra être monté pour copier et pour vérifier."""
        return mediatheque.point_declare_de(source, [l.point for l in self._fstab])

    def _source_mediatheque(self):
        """(chemin, utilisation) de la médiathèque si des conteneurs s'en
        servent, sinon None."""
        try:
            source = mediatheque.chemin_sur(mediatheque.chemin_mediatheque(self._config))
        except mediatheque.ErreurMediatheque:
            return None
        usage = mediatheque.utilisation(source, self._binds, self._conteneurs)
        return (source, usage) if usage.conteneurs else None

    def _sources_remplacement(self) -> list:
        """(point, description, disque, volume, ligne) des volumes de DONNÉES
        montés par leur ligne de /etc/fstab : ceux qu'on peut remplacer."""
        sources = []
        for disque in montages.disques(self._devices):
            for volume in self._tous_volumes_montes(disque.name):
                point = posixpath.normpath(volume.mountpoint)
                ligne = next((l for l in self._fstab if l.point == point), None)
                if not self._remplacable(disque, volume, ligne):
                    continue
                libre = self._df.get(volume.mountpoint)
                texte = f"{point} (disque {disque.name}, {_taille_fr(disque.size)}"
                if libre is not None:
                    texte += f", {_taille_fr(libre.utilise)} utilisés"
                sources.append((point, texte + ")", disque, volume, ligne))
        return sources

    def _vierges(self, sauf: str = "") -> list:
        """(clé, description, disque) des disques vierges, à formater sur place."""
        sauvegarde = self._sauvegarde()
        return [
            (f"vierge:{d.name}", f"{d.name} · {_taille_fr(d.size)} · vierge — à formater", d)
            for d in montages.disques(self._devices)
            if d.name != sauf and montages.role_disque(
                self._devices, self._extras, d.name, self._systeme, sauvegarde
            ) == montages.ROLE_VIERGE
        ]

    def _titre_etape(self, boite, numero: str, titre: str, etat: str):
        """En-tête d'étape. `etat` : "fait", "courant" ou "a_venir" (grisé)."""
        marque = {"fait": "✓ ", "courant": "", "a_venir": ""}[etat]
        label = texte_carte(f"{marque}{numero}. {titre}", secondaire=etat != "courant")
        police = label.font()
        police.setBold(etat == "courant")
        label.setFont(police)
        boite.addWidget(label)

    def _selecteur(self, boite, options: list, cle: str):
        """Liste déroulante des (valeur, texte) ; le choix est retenu sous `cle`
        dans `_choix_transfert`, et la carte se redessine. Rend la valeur
        retenue (la première si l'ancienne n'est plus proposée)."""
        valeurs = [v for v, _t in options]
        actuelle = self._choix_transfert.get(cle)
        if actuelle not in valeurs:
            actuelle = valeurs[0] if valeurs else None
            self._choix_transfert[cle] = actuelle
        if not options:
            return None
        liste = SafeComboBox()
        for valeur, texte in options:
            liste.addItem(texte, valeur)
        liste.setCurrentIndex(valeurs.index(actuelle))
        liste.setEnabled(self._actions_autorisees and not self._occupe)
        boite.addWidget(liste)

        def change(index, c=cle, l=liste):
            self._choix_transfert[c] = l.itemData(index)
            # Changer la source ou le mode remet le choix suivant à zéro.
            if c == "mode":
                self._choix_transfert.pop("source", None)
                self._choix_transfert.pop("cible", None)
            elif c == "source":
                self._choix_transfert.pop("cible", None)
            QTimer.singleShot(0, self._rendre_transfert)

        liste.currentIndexChanged.connect(change)
        return actuelle

    def _rendre_transfert(self):
        """Redessine la carte de transfert seule (pas toute la page)."""
        ancienne = self._carte_transfert_widget
        if ancienne is None or not shiboken6.isValid(ancienne):
            return
        index = self._cartes_layout.indexOf(ancienne)
        if index < 0:
            return
        nouvelle = self._carte_transfert()
        self._cartes_layout.insertWidget(index, nouvelle)
        self._cartes_layout.removeWidget(ancienne)
        ancienne.deleteLater()
        self._carte_transfert_widget = nouvelle

    def _carte_transfert(self):
        self._suivi_label = None
        cadre = carte("Transférer des données")
        boite = cadre.layout()
        en_cours = self._deplacement()
        if en_cours:
            self._transfert_en_cours(boite, en_cours)
            return cadre
        boite.addWidget(texte_carte(
            "Copier tout un disque sur un nouveau, qui prend ensuite sa place, ou "
            "déplacer seulement la médiathèque. L'ancien n'est jamais effacé.",
            secondaire=True,
        ))

        # 1. Quoi transférer
        self._titre_etape(boite, "1", "Quoi transférer", "courant")
        modes = [(self.MODE_DISQUE, "Tout un disque de données (le nouveau prend sa place)")]
        media = self._source_mediatheque()
        if media is not None:
            modes.append((self.MODE_MEDIATHEQUE, "Seulement la médiathèque"))
        mode = self._selecteur(boite, modes, "mode")

        # 2. Depuis
        self._titre_etape(boite, "2", "Depuis", "courant")
        source = None
        if mode == self.MODE_MEDIATHEQUE:
            chemin, usage = media
            texte = f"{chemin} · utilisée par {', '.join(usage.conteneurs)}."
            ligne = self._ligne_remplissage_de(chemin)
            boite.addWidget(texte_carte(texte + (" " + ligne if ligne else ""),
                                        secondaire=True))
            source = chemin
        else:
            sources = self._sources_remplacement()
            if not sources:
                boite.addWidget(texte_carte(
                    "Aucun disque de données monté par sa ligne de démarrage : il "
                    "n'y a rien à remplacer.", secondaire=True))
            point = self._selecteur(boite, [(p, t) for p, t, *_r in sources], "source")
            source = next((s for s in sources if s[0] == point), None)

        # 3. Vers
        etat_vers = "courant" if source else "a_venir"
        self._titre_etape(boite, "3", "Vers", etat_vers)
        cible = None
        if source:
            if mode == self.MODE_MEDIATHEQUE:
                montees = self._points_candidats(source)
                vierges = self._vierges()
                aide = ("Un disque de données monté ET déclaré au démarrage (elle ira "
                        "dans un dossier « mediatheque » à sa racine).")
            else:
                montees = self._cibles_remplacement(source[2], source[0])
                vierges = self._vierges(sauf=source[2].name)
                aide = ("Un autre disque, monté pour cette session seulement et vide "
                        "(en clair). Un disque vierge se prépare ici même.")
            boite.addWidget(texte_carte(aide, secondaire=True))
            options = list(montees) + [(c, t) for c, t, _d in vierges]
            if not options:
                boite.addWidget(texte_carte(
                    "Aucun disque d'arrivée : branchez le nouveau disque, puis "
                    "« Rafraîchir ».", secondaire=True))
            cible = self._selecteur(boite, options, "cible")
            vierge = next((d for c, _t, d in vierges if c == cible), None)
            if vierge is not None:
                rangee = QWidget()
                actions = FlowLayout(rangee, marge=0, espacement=8)
                actions.addWidget(self._bouton(
                    "Formater et monter…", "warning",
                    lambda _=False, n=vierge.name, m=mode: self._formater_pour_transfert(n, m),
                ))
                boite.addWidget(rangee)
                cible = None            # pas encore utilisable : à préparer

        # 4. Copier
        self._titre_etape(boite, "4", "Copier", "courant" if cible else "a_venir")
        rangee = QWidget()
        actions = FlowLayout(rangee, marge=0, espacement=8)
        bouton = self._bouton("Lancer la copie…", "primary",
                              lambda _=False: self._lancer_transfert())
        bouton.setEnabled(bool(cible) and self._actions_autorisees)
        actions.addWidget(bouton)
        boite.addWidget(rangee)
        # 5 et 6 : la suite, grisée tant que la copie n'est pas faite.
        self._titre_etape(boite, "5", "Vérifier et basculer", "a_venir")
        self._titre_etape(boite, "6", "Relancer les applications", "a_venir")
        return cadre

    def _lancer_transfert(self):
        mode = self._choix_transfert.get("mode")
        cible = self._choix_transfert.get("cible") or ""
        if not cible or cible.startswith("vierge:"):
            return
        if mode == self.MODE_MEDIATHEQUE:
            self._deplacer_mediatheque(cible)
            return
        point = self._choix_transfert.get("source")
        source = next((s for s in self._sources_remplacement() if s[0] == point), None)
        if source is None:
            show_error(self, "Transférer des données",
                       "Le disque de départ n'est plus disponible : relisez les disques.")
            return
        _p, _t, disque, volume, ligne = source
        self._remplacer(disque, volume, ligne, cible)

    def _formater_pour_transfert(self, nom: str, mode: str):
        """Étape 3 sur un disque vierge : le formater et le monter sur place.
        Remplacement : en clair, monté pour la session (le nouveau ne sera
        déclaré au démarrage qu'à la fin, à la place de l'ancien).
        Médiathèque : au choix, puis proposé au démarrage (il doit l'être)."""
        def choisi(point):
            self._choix_transfert["cible"] = posixpath.normpath(point)

        if mode == self.MODE_MEDIATHEQUE:
            def apres(point, source):
                choisi(point)
                self._proposer_permanent(source)
            self._formater(nom, renforce=False, apres_formatage=apres)
        else:
            self._formater(nom, renforce=False, chiffre_impose=False,
                           apres_formatage=lambda point, _source: (
                               choisi(point), self._rendre_transfert()))

    def _transfert_en_cours(self, boite, en_cours):
        """Copie lancée (même lors d'une session précédente) : étapes 1 à 3
        faites, puis où l'on en est."""
        remplacement = en_cours.get("mode") == mediatheque.MODE_REMPLACEMENT
        source = en_cours.get("source", "")
        if remplacement:
            resume = (f"Tout le disque monté sur {source} → le nouveau disque monté "
                      f"sur {en_cours['point']}, qui prendra sa place.")
        else:
            resume = (f"La médiathèque {source} → "
                      f"{mediatheque.destination_pour(en_cours['point'])}.")
        self._titre_etape(boite, "1-3", "Quoi, depuis, vers", "fait")
        boite.addWidget(texte_carte(resume, secondaire=True))

        suivi = self._suivi
        demontes = remplacement and en_cours.get("demontes")
        copie_finie = demontes or (suivi is not None and suivi.etat == mediatheque.REUSSIE)
        # 4. Copier
        self._titre_etape(boite, "4", "Copier", "fait" if copie_finie else "courant")
        self._suivi_label = texte_carte("", secondaire=True)
        boite.addWidget(self._suivi_label)
        self._maj_suivi_label()
        rangee = QWidget()
        actions = FlowLayout(rangee, marge=0, espacement=8)
        if not demontes and en_cours.get("copie_lancee") and suivi is not None:
            if suivi.etat == mediatheque.ECHOUEE:
                actions.addWidget(self._bouton(
                    "Reprendre la copie…", "primary",
                    lambda: self._lancer_copie(reprise=True)))
            elif suivi.etat == mediatheque.REUSSIE:
                # Une application a pu écrire depuis la fin de la copie.
                actions.addWidget(self._bouton(
                    "Recopier les différences…", "secondary",
                    lambda: self._lancer_copie(reprise=True)))
        if actions.count():
            boite.addWidget(rangee)

        # 5. Vérifier et basculer
        self._titre_etape(boite, "5", "Vérifier et basculer",
                          "courant" if copie_finie else "a_venir")
        rangee = QWidget()
        actions = FlowLayout(rangee, marge=0, espacement=8)
        if demontes:
            actions.addWidget(self._bouton(
                "Déclarer le nouveau disque…", "primary", self._terminer_remplacement))
        elif copie_finie and remplacement:
            actions.addWidget(self._bouton(
                "Terminer le remplacement…", "primary", self._terminer_remplacement))
        elif copie_finie:
            actions.addWidget(self._bouton(
                "Terminer le déplacement…", "primary", self._terminer_deplacement))
        if actions.count():
            boite.addWidget(rangee)

        # 6. Relancer les applications : fait par l'étape 5.
        self._titre_etape(boite, "6", "Relancer les applications", "a_venir")
        boite.addWidget(texte_carte(
            "Fait automatiquement à la fin de l'étape 5 (Docker et les applications "
            "arrêtées pour la copie).", secondaire=True))

        # Abandonner : toujours visible ; inactif pendant que la copie tourne
        # (l'arrêter à moitié n'apporte rien : on reprend ou on abandonne après).
        rangee = QWidget()
        actions = FlowLayout(rangee, marge=0, espacement=8)
        abandon = self._bouton("Abandonner…", "secondary", self._abandonner_deplacement)
        if suivi is None or suivi.etat == mediatheque.EN_COURS:
            abandon.setEnabled(False)
            abandon.setToolTip("Possible une fois la copie arrêtée ou terminée.")
        actions.addWidget(abandon)
        boite.addWidget(rangee)

    def _ligne_remplissage_de(self, chemin: str) -> str:
        """« sur /mnt/x (disque sdc) » : le montage qui porte `chemin`."""
        meilleur = ""
        for d in self._devices:
            if d.mountpoint and montages.sous(d.mountpoint, chemin) and \
                    len(d.mountpoint) > len(meilleur):
                meilleur = d.mountpoint
        if not meilleur:
            return ""
        if meilleur == "/":
            return "Elle est sur le disque système."
        return f"Elle est sur le disque monté sur {meilleur}."

    def _maj_suivi_label(self):
        label = self._suivi_label
        if label is None or not shiboken6.isValid(label):
            return
        etat = self._deplacement()
        suivi = self._suivi
        remplacement = etat.get("mode") == mediatheque.MODE_REMPLACEMENT
        if remplacement and etat.get("demontes"):
            label.setText(
                "Copie vérifiée, les deux disques sont démontés. Reste à déclarer "
                f"le nouveau disque sur {etat.get('source')} et à relancer les "
                "applications."
            )
            return
        if suivi is None or not etat:
            label.setText("Lecture de l'état de la copie…")
            return
        if suivi.etat == mediatheque.EN_COURS:
            copie = max(0, suivi.utilise - int(etat.get("utilise_avant") or 0))
            taille = int(etat.get("taille") or 0)
            texte = f"Copie en cours : {_taille_fr(copie)}"
            if taille:
                texte += f" sur {_taille_fr(taille)} ({min(99, copie * 100 // taille)} %)"
            label.setText(texte + ". Elle continue même si l'appli est fermée.")
        elif suivi.etat == mediatheque.REUSSIE and remplacement:
            label.setText("Copie terminée. Reste à vérifier, démonter les deux "
                          "disques, déclarer le nouveau et relancer les applications.")
        elif suivi.etat == mediatheque.REUSSIE:
            label.setText("Copie terminée. Reste à vérifier, basculer les "
                          "applications et les redémarrer.")
        elif suivi.etat == mediatheque.ECHOUEE:
            code = f" (code {suivi.code})" if suivi.code is not None else ""
            label.setText(
                f"La copie s'est arrêtée{code}. Rien n'a changé pour les "
                "applications ; elles restent arrêtées. Reprendre la copie "
                "continue là où elle s'est arrêtée."
            )
        else:
            label.setText("État de la copie inconnu (systemd absent ?).")

    def _lire_suivi_copie(self):
        etat = self._deplacement()
        if not etat or not self._ssh.is_connected():
            self._minuterie_copie.stop()
            return
        try:
            cmd = mediatheque.build_suivi_cmd(etat["point"])
        except montages.ErreurMontage:
            return
        point = etat["point"]

        def lu(resultat):
            # Pas de contrôle de génération : une relecture des disques ne rend
            # pas ce suivi périmé ; seuls comptent la connexion et le même
            # déplacement.
            if (resultat.exit_code != 0 or not self._ssh.is_connected()
                    or self._deplacement().get("point") != point):
                return
            avant = self._suivi.etat if self._suivi is not None else None
            self._suivi = mediatheque.parse_suivi(resultat.stdout)
            if self._suivi.etat != mediatheque.EN_COURS:
                self._minuterie_copie.stop()
            if self._suivi.etat != avant and not self._occupe:
                self._rendre()          # nouveaux boutons (terminer, reprendre)
            else:
                self._maj_suivi_label()

        self._ssh.run_async(cmd, lu)

    def _deplacer_mediatheque(self, point: str):
        if not self._libre():
            return
        source = mediatheque.chemin_sur(mediatheque.chemin_mediatheque(self._config))
        usage = mediatheque.utilisation(source, self._binds, self._conteneurs)
        if usage.hors_compose:
            QMessageBox.warning(
                self, "Déplacement impossible",
                f"{', '.join(usage.hors_compose)} utilise(nt) la médiathèque sans "
                "avoir été lancé(s) par Docker Compose : l'appli ne saurait pas "
                "où changer le chemin.",
            )
            return
        # Le disque d'arrivée doit toujours être un candidat valable (déclaré
        # au démarrage, données, hors de la médiathèque).
        if point not in [p for p, _t in self._points_candidats(source)]:
            show_error(self, "Déplacer la médiathèque",
                       f"{point} ne peut pas recevoir la médiathèque : relisez les disques.")
            return
        # Relecture bêta du 21/12/2026 : médiathèque sur un disque déclaré mais
        # absent = un dossier vide (ou recréé par Docker) du disque système.
        depart = self._point_source_mediatheque(source)
        if depart and not any(d.mountpoint and posixpath.normpath(d.mountpoint) == depart
                              for d in self._devices):
            show_error(self, "Déplacer la médiathèque",
                       f"Le disque qui porte la médiathèque n'est pas monté sur {depart}. "
                       "Montez-le d'abord (« Monter maintenant » sur sa carte) : sinon "
                       "la copie partirait d'un dossier vide.")
            return
        mesure = {}
        etapes = [_Etape("mesure de la médiathèque",
                         mediatheque.build_mesure_cmd(source, point), timeout=900,
                         apres=lambda r: mesure.update(m=mediatheque.parse_mesure(r.stdout)))]
        self._executer(
            etapes, "Mesure",
            lambda: self._confirmer_deplacement(source, point, usage, mesure.get("m")),
        )

    def _confirmer_deplacement(self, source, point, usage, mesure):
        if mesure is None:
            show_error(self, "Déplacement impossible",
                       "La taille de la médiathèque n'a pas pu être lue.")
            return
        if not mediatheque.place_suffisante(mesure):
            show_error(
                self, "Place insuffisante",
                f"La médiathèque pèse {_taille_fr(mesure.taille)} ; il reste "
                f"{_taille_fr(mesure.libre)} sur {point}, marge comprise ce n'est "
                "pas assez.",
            )
            return
        depart = self._point_source_mediatheque(source)
        try:
            arret = mediatheque.build_arret_cmd(usage.en_marche)
            copie = mediatheque.build_copie_cmd(source, point, point_source=depart)
        except montages.ErreurMontage as exc:
            show_error(self, "Déplacement impossible", str(exc))
            return
        commandes = [c for c in (arret, copie) if c]
        if not confirm_action(
            self, "Déplacer la médiathèque",
            mediatheque.resume_plan(source, point, usage, mesure),
            "\n".join(commandes),
        ):
            return
        # Retenu AVANT de lancer : la suite (vérifier, basculer) doit pouvoir
        # reprendre après une fermeture de l'appli pendant la copie.
        self._config.set(mediatheque.CLE_DEPLACEMENT, {
            "source": source, "point": point, "point_source": depart,
            "en_marche": list(usage.en_marche),
            "stacks": [list(s) for s in usage.stacks],
            "taille": mesure.taille, "utilise_avant": mesure.utilise,
        })
        self._suivi = None
        etapes = []
        if arret:
            etapes.append(_Etape("arrêt des applications", arret, timeout=180))
        etapes.append(_Etape("lancement de la copie", copie))
        self._executer(
            etapes, "Déplacement de la médiathèque",
            self._copie_lancee,
            self._echec_lancement_copie,
        )

    def _echec_lancement_copie(self):
        """La copie n'a pas démarré (garde serveur) : rien n'a changé. La carte
        propose alors d'abandonner, ce qui relance les applications arrêtées."""
        self._evenement("Échec du lancement de la copie de la médiathèque", "probleme")

    def _copie_lancee(self):
        etat = self._deplacement()
        if etat:
            etat["copie_lancee"] = True
            self._config.set(mediatheque.CLE_DEPLACEMENT, etat)
        self._evenement("Copie de la médiathèque lancée", "info")

    def _lancer_copie(self, reprise: bool = False):
        etat = self._deplacement()
        if not etat or not self._libre():
            return
        try:
            if etat.get("mode") == mediatheque.MODE_REMPLACEMENT:
                copie = mediatheque.build_copie_disque_cmd(
                    etat["source"], etat["point"], reprise=reprise)
            else:
                copie = mediatheque.build_copie_cmd(etat["source"], etat["point"],
                                                    reprise=reprise,
                                                    point_source=etat.get("point_source", ""))
        except montages.ErreurMontage as exc:
            show_error(self, "Copie impossible", str(exc))
            return
        if not confirm_action(
            self, "Reprendre la copie",
            "Relancer la copie : rsync ne recopie que ce qui manque ou diffère.",
            copie,
        ):
            return
        self._suivi = None
        self._executer([_Etape("lancement de la copie", copie)], "Copie de la médiathèque",
                       lambda: self._evenement("Copie de la médiathèque relancée", "info"))

    def _abandonner_deplacement(self):
        etat = self._deplacement()
        if not etat or not self._libre():
            return
        if etat.get("mode") == mediatheque.MODE_REMPLACEMENT:
            self._abandonner_remplacement(etat)
            return
        destination = mediatheque.destination_pour(etat["point"])
        stacks = etat.get("stacks") or []
        if etat.get("bascule"):
            # Relecture du 26/11/2026 : « Terminer » a commencé à changer les
            # compose (puis une étape a échoué). Remettre l'ancien chemin
            # partout, et recréer les conteneurs avec lui : sinon certaines
            # stacks garderaient la nouvelle médiathèque, d'autres l'ancienne.
            from core.updates import build_compose_up_cmd

            try:
                etapes = [_Etape(f"ancien chemin dans {dossier}",
                                 mediatheque.build_retour_cmd(fichier, dossier,
                                                              etat["source"], etat["point"]))
                          for fichier, dossier in stacks]
                etapes += [_Etape(f"redémarrage de {posixpath.basename(dossier)}",
                                  build_compose_up_cmd(fichier, dossier), timeout=300)
                           for fichier, dossier in stacks]
            except montages.ErreurMontage as exc:
                show_error(self, "Abandon impossible", str(exc))
                return
            texte = (
                f"Abandonner le déplacement : la médiathèque reste à {etat['source']}. "
                "Le nouveau chemin a déjà été écrit dans certaines stacks : l'ancien "
                "y est remis, puis les applications sont redémarrées avec lui. La "
                f"copie reste dans {destination} : supprimez-la vous-même si vous "
                "n'en voulez pas."
            )
        else:
            relance = mediatheque.build_redemarrage_cmd(etat.get("en_marche") or [])
            etapes = ([_Etape("relance des applications", relance, timeout=180)]
                      if relance else [])
            texte = (
                f"Abandonner le déplacement : la médiathèque reste à {etat['source']}, "
                "rien n'a été modifié dans les stacks. La copie partielle reste dans "
                f"{destination} : supprimez-la vous-même si vous n'en voulez pas."
            )
            if relance:
                texte += "\n\nLes applications arrêtées pour la copie sont relancées."
        if not confirm_action(self, "Abandonner le déplacement", texte,
                              "\n".join(e.cmd for e in etapes) or "# aucune commande envoyée au serveur"):
            return

        def fini():
            # Effacé seulement une fois tout remis : un échec laisse la carte,
            # et « Abandonner » se relance.
            self._config.set(mediatheque.CLE_DEPLACEMENT, {})
            self._suivi = None
            self._evenement("Déplacement de la médiathèque abandonné", "info")

        if etapes:
            self._executer(etapes, "Abandon", fini, lambda: self._evenement(
                "Échec de l'abandon du déplacement de la médiathèque", "probleme"))
        else:
            fini()
            self._rendre()

    def _abandonner_remplacement(self, etat):
        """L'ancien disque reprend son rôle : remonté par sa ligne de fstab si
        on l'avait démonté, puis Docker et les applications relancés. Si le
        nouveau était déjà déclaré, l'ancienne ligne est d'abord rétablie."""
        source, cible = etat["source"], etat["point"]
        ligne = next((l for l in self._fstab if l.point == source), None)
        if ligne is not None and mediatheque.ligne_fstab_vise(ligne.source, etat.get("uuid", "")):
            self._abandon_apres_declaration(etat, ligne)
            return
        sur_source = self._uuid_monte_sur(source)
        try:
            relance = mediatheque.build_demarrer_conteneurs_cmd(etat.get("en_marche") or [])
            # Rien à remonter si l'ancien est déjà là (redémarrage du serveur) :
            # jamais de montage par-dessus.
            remonte = (montages.build_mount_fstab_cmd(source)
                       if etat.get("demontes") or etat.get("source_demontee") else "")
        except montages.ErreurMontage as exc:
            show_error(self, "Abandon impossible", str(exc))
            return
        if remonte and sur_source is not None:
            remonte = ""
        texte = f"Abandonner le remplacement : l'ancien disque reste sur {source}."
        if remonte:
            texte += (f"\n\nIl est remonté sur {source} par sa ligne de /etc/fstab. "
                      "Le nouveau disque reste démonté.")
        else:
            texte += (f"\n\nLa copie partielle reste sur le nouveau disque ({cible}) : "
                      "formatez-le ou videz-le vous-même si vous n'en voulez pas.")
        texte += "\n\nDocker et les applications arrêtées pour la copie sont relancés."
        commandes = [c for c in (remonte, relance) if c]
        if not confirm_action(self, "Abandonner le remplacement", texte, "\n".join(commandes)):
            return
        etapes = []
        if remonte:
            etapes.append(_Etape(f"remontage de {source}", remonte))
        etapes.append(_Etape("relance de Docker et des applications", relance, timeout=300))
        self._executer(etapes, "Abandon", lambda: self._fin_abandon_remplacement(source),
                       lambda: self._evenement(
                           "Échec de l'abandon du remplacement de disque", "probleme"))

    def _fin_abandon_remplacement(self, source):
        # Effacé seulement une fois l'ancien disque revenu et tout relancé.
        self._config.set(mediatheque.CLE_DEPLACEMENT, {})
        self._suivi = None
        self._evenement(f"Remplacement du disque de {source} abandonné", "info")

    def _abandon_apres_declaration(self, etat, ligne):
        """Relecture du 26/11/2026 : le nouveau disque est déjà déclaré sur le
        point. Commenter sa ligne, rétablir celle de l'ancien, prouver en
        montant par la ligne, puis relancer."""
        source = etat["source"]
        ancienne = etat.get("ancienne_ligne") or ""
        if not ancienne:
            show_error(self, "Abandon impossible",
                       "L'ancienne ligne de /etc/fstab n'a pas été retenue : rétablissez-la "
                       "vous-même (elle est commentée dans le fichier).")
            return
        if self._uuid_monte_sur(source) is not None:
            show_error(self, "Abandon impossible",
                       f"Le nouveau disque est monté sur {source} : démontez-le d'abord "
                       "(« Démonter » sur sa carte), puis recommencez.")
            return
        date = _date_du_jour()

        def transformer(texte):
            texte = montages.desactiver_ligne(texte, ligne, date)
            return mediatheque.retablir_ligne(texte, ancienne, montages.SIGNATURE, date)

        volume = SimpleNamespace(mountpoint="", path=source)

        def relancer():
            try:
                relance = mediatheque.build_demarrer_conteneurs_cmd(etat.get("en_marche") or [])
            except montages.ErreurMontage as exc:
                show_error(self, "Abandon", str(exc))
                return
            self._executer(
                [_Etape("relance de Docker et des applications", relance, timeout=300)],
                "Abandon", lambda: self._fin_abandon_remplacement(source),
                lambda: self._evenement(
                    "Échec de l'abandon du remplacement de disque", "probleme"))

        self._modifier_fstab(
            "Rétablir l'ancien disque",
            f"Mettre en commentaire la ligne {ligne.index + 1} de /etc/fstab (le "
            f"nouveau disque) et rétablir celle de l'ancien disque sur {source}. "
            "Ensuite, Docker et les applications arrêtées pour la copie sont relancés.",
            transformer, source, volume, f"Ancien disque rétabli sur {source}",
            apres=lambda: setattr(self, "_apres_lecture", relancer),
        )

    def _terminer_deplacement(self):
        from core.updates import build_compose_up_cmd

        etat = self._deplacement()
        if not etat or not self._libre():
            return
        source, point = etat["source"], etat["point"]
        destination = mediatheque.destination_pour(point)
        def verifiee(_resultat):
            # Juste avant la première bascule : dès maintenant, un abandon
            # doit remettre l'ancien chemin dans les compose.
            etat["bascule"] = True
            self._config.set(mediatheque.CLE_DEPLACEMENT, etat)

        try:
            etapes = [_Etape("vérification de la copie",
                             mediatheque.build_verification_cmd(
                                 source, point, etat.get("point_source", "")),
                             timeout=1800, apres=verifiee)]
            for fichier, dossier in etat.get("stacks") or []:
                etapes.append(_Etape(
                    f"nouveau chemin dans {dossier}",
                    mediatheque.build_bascule_cmd(fichier, dossier, source, point)))
            for fichier, dossier in etat.get("stacks") or []:
                etapes.append(_Etape(
                    f"redémarrage de {posixpath.basename(dossier)}",
                    build_compose_up_cmd(fichier, dossier), timeout=300))
        except montages.ErreurMontage as exc:
            show_error(self, "Déplacement impossible", str(exc))
            return
        if not confirm_action(
            self, "Terminer le déplacement",
            f"Vérifier que {destination} contient bien tout {source}, puis "
            "remplacer le chemin dans le compose des stacks (copie « .avant-"
            "deplacement-mediatheque » gardée) et redémarrer les applications.\n\n"
            f"L'ancienne médiathèque {source} reste intacte.",
            "\n".join(e.cmd for e in etapes),
        ):
            return

        def fini():
            self._config.set(mediatheque.CLE_MEDIATHEQUE, destination)
            self._config.set(mediatheque.CLE_DEPLACEMENT, {})
            self._suivi = None
            self._evenement(f"Médiathèque déplacée vers {destination}", "reussite")
            QMessageBox.information(
                self, "Médiathèque déplacée",
                f"Les applications utilisent maintenant {destination}.\n\n"
                "Vérifiez dans Jellyfin que vos films et séries sont bien là. "
                f"Ensuite seulement, supprimez vous-même l'ancienne médiathèque "
                f"{source} pour récupérer la place.",
            )
            # Le nouveau disque porte désormais la médiathèque : proposer que
            # Docker l'attende au démarrage, s'il ne le fait pas déjà.
            if posixpath.normpath(point) not in montages.points_attendus(self._attente, self._fstab) \
                    and any(l.point == posixpath.normpath(point) for l in self._fstab):
                self._apres_lecture = lambda p=point: self._attendre_docker(p, True)

        self._executer(
            etapes, "Fin du déplacement", fini,
            lambda: self._evenement("Échec de la fin du déplacement de la médiathèque",
                                    "probleme"),
        )

    # --------------------------------- remplacer un disque de données (26/11)
    # Idée de Yannis : copier tout le disque sur un nouveau, puis monter le
    # nouveau au même endroit. Aucun compose ne change ; l'ancien disque reste
    # intact. Commandes : `core.mediatheque` (section « Remplacer un disque »).
    def _cibles_remplacement(self, disque, point: str) -> list[tuple[str, str]]:
        """(point, description) des volumes montés pour la session sur un AUTRE
        disque de données : un disque neuf formaté puis « Monter… »."""
        from modules.disque import disk_of

        sauvegarde = self._sauvegarde()
        declares = {l.point for l in self._fstab}
        cibles = []
        for d in self._devices:
            if not d.mountpoint or d.mountpoint in declares:
                continue
            autre = disk_of(self._devices, d.name)
            if autre is None or autre == disque.name or montages.role_disque(
                self._devices, self._extras, autre, self._systeme, sauvegarde
            ) != montages.ROLE_DONNEES:
                continue
            if mediatheque.garde_remplacement(point, d.mountpoint) is not None:
                continue
            # Volume chiffré : le déclarer demanderait aussi /etc/crypttab ;
            # non prévu ici.
            if d.dtype == "crypt" or not d.uuid:
                continue
            libre = self._df.get(d.mountpoint)
            texte = f"{d.mountpoint} (disque {autre}, {_taille_fr(self._taille_disque(autre))}"
            if libre is not None:
                texte += f", {_taille_fr(libre.libre)} libres"
            cibles.append((d.mountpoint, texte + ")"))
        return cibles

    def _taille_disque(self, nom: str) -> int:
        return next((d.size for d in self._devices if d.name == nom), 0)

    def _remplacer(self, disque, volume, ligne, cible: str):
        if ligne is None or not volume.mountpoint or not self._libre():
            return
        if self._deplacement_en_cours():
            QMessageBox.information(self, "Remplacer le disque",
                                    "Une copie de disque est déjà en cours.")
            return
        point = volume.mountpoint
        if self._docker_inconnu:
            QMessageBox.warning(
                self, "Remplacement impossible",
                f"{MSG_DOCKER_INCONNU}\n\nDémarrez Docker, relisez les disques, puis "
                "recommencez : l'appli doit savoir quelles applications arrêter "
                "pendant la copie.")
            return
        utilisateurs = self._utilisateurs(point)
        speciaux = [u.nom for u in utilisateurs
                    if u.nom in ("Docker", "Sauvegardes") or u.nom.startswith("volume ")]
        if speciaux:
            QMessageBox.warning(
                self, "Remplacement impossible",
                f"Ce disque porte aussi : {', '.join(speciaux)}. Le remplacer ainsi "
                "n'est prévu que pour un disque de données utilisé par des "
                "applications (médiathèque, fichiers…).",
            )
            return
        if cible not in [p for p, _t in self._cibles_remplacement(disque, point)]:
            show_error(self, "Remplacer le disque",
                       f"{cible} ne peut pas recevoir la copie : relisez les disques.")
            return
        nouveau = next((d for d in self._devices if d.mountpoint == cible), None)
        if nouveau is None or not nouveau.uuid:
            show_error(self, "Remplacer le disque",
                       "Le nouveau disque n'a pas d'UUID lisible : relisez les disques.")
            return
        en_marche = [u.nom.lstrip("/") for u in utilisateurs if u.en_marche]
        mesure = {}
        self._executer(
            [_Etape("mesure", mediatheque.build_mesure_cmd(point, cible), timeout=900,
                    apres=lambda r: mesure.update(m=mediatheque.parse_mesure(r.stdout)))],
            "Mesure",
            lambda: self._confirmer_remplacement(disque, volume, ligne, nouveau,
                                                 en_marche, mesure.get("m")),
        )

    def _confirmer_remplacement(self, disque, volume, ligne, nouveau, en_marche, mesure):
        point, cible = volume.mountpoint, nouveau.mountpoint
        if mesure is None:
            show_error(self, "Remplacement impossible", "La taille n'a pas pu être lue.")
            return
        if not mediatheque.place_suffisante(mesure):
            show_error(
                self, "Place insuffisante",
                f"{point} contient {_taille_fr(mesure.taille)} ; le nouveau disque "
                f"n'a que {_taille_fr(mesure.libre)} libres, marge comprise ce n'est "
                "pas assez.",
            )
            return
        try:
            arret = mediatheque.build_arret_cmd(en_marche)
            copie = mediatheque.build_copie_disque_cmd(point, cible)
        except montages.ErreurMontage as exc:
            show_error(self, "Remplacement impossible", str(exc))
            return
        texte = (
            f"Copier tout {point} ({_taille_fr(mesure.taille)}) sur le nouveau "
            f"disque monté sur {cible}."
        )
        if en_marche:
            texte += (f"\n\nPendant la copie, {', '.join(en_marche)} sont arrêtés. La "
                      "copie continue sur le serveur même si l'appli est fermée.")
        texte += (
            f"\n\nEnsuite (« Terminer le remplacement… ») : vérification, démontage "
            f"des deux disques, le nouveau déclaré au démarrage sur {point} (l'ancienne "
            "ligne de /etc/fstab est mise en commentaire), puis redémarrage des "
            "applications. Aucun compose ne change.\n\nL'ancien disque n'est pas "
            "effacé : gardez-le comme copie tant que tout n'est pas vérifié."
        )
        commandes = [c for c in (arret, copie) if c]
        if not confirm_action(self, "Remplacer le disque", texte, "\n".join(commandes)):
            return
        self._config.set(mediatheque.CLE_DEPLACEMENT, {
            "mode": mediatheque.MODE_REMPLACEMENT,
            "source": point, "point": cible, "ancien": disque.name,
            "en_marche": en_marche,
            # La ligne de fstab de l'ancien disque, telle quelle : un abandon
            # après la déclaration du nouveau la rétablit (relecture du 26/11).
            "ancienne_ligne": ligne.brute.strip(),
            "chiffre": volume.dtype == "crypt",
            "uuid": nouveau.uuid, "fstype": nouveau.fstype or "ext4",
            "tran": next((d.tran for d in self._devices
                          if d.name == self._disque_de(nouveau.name)), ""),
            "taille": mesure.taille, "utilise_avant": mesure.utilise,
        })
        self._suivi = None
        etapes = []
        if arret:
            etapes.append(_Etape("arrêt des applications", arret, timeout=180))
        etapes.append(_Etape("lancement de la copie", copie))
        self._executer(etapes, "Remplacement du disque", self._copie_lancee,
                       self._echec_lancement_copie)

    def _disque_de(self, nom: str) -> str:
        from modules.disque import disk_of

        return disk_of(self._devices, nom) or ""

    def _uuid_monte_sur(self, point: str):
        """UUID de ce qui est monté sur `point` (None : rien, "" : inconnu)."""
        point = posixpath.normpath(point)
        volume = next((d for d in self._devices
                       if d.mountpoint and posixpath.normpath(d.mountpoint) == point), None)
        return None if volume is None else (volume.uuid or "")

    def _terminer_remplacement(self):
        etat = self._deplacement()
        if not etat or not self._libre():
            return
        source, cible = etat["source"], etat["point"]
        ligne = next((l for l in self._fstab if l.point == source), None)
        if ligne is None:
            show_error(self, "Terminer le remplacement",
                       f"{source} n'est plus déclaré dans /etc/fstab : relisez les disques.")
            return
        if etat.get("demontes"):
            self._reprendre_remplacement(etat, ligne)
            return
        ancien = next((d for d in self._devices if d.mountpoint == source), None)
        nouveau = next((d for d in self._devices if d.mountpoint == cible), None)
        if nouveau is None or nouveau.uuid != etat.get("uuid"):
            show_error(self, "Terminer le remplacement",
                       "Le nouveau disque n'est plus monté comme au début de la copie : "
                       "relisez les disques.")
            return
        # Relecture du 26/11/2026 : l'ancien disque a pu être démonté lors d'une
        # tentative précédente (le démontage du nouveau a ensuite échoué) ; la
        # copie avait alors été vérifiée juste avant. Sinon, tout refaire.
        if ancien is None and not etat.get("source_demontee"):
            show_error(self, "Terminer le remplacement",
                       f"L'ancien disque n'est plus monté sur {source} : relisez les "
                       "disques, ou remontez-le (« Monter maintenant »).")
            return

        def source_demontee(_resultat):
            etat["source_demontee"] = True
            self._config.set(mediatheque.CLE_DEPLACEMENT, etat)

        etapes = []
        if ancien is not None:
            etat.pop("source_demontee", None)
            # L'ancien d'abord : c'est lui que les applications utilisaient (le
            # plus susceptible d'être occupé) ; s'il refuse, rien n'a bougé.
            etapes += [
                _Etape("vérification de la copie",
                       mediatheque.build_verification_disque_cmd(source, cible), timeout=1800),
                _Etape(f"démontage de {source}", montages.build_umount_cmd(ancien.path, source),
                       apres=source_demontee),
            ]
        etapes.append(_Etape(f"démontage de {cible}",
                             montages.build_umount_cmd(nouveau.path, cible)))
        if not confirm_action(
            self, "Terminer le remplacement",
            (f"Vérifier que le nouveau disque contient bien tout {source}, puis "
             "démonter les deux disques." if ancien is not None else
             f"L'ancien disque est déjà démonté de {source} (copie vérifiée juste "
             "avant) : démonter le nouveau.")
            + " Étape suivante : la déclaration du nouveau "
            f"disque sur {source} dans /etc/fstab (vous verrez la modification), "
            "puis le redémarrage de Docker et des applications :\n"
            + mediatheque.build_demarrer_conteneurs_cmd(etat.get("en_marche") or [])
            + "\n\nSi Docker attend ce disque au démarrage, il peut s'arrêter "
            "pendant le démontage : il est relancé à la fin.",
            "\n".join(e.cmd for e in etapes),
        ):
            return

        def demontes():
            etat["demontes"] = True
            etat.pop("source_demontee", None)
            self._config.set(mediatheque.CLE_DEPLACEMENT, etat)
            # Après la relecture : fstab relu, on repasse par le chemin « démontés ».
            self._apres_lecture = self._terminer_remplacement

        self._executer(etapes, "Fin du remplacement", demontes,
                       lambda: self._evenement("Échec de la fin du remplacement de disque",
                                               "probleme"))

    def _reprendre_remplacement(self, etat, ligne):
        """Disques démontés lors d'une tentative précédente (relecture du
        26/11/2026) : ce qui reste à faire dépend de ce qui est monté MAINTENANT
        — jamais de montage par-dessus un disque déjà là."""
        source, cible = etat["source"], etat["point"]
        decision = mediatheque.decision_reprise(
            mediatheque.ligne_fstab_vise(ligne.source, etat.get("uuid", "")),
            self._uuid_monte_sur(source), etat.get("uuid", ""),
            self._uuid_monte_sur(cible) is not None,
        )
        if decision == mediatheque.REPRISE_DECLARER:
            self._declarer_remplacant(etat, ligne)
        elif decision == mediatheque.REPRISE_MONTER:
            self._relancer_apres_remplacement(etat, monter=True)
        elif decision == mediatheque.REPRISE_RELANCER:
            self._relancer_apres_remplacement(etat, monter=False, confirmer=True)
        elif decision == mediatheque.REPRISE_DEMONTER:
            # Le nouveau a été remonté sur son point provisoire, l'ancien est
            # resté démonté : redémonter le nouveau seulement, puis déclarer.
            etat["demontes"] = False
            etat["source_demontee"] = True
            self._config.set(mediatheque.CLE_DEPLACEMENT, etat)
            self._terminer_remplacement()
        elif decision == mediatheque.REPRISE_RECOPIER:
            # L'ancien disque est revenu (redémarrage du serveur, montage à la
            # main) : des applications ont pu y écrire depuis la vérification.
            # On revient à l'étape « copie » : remonter le nouveau, recopier
            # les différences, puis « Terminer » revérifie tout.
            etat["demontes"] = False
            self._config.set(mediatheque.CLE_DEPLACEMENT, etat)
            self._rendre()
            QMessageBox.warning(
                self, "Terminer le remplacement",
                f"L'ancien disque est de nouveau monté sur {source} depuis "
                "le démontage, par exemple au redémarrage du serveur. Des "
                "applications ont pu y écrire : la copie doit être complétée.\n\n"
                f"Montez le nouveau disque sur {cible} (« Monter… ») si ce n'est pas "
                "fait, puis « Recopier les différences… » ou « Reprendre la "
                "copie… », et enfin « Terminer le remplacement… ».",
            )
        else:
            show_error(
                self, "Terminer le remplacement",
                f"Un autre disque est monté sur {source} : démontez-le d'abord, puis "
                "recommencez.",
            )

    def _declarer_remplacant(self, etat, ligne):
        source = etat["source"]
        date = _date_du_jour()
        uuid, fstype = etat["uuid"], etat.get("fstype") or "ext4"
        options = montages.options_montage(etat.get("tran") or "", fstype)

        def transformer(texte):
            texte = montages.desactiver_ligne(texte, ligne, date)
            return montages.ajouter_ligne(texte, uuid, source, fstype, options, date)

        # Volume fictif non monté : la preuve sera le montage par la ligne.
        volume = SimpleNamespace(mountpoint="", path=f"UUID={uuid}")

        self._modifier_fstab(
            "Déclarer le nouveau disque",
            f"Mettre en commentaire la ligne {ligne.index + 1} de /etc/fstab (l'ancien "
            f"disque) et déclarer le nouveau disque (UUID {uuid}) sur {source}.",
            transformer, source, volume, f"Nouveau disque déclaré sur {source}",
            # Après la relecture qui suit l'écriture (pas d'enchaînement direct :
            # `_executer` relit les disques juste après `on_fini`).
            apres=lambda: setattr(self, "_apres_lecture",
                                  lambda: self._relancer_apres_remplacement(etat, False)),
        )

    def _relancer_apres_remplacement(self, etat, monter: bool, confirmer: bool = False):
        """Dernière étape : (remonter si besoin) puis Docker et les
        applications. L'état n'est effacé qu'une fois la relance réussie."""
        source = etat["source"]
        etapes = []
        if monter:
            etapes.append(_Etape(f"montage de {source} par /etc/fstab",
                                 montages.build_mount_fstab_cmd(source)))
        etapes.append(_Etape(
            "redémarrage de Docker et des applications",
            mediatheque.build_demarrer_conteneurs_cmd(etat.get("en_marche") or []),
            timeout=300))

        def fini():
            self._config.set(mediatheque.CLE_DEPLACEMENT, {})
            self._suivi = None
            self._evenement(f"Disque de {source} remplacé", "reussite")
            message = (
                f"Le nouveau disque est monté sur {source} et déclaré au "
                "démarrage ; les applications sont relancées.\n\nVérifiez-les "
                "vous-même (Jellyfin…). L'ancien disque n'a pas été effacé : "
                "gardez-le comme copie, puis formatez-le ou éjectez-le quand tout va bien."
            )
            if etat.get("chiffre"):
                message += (
                    "\n\nL'ancien disque était chiffré : s'il est encore déclaré "
                    "dans /etc/crypttab, cette ligne reste en place tant que vous ne "
                    "l'avez pas retirée (elle porte « nofail » : le démarrage "
                    "continue sans lui)."
                )
            QMessageBox.information(self, "Disque remplacé", message)

        if (monter or confirmer) and not confirm_action(
            self, "Relancer après le remplacement",
            f"Le nouveau disque est déjà déclaré sur {source}. "
            + ("Le monter, puis relancer" if monter else "Il est monté : relancer")
            + " Docker et les applications.",
            "\n".join(e.cmd for e in etapes),
        ):
            return
        self._executer(etapes, "Redémarrage", fini, lambda: self._evenement(
            "Échec de la relance après le remplacement de disque", "probleme"))

    # ---------------------------------------------------------- fstab
    def _rendre_permanent(self, disque, volume):
        if not self._libre():
            return
        point = volume.mountpoint
        options = montages.options_montage(disque.tran, volume.fstype)
        date = _date_du_jour()
        chiffre = getattr(volume, "dtype", "") == "crypt"

        def transformer(texte):
            return montages.ajouter_ligne(texte, volume.uuid, point, volume.fstype,
                                          options, date)

        avertissement = ""
        if chiffre:
            # Relecture bêta du 21/12/2026 : un disque de données chiffré est
            # VERROUILLÉ après chaque redémarrage ; la ligne échouera (sans
            # bloquer, grâce à nofail) tant qu'il n'est pas déverrouillé.
            avertissement = (
                "\n\n⚠ Ce disque est chiffré : après chaque redémarrage il reste "
                "verrouillé, et cette ligne ne le montera qu'une fois déverrouillé "
                "depuis l'appli (« Déverrouiller… » puis « Monter maintenant »). "
                "D'ici là, les applications qui s'en servent écriraient dans le "
                "dossier vide, sur le disque système : faites attendre Docker."
            )
        self._modifier_fstab(
            "Rendre le montage permanent",
            f"Déclarer {volume.path} dans /etc/fstab pour qu'il soit remonté sur "
            f"{point} à chaque démarrage. La ligne ajoutée, champ par champ :\n\n"
            + montages.explication_ligne(volume.uuid, point, volume.fstype, options)
            + avertissement,
            transformer, point, volume,
            f"{point} ajouté au démarrage",
            apres=lambda p=point, c=chiffre: setattr(
                self, "_apres_lecture", lambda: self._proposer_attente_docker(p, c)),
        )

    def _proposer_attente_docker(self, point: str, chiffre: bool):
        """Après « Rendre permanent » : si des applications utilisent ce disque
        (ou s'il est chiffré, donc absent à chaque démarrage), proposer que
        Docker l'attende (relecture bêta du 21/12/2026). Le geste a sa propre
        confirmation ; le refuser ne change rien."""
        if self._attente is None or (not self._docker_root and not self._attente.points):
            return                     # pas de Docker connu sur ce serveur
        try:
            point = montages.valider_point_montage(point)
        except montages.ErreurMontage:
            return
        if point in montages.points_attendus(self._attente, self._fstab):
            return
        if not any(l.point == point for l in self._fstab):
            return
        applis = [u for u in self._utilisateurs(point) if not u.nom.startswith("volume ")]
        if applis or chiffre:
            self._attendre_docker(point, True)

    def _corriger(self, disque, volume, ligne):
        if ligne is None or not self._libre():
            return
        date = _date_du_jour()

        def transformer(texte):
            return montages.corriger_ligne(texte, ligne, volume.uuid, date, disque.tran)

        problemes = "\n".join(
            f"• {p}" for p in montages.problemes_ligne(ligne, disque.tran)
        )
        self._modifier_fstab(
            "Corriger la déclaration",
            f"La ligne {ligne.index + 1} de /etc/fstab est fragile :\n{problemes}\n\n"
            f"Correction : désigner le disque par son UUID ({volume.uuid}), qui ne "
            "change jamais, et ajouter « nofail » pour que le démarrage continue "
            "s'il manque. Les autres options de la ligne sont conservées, et "
            "l'ancienne version reste juste au-dessus, en commentaire.",
            transformer, ligne.point, volume,
            f"Déclaration de {ligne.point} corrigée",
        )

    def _desactiver(self, ligne, volume):
        if ligne is None or not self._libre():
            return
        date = _date_du_jour()

        def transformer(texte):
            return montages.desactiver_ligne(texte, ligne, date)

        suite = (
            " Le disque reste monté pour cette session ; il ne reviendra simplement "
            "plus au prochain démarrage." if volume is not None and volume.mountpoint
            else ""
        )
        self._modifier_fstab(
            "Retirer du démarrage",
            f"Désactiver la ligne {ligne.index + 1} de /etc/fstab ({ligne.point}). "
            "Elle n'est pas supprimée : un « # » est ajouté devant, et il suffit de "
            "le retirer pour la réactiver." + suite,
            transformer, ligne.point, None,
            f"{ligne.point} retiré du démarrage",
        )

    def _etape_preuve(self, point: str, volume) -> tuple[_Etape | None, str]:
        """Comment prouver que la nouvelle ligne fonctionne, et ce qu'on en dit."""
        if volume is None:
            return None, ""
        if not volume.mountpoint:
            return (
                _Etape("montage par /etc/fstab (preuve)",
                       montages.build_mount_fstab_cmd(point)),
                "Puis le disque est monté par sa ligne : si elle est fausse, on le "
                "saura tout de suite.",
            )
        if (volume.mountpoint != point
                or montages.bloquants_demontage(self._utilisateurs(volume.mountpoint))):
            return (
                _Etape("relecture de /etc/fstab (preuve partielle)",
                       montages.build_mount_fake_cmd()),
                "Le disque est utilisé (ou monté ailleurs) : impossible de le "
                "démonter pour tester la ligne. fstab est relu sans rien monter ; "
                "la preuve complète sera le prochain redémarrage.",
            )
        return (
            _Etape("démontage puis remontage par /etc/fstab (preuve)",
                   montages.build_remonter_par_fstab_cmd(point)),
            "Puis le disque est démonté et remonté par sa ligne : c'est elle qui "
            "est testée, pas une commande tapée à la main.",
        )

    def _modifier_fstab(self, titre, description, transformer, point, volume,
                        evenement_reussite, apres=None):
        """Lit fstab (avec son empreinte), transforme, montre le diff, écrit par
        le moteur de la brique 70, recharge systemd, puis prouve. `apres` :
        appelé quand tout a réussi (remplacement d'un disque : relancer)."""
        suite = apres
        try:
            lecture_cmd = build_lecture_cmd(_FSTAB)
        except ErreurEdition as exc:
            show_error(self, titre, str(exc))
            return
        self._occupe = True
        self._statut.setText(f"{titre} : lecture de /etc/fstab…")

        def lu(resultat):
            self._occupe = False
            lecture = analyser_lecture(resultat.stdout) if resultat.exit_code == 0 else None
            if lecture is None or lecture.etat != "ok":
                show_error(self, titre, "Lecture de /etc/fstab impossible.\n\n"
                           + (resultat.stderr.strip() or f"Code {resultat.exit_code}."))
                self._rendre()
                return
            avant = lecture.contenu
            try:
                apres = transformer(avant)
            except montages.ErreurMontage as exc:
                show_error(self, titre, str(exc))
                self._rendre()
                return
            ts = datetime.now().strftime("%Y%m%d-%H%M%S")
            try:
                ecriture = build_ecriture_cmd(
                    _FSTAB, apres, ts, sha_attendu=lecture.sha, existait=True,
                    sudo=True, validateur="fstab",
                )
            except ErreurEdition as exc:
                show_error(self, titre, str(exc))
                return
            preuve, texte_preuve = self._etape_preuve(point, volume)
            etapes = [
                _Etape("écriture de /etc/fstab", ecriture, resume_ecriture(_FSTAB, apres)),
                _Etape("prise en compte par systemd", montages.build_daemon_reload_cmd()),
            ]
            if preuve is not None:
                etapes.append(preuve)
            apercu = (
                "Modification de /etc/fstab :\n"
                + resume_diff(avant, apres)
                + "\n\nL'original est copié (/etc/fstab.bak-<date>) et le nouveau "
                "fichier est vérifié par « findmnt --verify » avant de le remplacer.\n\n"
                "Puis :\n" + "\n".join(e.cmd for e in etapes[1:])
            )
            if not confirm_action(
                self, titre, description + ("\n\n" + texte_preuve if texte_preuve else ""),
                apercu,
            ):
                self._rendre()
                return
            def fini():
                self._evenement(evenement_reussite, "reussite")
                if suite is not None:
                    suite()

            self._executer(
                etapes, titre, fini,
                lambda etape, res: self._echec_fstab(etape, res, avant, apres, titre),
                avec_detail=True,
            )

        self._ssh.run_async(lecture_cmd, lu)

    def _echec_fstab(self, etape, resultat, avant, apres, titre):
        """Écriture refusée (rien n'a changé), ou preuve ratée (la copie .bak
        existe) : on dit lequel, et on propose le retour en arrière."""
        erreur = (resultat.stderr or "").strip()
        if etape.libelle.startswith("écriture"):
            bilan = analyser_ecriture(erreur)
            if bilan.validation == "echec" or resultat.exit_code == 9:
                message = (
                    "« findmnt --verify » a refusé le nouveau fichier : RIEN n'a été "
                    "écrit, /etc/fstab est inchangé.\n\n"
                    "Si le refus concerne une autre ligne (un disque introuvable, par "
                    "exemple), retirez-la d'abord du démarrage, puis recommencez."
                )
            elif resultat.exit_code == 3:
                message = ("/etc/fstab a été modifié depuis sa lecture : rien n'a été "
                           "écrit. Relisez les disques puis recommencez.")
            else:
                message = "L'écriture de /etc/fstab a échoué : rien n'a été modifié."
            show_error(self, titre, f"{message}\n\n{erreur}".strip())
            self._evenement(f"{titre} : écriture refusée", "probleme")
            return
        self._evenement(f"{titre} : la vérification a échoué", "probleme")
        reponse = QMessageBox.question(
            self, titre,
            f"/etc/fstab a été écrit, mais l'étape « {etape.libelle} » a échoué :\n\n"
            f"{erreur or 'code ' + str(resultat.exit_code)}\n\n"
            "La version précédente est gardée en copie (/etc/fstab.bak-…). "
            "Remettre la version précédente maintenant ?",
        )
        if reponse == QMessageBox.Yes:
            self._restaurer_fstab(avant, apres, titre)

    def _restaurer_fstab(self, avant, apres, titre):
        ts = datetime.now().strftime("%Y%m%d-%H%M%S")
        try:
            # Validation ignorée : c'est le fichier qui était là, on le remet.
            cmd = build_ecriture_cmd(
                _FSTAB, avant, ts, sha_attendu=empreinte(apres), existait=True,
                sudo=True, validateur="fstab", ignorer_validation=True,
            )
        except ErreurEdition as exc:
            show_error(self, titre, str(exc))
            return
        etapes = [
            _Etape("remise de la version précédente", cmd, resume_ecriture(_FSTAB, avant)),
            _Etape("prise en compte par systemd", montages.build_daemon_reload_cmd()),
        ]
        self._executer(
            etapes, "Retour en arrière",
            lambda: self._evenement("/etc/fstab remis dans sa version précédente", "info"),
        )

    # ------------------------------------------- formater (26/11/2026)
    def _ajouter_formater(self, boite, disque, renforce: bool):
        """Bouton « Formater… » d'un disque de données NON monté. Monté, il
        n'apparaît pas : la carte dit déjà comment le démonter."""
        from modules.disque import is_disk_mounted

        if is_disk_mounted(self._devices, disque.name):
            return
        actions_widget = QWidget()
        actions = FlowLayout(actions_widget, marge=0, espacement=8)
        actions.addWidget(self._bouton(
            "Formater…", "danger",
            lambda _=False, n=disque.name, r=renforce: self._formater(n, renforce=r),
        ))
        boite.addWidget(actions_widget)

    def _choisir_chiffrement(self) -> bool | None:
        """True = chiffré, False = en clair (conseillé), None = annulé."""
        boite = QMessageBox(self)
        boite.setWindowTitle("En clair ou chiffré ?")
        boite.setIcon(QMessageBox.Question)
        boite.setText(
            "Comment formater ce disque ?\n\n"
            "En clair (conseillé pour des films, séries, musique) : le disque se "
            "remonte tout seul au démarrage, sans rien demander."
        )
        boite.setInformativeText(
            "Chiffré : illisible sans la passphrase si le disque est perdu ou "
            "volé. En contrepartie, il faudra le déverrouiller depuis l'appli "
            "après CHAQUE redémarrage du serveur ; tant qu'il est verrouillé, les "
            "applications qui l'utilisent n'y ont pas accès. Une passphrase "
            "oubliée = des données perdues."
        )
        clair = boite.addButton("En clair", QMessageBox.AcceptRole)
        chiffre = boite.addButton("Chiffré", QMessageBox.ActionRole)
        boite.addButton("Annuler", QMessageBox.RejectRole)
        boite.setDefaultButton(clair)
        boite.exec()
        if boite.clickedButton() is clair:
            return False
        if boite.clickedButton() is chiffre:
            return True
        return None

    def _demander_passphrase(self, titre: str, confirmer: bool) -> str | None:
        """Passphrase LUKS : jamais affichée, jamais gardée au-delà du geste."""
        while True:
            phrase, ok = QInputDialog.getText(
                self, titre, "Passphrase du disque (8 caractères au moins) :",
                QLineEdit.Password,
            )
            if not ok:
                return None
            if confirmer and len(phrase) < 8:
                show_error(self, titre, "Passphrase trop courte : 8 caractères au moins.")
                continue
            if not confirmer:
                return phrase or None
            encore, ok = QInputDialog.getText(
                self, titre, "Retapez la passphrase :", QLineEdit.Password,
            )
            if not ok:
                return None
            if encore != phrase:
                show_error(self, titre, "Les deux saisies diffèrent : recommencez.")
                continue
            return phrase

    def _formater(self, nom: str, renforce: bool, chiffre_impose: bool | None = None,
                  apres_formatage=None):
        """Efface et formate un disque entier, en clair ou chiffré.

        `renforce` : disque attendu comme disque de sauvegarde → saisie de son
        nom en plus de l'avertissement (décision de Yannis du 26/11/2026).
        """
        if not self._libre():
            return
        motif = montages.garde_formatage(
            self._devices, self._extras, nom, self._systeme, self._fstab, self._crypttab,
        )
        if motif:
            show_error(self, "Formatage refusé", motif)
            return
        disque = next(d for d in self._devices if d.name == nom)
        # Disque chiffré et verrouillé : l'appli ne voit pas son système de
        # fichiers, donc pas non plus si une ligne de fstab le vise. Les lignes
        # « orphelines » sont montrées, et la saisie du nom devient obligatoire.
        douteuses = montages.lignes_peut_etre_du_disque(
            self._devices, self._extras, nom, self._fstab)
        saisie_nom = renforce or bool(douteuses)
        # `chiffre_impose` : la carte de transfert prépare un disque en clair
        # (un remplacement ne sait pas déclarer un volume chiffré).
        chiffre = (self._choisir_chiffrement() if chiffre_impose is None
                   else chiffre_impose)
        if chiffre is None:
            return
        etiquette, ok = QInputDialog.getText(
            self, "Formater le disque",
            "Étiquette du disque (un nom court, lisible dans lsblk) :",
            QLineEdit.Normal, montages.ETIQUETTE_PAR_DEFAUT,
        )
        if not ok:
            return
        try:
            etiquette = montages.valider_etiquette(etiquette)
            # Nom de volume libre : ni celui du disque de sauvegarde, ni un
            # volume déjà ouvert (deux disques à l'étiquette « donnees » le
            # partageaient). La garde serveur le revérifie avant d'effacer.
            mapper = montages.mapper_donnees(etiquette, self._mapper_sauvegarde(),
                                             montages.mappers_ouverts(self._devices))
            formater = montages.build_formater_cmd(
                disque.path, disque.size, disque.serial, etiquette, chiffre,
                mapper if chiffre else "",
                montages.uuids_du_disque(self._devices, nom),
            )
        except montages.ErreurMontage as exc:
            show_error(self, "Formatage refusé", str(exc))
            return
        point = self._demander_point(disque, "Où monter le disque formaté ?")
        if point is None:
            return

        source = f"/dev/mapper/{mapper}" if chiffre else disque.path
        effacement = _Etape("effacement et formatage", formater, timeout=900)
        if renforce:
            # Le disque de sauvegarde est effacé dès cette étape réussie : les
            # réglages qui le désignent sont oubliés tout de suite, même si une
            # étape plus loin échoue.
            effacement.apres = lambda _r: self._oublier_disque_sauvegarde()
        etapes = [effacement]
        if chiffre:
            etapes += [
                # L'UUID LUKS est retenu JUSTE APRÈS le chiffrement (relecture
                # du 26/11/2026) : si une étape suivante échoue, le disque reste
                # reconnu comme disque de DONNÉES chiffré, avec ses boutons
                # Déverrouiller / Verrouiller — et non présumé « de sauvegarde ».
                _Etape("lecture de l'identifiant du chiffrement",
                       build_luksuuid_cmd(disque.path), apres=self._noter_luks_donnees),
                _Etape("ouverture du volume chiffré",
                       montages.build_ouvrir_chiffre_cmd(disque.path, mapper)),
                _Etape("formatage ext4 du volume",
                       montages.build_mkfs_volume_cmd(mapper, etiquette), timeout=900),
            ]
        etapes += [
            _Etape("création du dossier", montages.build_mkdir_point_cmd(point)),
            _Etape("vérification que le dossier est libre",
                   montages.build_point_libre_cmd(point)),
            _Etape("montage", montages.build_mount_volume_cmd(source, point)),
        ]
        utilisateur = ""
        try:
            utilisateur = str(self._config.get("user") or "")
        except KeyError:
            pass
        if utilisateur:
            # mkfs laisse la racine du disque à root : sans ce chown, un compte
            # SSH non-root ne peut rien y écrire (leçon du 12/09/2026).
            etapes.append(_Etape("droits du compte SSH",
                                 montages.build_chown_point_cmd(point, utilisateur)))

        contenu = "\n".join(f"  • {ligne}" for ligne in montages.resume_contenu(
            self._devices, self._extras, nom))
        facon = "CHIFFRÉ (LUKS2) puis formaté en ext4" if chiffre else "formaté en ext4 (en clair)"
        description = (
            f"{disque.path} ({_taille_fr(disque.size)}"
            f"{', ' + disque.model if disque.model else ''}) va être ENTIÈREMENT "
            f"EFFACÉ, puis {facon}, étiquette « {etiquette} », et monté sur {point}.\n\n"
            f"Ce qui sera perdu :\n{contenu}\n\n"
            "La commande revérifie sur le serveur, juste avant d'effacer, que c'est "
            "bien ce disque (taille, numéro de série) et que rien n'y est monté."
        )
        if douteuses:
            lignes = "\n".join(f"  • ligne {l.index + 1} : {l.source} → {l.point}"
                               for l in douteuses)
            description += (
                "\n\n⚠ Ce disque est chiffré et verrouillé : l'appli ne voit pas son "
                "contenu, donc pas non plus s'il est déclaré au démarrage. Ces lignes "
                f"de /etc/fstab visent un disque introuvable :\n{lignes}\n"
                "Si l'une d'elles est à ce disque, retirez-la ensuite du démarrage "
                "(sur la carte de son point de montage) : elle viserait un disque "
                "disparu."
            )
        if renforce:
            description = (
                "⚠ CE DISQUE EST ATTENDU COMME DISQUE DE SAUVEGARDE : le formater "
                "efface toutes les sauvegardes qu'il contient. Les sauvegardes vers "
                "lui échoueront ensuite tant qu'une nouvelle destination n'est pas "
                "préparée (page Sauvegardes, onglet Destination).\n\n" + description
            )
        if not confirm_action(self, "Formater le disque", description,
                              "\n".join(e.cmd for e in etapes), danger=True):
            return
        if saisie_nom:
            saisie, ok = QInputDialog.getText(
                self, "Dernière confirmation",
                f"Pour confirmer, tapez le nom du disque à effacer ({disque.name}) :",
            )
            if not ok or " ".join(saisie.split()).lower() != disque.name.lower():
                if ok:
                    show_error(self, "Formatage annulé",
                               "Le nom tapé ne correspond pas : rien n'a été fait.")
                return
        if chiffre:
            phrase = self._demander_passphrase("Chiffrer le disque", confirmer=True)
            if phrase is None:
                return
            # Chiffrement (étape 0) et ouverture (étape 2) lisent la passphrase.
            etapes[0].entree = phrase
            etapes[2].entree = phrase

        def fini():
            self._evenement(
                f"Disque {nom} formaté ({'chiffré' if chiffre else 'en clair'}) "
                f"et monté sur {point}", "reussite")
            # Enchaîner sur « Rendre permanent » dès que la relecture a donné
            # l'UUID du nouveau système de fichiers ; la carte de transfert
            # choisit sa propre suite (`apres_formatage(point, source)`).
            if apres_formatage is not None:
                self._apres_lecture = lambda: apres_formatage(point, source)
            else:
                self._apres_lecture = lambda: self._proposer_permanent(source)

        self._executer(etapes, "Formatage du disque", fini,
                       lambda: self._evenement(f"Échec du formatage de {nom}", "probleme"))

    def _mapper_sauvegarde(self) -> str:
        try:
            return noms_disque_sauvegarde(self._config).mapper
        except KeyError:
            return ""

    def _noter_luks_donnees(self, resultat):
        """Retient l'UUID LUKS lu juste après le chiffrement : c'est ce qui
        distingue un disque de DONNÉES chiffré d'un disque de sauvegarde chiffré
        (rôle « données », gestes Déverrouiller / Verrouiller). Sans secret."""
        uuid = (resultat.stdout or "").strip().splitlines()
        if resultat.exit_code != 0 or not uuid:
            return
        self._config.set(montages.CLE_DONNEES_CHIFFRES,
                         montages.ajouter_luks_donnees(self._config, uuid[0]))

    def _oublier_disque_sauvegarde(self):
        """Le disque de sauvegarde vient d'être effacé ici : on oublie ce qui le
        désignait (périphérique attendu, UUID LUKS), pour qu'aucune page ne le
        prenne encore pour la destination des sauvegardes. Le TYPE de
        destination (disque externe) est gardé : les sauvegardes échouent alors
        franchement (« disque absent ») au lieu de partir ailleurs sans le dire."""
        for cle in ("backup_target_source", "crypt_luks_uuid"):
            try:
                self._config.set(cle, "")
            except Exception:  # noqa: BLE001 — réglage absent : rien à oublier
                pass
        self._evenement(
            "Disque de sauvegarde reformaté : destination des sauvegardes à refaire "
            "(Sauvegardes → Où vont les copies)", "probleme")

    # --------------------------------------- disque de données chiffré
    def _bloc_chiffre(self, boite, disque):
        """Disque chiffré par l'appli : verrouillé (déverrouiller, formater) ou
        ouvert (son volume se gère comme n'importe quel disque de données)."""
        from modules.disque import luks_source

        ouvert = montages.volume_chiffre_ouvert(self._devices, disque.name)
        if ouvert is None:
            boite.addWidget(self._ligne_verdict(
                "warning",
                "Chiffré et verrouillé : son contenu reste inaccessible tant qu'on "
                "ne le déverrouille pas — à refaire après chaque redémarrage du "
                "serveur. Les applications qui l'utilisent écrivent sinon dans un "
                "dossier vide.",
            ))
            actions_widget = QWidget()
            actions = FlowLayout(actions_widget, marge=0, espacement=8)
            if luks_source(self._devices, disque.name) is not None:
                actions.addWidget(self._bouton(
                    "Déverrouiller…", "primary",
                    lambda _=False, d=disque: self._deverrouiller(d),
                ))
            actions.addWidget(self._bouton(
                "Formater…", "danger",
                lambda _=False, n=disque.name: self._formater(n, renforce=False),
            ))
            boite.addWidget(actions_widget)
            return
        boite.addWidget(self._ligne_verdict(
            "info", f"Chiffré, déverrouillé : volume ouvert {ouvert.path}.",
        ))
        self._bloc_volume(boite, disque, ouvert, True)
        if not ouvert.mountpoint:
            actions_widget = QWidget()
            actions = FlowLayout(actions_widget, marge=0, espacement=8)
            actions.addWidget(self._bouton(
                "Verrouiller", "secondary",
                lambda _=False, v=ouvert: self._verrouiller(v),
            ))
            boite.addWidget(actions_widget)

    def _deverrouiller(self, disque):
        from modules.disque import luks_source

        if not self._libre():
            return
        source = luks_source(self._devices, disque.name)
        if source is None:
            return
        label = (self._extras.get(source.name) or {}).get("label", "")
        try:
            # Jamais le nom d'un volume déjà ouvert (deux disques de même
            # étiquette) : l'ouverture échouerait.
            mapper = montages.mapper_donnees(label or disque.name, self._mapper_sauvegarde(),
                                             montages.mappers_ouverts(self._devices))
            cmd = montages.build_ouvrir_chiffre_cmd(source.path, mapper)
        except montages.ErreurMontage as exc:
            show_error(self, "Déverrouillage impossible", str(exc))
            return
        if not confirm_action(
            self, "Déverrouiller le disque",
            f"Ouvrir le disque chiffré {source.path} sous /dev/mapper/{mapper}.\n\n"
            "La passphrase est envoyée sur l'entrée standard, jamais dans la "
            "commande. Ensuite, s'il est déclaré au démarrage : « Monter "
            "maintenant » sur sa carte.",
            cmd,
        ):
            return
        phrase = self._demander_passphrase("Déverrouiller le disque", confirmer=False)
        if phrase is None:
            return
        self._executer(
            [_Etape("déverrouillage", cmd, entree=phrase)], "Déverrouillage",
            lambda: self._evenement(f"Disque {disque.name} déverrouillé", "info"),
            lambda: self._evenement(f"Échec du déverrouillage de {disque.name}", "probleme"),
        )

    def _verrouiller(self, volume):
        if not self._libre():
            return
        try:
            cmd = montages.build_fermer_chiffre_cmd(volume.name)
        except montages.ErreurMontage as exc:
            show_error(self, "Verrouillage impossible", str(exc))
            return
        if not confirm_action(
            self, "Verrouiller le disque",
            f"Refermer le volume chiffré {volume.path} : son contenu redevient "
            "illisible jusqu'au prochain déverrouillage.", cmd,
        ):
            return
        self._executer(
            [_Etape("verrouillage", cmd)], "Verrouillage",
            lambda: self._evenement(f"Volume {volume.name} verrouillé", "info"),
        )

    def _proposer_permanent(self, chemin: str):
        volume = next((d for d in self._devices if d.path == chemin), None)
        disque = volume
        if volume is None or not volume.mountpoint or not volume.uuid:
            return
        reponse = QMessageBox.question(
            self, "Disque préparé",
            f"{chemin} est prêt et monté sur {volume.mountpoint}, pour cette "
            "session.\n\nLe déclarer maintenant au démarrage, pour qu'il revienne "
            "tout seul après un redémarrage ?",
        )
        if reponse == QMessageBox.Yes:
            self._rendre_permanent(disque, volume)

    # ------------------------------------------------ exécution en série
    def _executer(self, etapes, titre, on_fini=None, on_echec=None, avec_detail=False):
        """Enchaîne les étapes ; s'arrête à la première erreur, en la disant."""
        if not amorcer_sudo(self, [e.cmd for e in etapes], self._ssh):
            self._rendre()
            return
        self._occupe = True
        self._suite(list(etapes), titre, on_fini, on_echec, avec_detail)

    def _suite(self, etapes, titre, on_fini, on_echec, avec_detail):
        if not etapes:
            self._occupe = False
            self._statut.setText(f"{titre} : terminé.")
            if on_fini is not None:
                on_fini()
            self.rafraichir()
            return
        etape = etapes.pop(0)
        self._statut.setText(f"{titre} : {etape.libelle}…")
        a_lancer, entree = preparer_sudo(self, etape.cmd, self._ssh,
                                         entree_programme=etape.entree)
        if a_lancer is None:
            self._occupe = False
            self._statut.setText(f"{titre} : annulé.")
            self.rafraichir()
            return

        def fait(resultat):
            if resultat.exit_code != 0:
                self._occupe = False
                self._statut.setText(f"{titre} : échec à l'étape « {etape.libelle} ».")
                if avec_detail and on_echec is not None:
                    on_echec(etape, resultat)
                else:
                    show_error(
                        self, f"{titre} : échec",
                        f"L'étape « {etape.libelle} » a échoué ; les suivantes n'ont "
                        "pas été lancées.\n\n"
                        + (resultat.stderr.strip() or f"Code de retour {resultat.exit_code}."),
                    )
                    if on_echec is not None:
                        on_echec()
                self.rafraichir()
                return
            if callable(etape.apres):
                try:
                    etape.apres(resultat)
                except Exception:  # noqa: BLE001 — ne jamais casser la suite
                    pass
            self._suite(etapes, titre, on_fini, on_echec, avec_detail)

        self._ssh.run_async(a_lancer, fait, timeout=etape.timeout,
                            input_data=entree, resume=etape.resume)

    def _evenement(self, titre: str, niveau: str):
        evenement = getattr(self._services, "evenement", None)
        if callable(evenement):
            evenement(_SOURCE_HISTORIQUE, titre, niveau)


def _echapper(texte: str) -> str:
    return (texte or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
