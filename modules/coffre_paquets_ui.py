"""modules/coffre_paquets_ui.py — carte « Versions rapatriées » de la page
« Coffre hors-site » : ce que les rapatriements ont laissé sur le disque de
sauvegarde, avec la taille, et la suppression d'une version (confirmée).

Commandes et gardes : `core/coffre_paquets.py`. Jamais bloquant ; le disque
de sauvegarde est contrôlé avant chaque commande (débranché, son dossier vide
ferait croire qu'il n'y a rien).
"""
from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractItemView, QHeaderView, QPushButton, QTreeWidget, QTreeWidgetItem

from common_styles import apply_button_style_to_widget, get_table_style
from core import coffre_paquets as cp
from core import coffre_restic as cr
from core.backup_storage import destination_sauvegarde
from ui.helpers import FlowLayout, carte, confirm_action, texte_carte


class CartePaquetsRapatries:
    def __init__(self, page):
        self._page = page
        self._paquets: list[cp.PaquetRapatrie] = []
        self.widget = carte("Versions rapatriées")
        self.widget.layout().addWidget(texte_carte(
            "Copies lues dans le coffre et rangées sur le disque de sauvegarde, à restaurer "
            "depuis la page Restauration. Elles y restent tant que vous ne les "
            "supprimez pas. Une fois la restauration vérifiée, "
            "vous pouvez les retirer. Attention : le coffre efface les versions trop anciennes "
            "(durée de conservation des réglages), une copie d'ici peut donc être la dernière.",
            secondaire=True,
        ))
        self._texte = texte_carte("", secondaire=True)
        self.widget.layout().addWidget(self._texte)
        self._arbre = QTreeWidget(self.widget)
        self._arbre.setColumnCount(2)
        self._arbre.setHeaderLabels(["Version", "Taille"])
        self._arbre.setStyleSheet(get_table_style())
        self._arbre.setRootIsDecorated(False)
        self._arbre.setSelectionMode(QAbstractItemView.SingleSelection)
        entete = self._arbre.header()
        entete.setSectionResizeMode(0, QHeaderView.Stretch)
        entete.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self._arbre.setMinimumHeight(self._arbre.fontMetrics().lineSpacing() * 5)
        self._arbre.itemSelectionChanged.connect(page._maj_boutons)
        self.widget.layout().addWidget(self._arbre)
        self._arbre.setVisible(False)
        self._b_supprimer = QPushButton("Supprimer…", self.widget)
        self._b_supprimer.setToolTip(
            "Supprime la version rapatriée choisie du disque de sauvegarde. Ni le coffre, ni "
            "l'application ne sont touchés.")
        apply_button_style_to_widget(self._b_supprimer, "danger")
        self._b_supprimer.clicked.connect(self._supprimer)
        actions = FlowLayout()
        actions.addWidget(self._b_supprimer)
        self.widget.layout().addLayout(actions)

    # ------------------------------------------------------------- lecture
    def vider(self) -> None:
        """Connexion changée : cette liste est celle d'un autre serveur."""
        self._paquets = []
        self._arbre.clear()
        self._arbre.setVisible(False)
        self._texte.setText("")

    def maj_boutons(self, pret: bool) -> None:
        self._b_supprimer.setEnabled(
            pret and not self._page._etat.occupe and self._selection() is not None)

    def _selection(self):
        item = self._arbre.currentItem()
        nom = item.data(0, Qt.UserRole) if item is not None else None
        return next((p for p in self._paquets if p.nom == nom), None)

    def _disque_puis(self, suite, absent, perime=None) -> None:
        """`perime` : connexion changée pendant le contrôle. Un geste qui a
        occupé la page doit l'y libérer, sinon ses boutons restent grisés."""
        destination = destination_sauvegarde(self._page._services.config)
        generation = self._page._generation

        def apres(res):
            if generation != self._page._generation:
                if perime is not None:
                    perime()
                return   # réponse d'une connexion précédente
            suite(destination.dir) if res.exit_code == 0 else absent()

        if destination.check_cmd:
            self._page._ssh.run_async(destination.check_cmd, apres,
                                      resume="(contrôle du disque de sauvegarde)")
        else:
            suite(destination.dir)

    def rafraichir(self) -> None:
        def absent():
            self.vider()
            self._texte.setText("Le disque de sauvegarde n'est pas monté : liste indisponible.")

        def lister(dossier):
            try:
                commande = cp.build_lister_cmd(dossier)
            except ValueError as exc:
                self.vider()
                self._texte.setText(str(exc))
                return
            generation = self._page._generation
            self._page._ssh.run_async(
                commande, lambda res: self._sur_liste(res, generation),
                resume="(liste des versions rapatriées)")

        self._disque_puis(lister, absent)

    def _sur_liste(self, res, generation) -> None:
        if generation != self._page._generation:
            return
        choisi = self._selection()
        self.vider()
        if res.exit_code != 0:
            self._texte.setText("La liste des versions rapatriées n'a pas pu être lue.")
            self._page._maj_boutons()
            return
        self._paquets = cp.lire_liste(res.stdout)
        for paquet in self._paquets:
            ligne = QTreeWidgetItem([paquet.libelle, cr.taille_lisible(paquet.octets)])
            ligne.setData(0, Qt.UserRole, paquet.nom)
            self._arbre.addTopLevelItem(ligne)
            if choisi is not None and paquet.nom == choisi.nom:
                self._arbre.setCurrentItem(ligne)
        total = sum(p.octets for p in self._paquets)
        self._texte.setText(
            f"{len(self._paquets)} version(s), {cr.taille_lisible(total)} au total."
            if self._paquets else "Aucune version rapatriée sur ce serveur.")
        self._arbre.setVisible(bool(self._paquets))
        self._page._maj_boutons()

    # --------------------------------------------------------- suppression
    def _supprimer(self) -> None:
        page, paquet = self._page, self._selection()
        if paquet is None:
            return
        dossier = destination_sauvegarde(page._services.config).dir
        try:
            commande = cp.build_supprimer_cmd(dossier, paquet.nom)
        except ValueError as exc:
            page._noter("probleme", str(exc))
            return
        if not confirm_action(
            page, "Supprimer une version rapatriée",
            f"Supprime « {paquet.libelle} » ({cr.taille_lisible(paquet.octets)}) du disque de "
            "sauvegarde. C'est définitif pour cette copie.\n\n"
            "L'application et le coffre ne sont "
            "pas touchés. Vous pourrez la rapatrier de nouveau seulement si elle est encore "
            "au coffre : en cas de doute, annulez et cliquez d'abord sur « Lire les versions ». "
            "Vérifiez aussi qu'aucune restauration ne l'utilise en ce moment.",
            commande, danger=True,
        ):
            return
        page._occuper(True)

        def fin(message, niveau):
            page._occuper(False)
            page._noter(niveau, message)
            if niveau == "reussite":
                page._evenement(f"Version rapatriée supprimée : {paquet.libelle}", "info")
            page.refresh()

        def absent():
            fin("Le disque de sauvegarde n'est pas monté : rien n'a été supprimé.", "probleme")

        def perime():
            fin("La connexion a changé pendant le contrôle du disque : rien n'a été supprimé.",
                "probleme")

        def lancer(_dossier):
            page._ssh.run_async(
                commande, lambda res: fin(*cp.message_suppression(res.exit_code)),
                timeout=180, resume="(suppression d'une version rapatriée)")

        self._disque_puis(lancer, absent, perime)
