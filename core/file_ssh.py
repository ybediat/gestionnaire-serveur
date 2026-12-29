"""core/file_ssh.py — file d'attente unique de la connexion SSH (sans Qt ni réseau).

Le serveur accepte 10 commandes ouvertes à la fois par connexion (MaxSessions).
Tout ce qui en occupe une demande donc sa place ici : lectures automatiques,
gestes de l'utilisateur, suivis en direct et transferts de fichiers. Chaque
genre a son plafond, pour qu'il reste toujours de la place pour un clic.
"""
from __future__ import annotations

import threading
import time

# Genres de demande.
GESTE = "geste"     # commande demandée par une page ou un clic
AUTO = "auto"       # lecture automatique (sondage) : passe après tout le reste
LONG = "long"       # suivi en direct, console, installation, transfert SFTP

PLACES = 9          # sur 10 : une de marge
MAX_COMMANDES = 6   # GESTE + AUTO à la fois, pour ménager un petit serveur
MAX_AUTO = 3
MAX_LONG = 6        # laisse toujours 3 places aux commandes
# Une commande abandonnée, ou un refus du serveur, retire une place pendant ce
# temps : on ne sait pas quand elle se libère vraiment là-bas.
DUREE_PENALITE = 600.0
# Au-delà, les lectures automatiques s'arrêteraient et l'affichage se figerait
# sans un mot : mieux vaut essayer et montrer le refus du serveur.
MAX_PENALITES = 4


class Demande:
    """Une place demandée, puis occupée, puis rendue."""

    __slots__ = ("genre", "accorder", "occupee", "rendue")

    def __init__(self, genre: str, accorder):
        self.genre = genre
        self.accorder = accorder    # appelée (hors verrou) quand la place est prise
        self.occupee = False
        self.rendue = False


class FileSsh:
    """Distribue les places. Utilisable de n'importe quel thread."""

    def __init__(self, horloge=time.monotonic):
        self._horloge = horloge
        self._verrou = threading.Lock()
        self._attente: list[Demande] = []
        self._occupees: list[Demande] = []
        self._penalites: list[float] = []   # heures de fin
        self._ferme = False

    # ------------------------------------------------------------ demandes
    def demander(self, genre: str, accorder) -> Demande:
        """Met en file. `accorder()` est appelée dès qu'une place est prise,
        parfois tout de suite, dans le thread de celui qui libère la place."""
        demande = Demande(genre, accorder)
        with self._verrou:
            self._attente.append(demande)
        self._distribuer()
        return demande

    def attendre(self, genre: str, annule=None, prevenir=None) -> Demande | None:
        """Version bloquante (jamais dans le thread de l'interface).

        `annule()` vrai abandonne l'attente (None rendu). `prevenir()` est
        appelée une fois si l'attente dépasse une seconde.
        """
        pret = threading.Event()
        demande = self.demander(genre, pret.set)
        debut = self._horloge()
        while not pret.wait(0.1):
            if annule is not None and annule():
                self.rendre(demande)
                return None
            if prevenir is not None and self._horloge() - debut >= 1:
                prevenir()
                prevenir = None
        return demande

    def promouvoir(self, demande: Demande) -> None:
        """Une lecture automatique en attente intéresse maintenant un clic."""
        with self._verrou:
            if demande in self._attente:
                demande.genre = GESTE
        self._distribuer()

    def rendre(self, demande: Demande | None) -> None:
        """Libère la place, ou retire la demande encore en attente. Rejouable."""
        if demande is None:
            return
        with self._verrou:
            if demande.rendue:
                return
            demande.rendue = True
            for liste in (self._attente, self._occupees):
                if demande in liste:
                    liste.remove(demande)
        self._distribuer()

    # ------------------------------------------------------------- réglages
    def penaliser(self) -> None:
        """Une place est sans doute prise sur le serveur sans qu'on la tienne."""
        with self._verrou:
            self._penalites.append(self._horloge() + DUREE_PENALITE)
            del self._penalites[:-MAX_PENALITES]     # garde les plus récentes

    def oublier_penalites(self) -> None:
        """Connexion neuve : toutes les places du serveur sont libres."""
        with self._verrou:
            self._penalites.clear()
        self._distribuer()

    def fermer(self) -> None:
        """Sortie du programme : plus personne ne doit rester bloqué ici."""
        with self._verrou:
            self._ferme = True
        self._distribuer()

    def en_attente(self) -> int:
        with self._verrou:
            return len(self._attente)

    # --------------------------------------------------------- distribution
    def _peut_passer(self, genre: str) -> bool:
        if self._ferme:
            return True
        total = len(self._occupees)
        longs = sum(d.genre == LONG for d in self._occupees)
        autos = sum(d.genre == AUTO for d in self._occupees)
        commandes = total - longs
        maintenant = self._horloge()
        self._penalites = [fin for fin in self._penalites if fin > maintenant]
        places = PLACES - len(self._penalites)
        if genre == LONG:
            # Sans pénalité : un suivi attendrait sinon jusqu'à dix minutes.
            return longs < MAX_LONG and total < PLACES
        if genre == AUTO:
            # Laisse toujours une place libre pour un geste.
            return autos < MAX_AUTO and commandes < MAX_COMMANDES and total < places - 1
        # Deux commandes passent quoi qu'il arrive : mieux vaut un refus
        # expliqué qu'un clic qui attend sans fin.
        return commandes < 2 or (commandes < MAX_COMMANDES and total < places)

    def _distribuer(self) -> None:
        while True:
            with self._verrou:
                # Ordre d'arrivée, les lectures automatiques en dernier (tri stable).
                suivante = next(
                    (d for d in sorted(self._attente, key=lambda d: d.genre == AUTO)
                     if self._peut_passer(d.genre)), None)
                if suivante is None:
                    return
                self._attente.remove(suivante)
                suivante.occupee = True
                self._occupees.append(suivante)
            suivante.accorder()
