"""tests/test_presentation_etape.py — ce que l'écran « Dérouler » dit d'une étape.

Logique pure (`core/presentation_etape.py`), sans Qt : situation, pastilles, ruban
d'action. Un test parcourt aussi TOUS les parcours livrés : aucune étape ne doit
laisser le ruban muet.
"""
from __future__ import annotations

from core.parcours import BlocAColler, Commande, Etape, Etat, charger_tous_les_parcours
from core.presentation_etape import (
    LIGNES_RUBAN_MAX,
    pastilles_etape,
    ruban_action,
    situation_etape,
    texte_brut,
)


def _etape(etape_id="e", **kw) -> Etape:
    return Etape(etape_id=etape_id, titre=kw.pop("titre", etape_id), explication="x", **kw)


# ----------------------------------------------------------------- situation
def test_situation_chapitre_et_rang():
    etapes = [
        _etape("a", section="Premier chapitre"),
        _etape("b"),
        _etape("c", section="Second chapitre"),
        _etape("d"),
    ]
    assert situation_etape(etapes, "a").texte() == "Premier chapitre · étape 1 sur 4"
    # Un chapitre vaut jusqu'au prochain : « b » est encore dans le premier.
    assert situation_etape(etapes, "b").section == "Premier chapitre"
    assert situation_etape(etapes, "d").texte() == "Second chapitre · étape 4 sur 4"


def test_situation_sans_chapitre_et_inconnue():
    etapes = [_etape("a"), _etape("b")]
    assert situation_etape(etapes, "b").texte() == "Étape 2 sur 2"
    assert situation_etape(etapes, "zzz") is None


# ----------------------------------------------------------------- pastilles
def test_pastilles_qui_agit_et_prudence():
    assert pastilles_etape(_etape()) == ("L'appli le fait",)
    assert pastilles_etape(_etape(type="manuelle")) == ("À faire vous-même",)
    assert pastilles_etape(_etape(type="speciale", action_id="x")) == ("Geste guidé par l'appli",)
    assert pastilles_etape(_etape(optionnelle=True, sensible=True)) == (
        "L'appli le fait", "Facultative", "Vous confirmerez avant",
    )


# ------------------------------------------------------------------- ruban
def test_texte_brut_retire_liens_gras_et_code():
    assert texte_brut("Installe le [dépôt](lexique:depot) avec **apt** : `apt-get`") == (
        "Installe le dépôt avec apt : apt-get"
    )


def test_ruban_a_faire_reprend_les_legendes():
    etape = _etape(commandes=(Commande("sudo mkdir -p /x", legende="Crée le dossier."),))
    ruban = ruban_action(etape, Etat.A_FAIRE, ["Crée le dossier."], "Suite")
    assert ruban.titre == "Exécuter va :"
    assert ruban.lignes == ("Crée le dossier.",)
    assert ruban.principal == "executer"


def test_ruban_commande_sans_legende_renvoie_sans_recopier_la_commande():
    etape = _etape(commandes=(Commande("sudo rm_secret_cmd"),))
    ruban = ruban_action(etape, Etat.NON_VERIFIEE, [""], None)
    assert "rm_secret_cmd" not in " ".join(ruban.lignes)
    assert ruban.lignes == ("Lance la commande 1 (voir l'onglet des commandes).",)


def test_ruban_borne_les_lignes_et_dit_combien_restent():
    cmds = tuple(Commande(f"echo {i}", legende=f"Fait {i}.") for i in range(6))
    ruban = ruban_action(_etape(commandes=cmds), Etat.A_FAIRE, [c.legende for c in cmds], None)
    assert len(ruban.lignes) == LIGNES_RUBAN_MAX
    assert ruban.lignes[-1] == (
        "… et 4 autres commandes (voir l'onglet « Ce que l'appli va faire »)."
    )


def test_ruban_sensible_previent_de_la_confirmation():
    etape = _etape(sensible=True, commandes=(Commande("echo", legende="Fait."),))
    ruban = ruban_action(etape, Etat.A_FAIRE, ["Fait."], None)
    assert ruban.lignes[-1] == "Une confirmation vous sera demandée avant."


def test_ruban_echec_propose_de_relancer():
    etape = _etape(commandes=(Commande("echo", legende="Fait."),))
    assert ruban_action(etape, Etat.ECHOUEE, ["Fait."], None).titre == "Relancer va :"


def test_ruban_manuelle_pousse_a_cocher():
    ruban = ruban_action(_etape(type="manuelle"), Etat.A_FAIRE, [], "Suite")
    assert ruban.principal == "cocher"
    assert ruban.lignes[-1] == "Puis cliquez « C'est fait »."
    avec_blocs = _etape(type="manuelle", blocs=(BlocAColler("a.yaml", "x"),))
    assert "blocs" in ruban_action(avec_blocs, Etat.A_FAIRE, [], None).lignes[0]


def test_ruban_etape_terminee_met_en_avant_la_suivante():
    etape = _etape(commandes=(Commande("echo", legende="Fait."),))
    for etat in (Etat.REUSSIE, Etat.DEJA_FAIT, Etat.COCHEE, Etat.PASSEE, Etat.NON_CONCERNEE):
        ruban = ruban_action(etape, etat, ["Fait."], "Étape deux")
        assert ruban.principal == "suivant"
        assert ruban.lignes[-1] == "Prochaine étape : Étape deux"
    derniere = ruban_action(etape, Etat.REUSSIE, ["Fait."], None)
    assert derniere.principal == "aucun"
    assert derniere.lignes == ("C'était la dernière étape.",)


def test_ruban_en_cours_ne_propose_aucun_bouton():
    etape = _etape(commandes=(Commande("echo", legende="Fait."),))
    ruban = ruban_action(etape, Etat.EN_COURS, ["Fait."], "Suite")
    assert ruban.principal == "aucun"
    assert ruban.lignes == ("Fait.",)


# ------------------------------------------------- tous les parcours livrés
def test_aucune_etape_livree_ne_laisse_le_ruban_muet():
    for parcours, _etat, _checks in charger_tous_les_parcours():
        for numero, etape in enumerate(parcours.etapes, start=1):
            legendes = [c.legende for c in etape.commandes]
            for etat in (Etat.A_FAIRE, Etat.ECHOUEE, Etat.EN_COURS, Etat.REUSSIE):
                ruban = ruban_action(etape, etat, legendes, "Suite")
                assert ruban.titre, (parcours.parcours_id, etape.etape_id, etat)
                if etat != Etat.EN_COURS:
                    assert ruban.lignes, (parcours.parcours_id, etape.etape_id, etat)
            assert pastilles_etape(etape)
            assert situation_etape(parcours.etapes, etape.etape_id).numero == numero


# --------------------------------------------------------------- chapitres
def test_chapitres_regroupent_les_etapes_comme_la_liste():
    from core.presentation_etape import chapitres

    etapes = [
        _etape("a"),                                  # avant tout chapitre
        _etape("b", section="Premier"),
        _etape("c"),
        _etape("d", section="Second"),
        _etape("e", section="Second"),                # même chapitre : pas de coupure
    ]
    groupes = chapitres(etapes)
    assert [(g.titre, g.etape_ids) for g in groupes] == [
        ("", ("a",)),
        ("Premier", ("b", "c")),
        ("Second", ("d", "e")),
    ]


def test_chapitres_parcours_sans_chapitre_donne_un_seul_groupe():
    from core.presentation_etape import chapitres

    assert [len(g.etape_ids) for g in chapitres([_etape("a"), _etape("b")])] == [2]
    assert chapitres([]) == []


def test_chapitres_couvrent_chaque_etape_livree_une_fois():
    from core.presentation_etape import chapitres

    for parcours, _etat, _checks in charger_tous_les_parcours():
        ids = [i for g in chapitres(parcours.etapes) for i in g.etape_ids]
        assert ids == [e.etape_id for e in parcours.etapes], parcours.parcours_id


# ======================================================================
#   Écran d'étape refait (24/12/2026) : barre d'action, chapitres, largeur
# ======================================================================
from core.presentation_etape import (  # noqa: E402
    CONSIGNE_SANS_CONNEXION,
    Chapitre,
    Enchainement,
    SEUIL_LEXIQUE_A_DROITE,
    SEUIL_RAIL,
    agencement,
    barre_action,
    etape_cible_du_chapitre,
    premiere_phrase,
    prochain_arret,
    segments_chapitres,
    titre_sans_numero,
)


def _roles(barre):
    return [b.role for b in barre.boutons]


def _cmd(legende="Fait le travail."):
    return (Commande("echo", legende=legende),)


# ------------------------------------------------------- barre d'action
def test_barre_a_faire_executer_est_le_seul_bouton_plein():
    barre = barre_action(_etape(commandes=_cmd()), Etat.A_FAIRE, legendes=["Fait le travail."],
                         titre_suivante="Suite")
    assert barre.mode == "a_faire"
    assert _roles(barre) == ["verifier", "executer"]
    assert barre.principal().role == "executer"
    assert barre.resume == "Exécuter va : Fait le travail"


def test_barre_facultative_et_sensible():
    etape = _etape(commandes=_cmd(), optionnelle=True, sensible=True)
    barre = barre_action(etape, Etat.NON_VERIFIEE, legendes=["Fait le travail."])
    assert _roles(barre) == ["passer", "verifier", "executer"]
    assert barre.boutons[0].style == "discret"
    # Sensible : « … » annonce la confirmation, comme ailleurs dans l'appli.
    assert barre.principal().libelle == "Exécuter…"
    assert "confirmation" in barre.detail


def test_barre_manuelle_c_est_fait_remplace_la_case():
    etape = _etape(type="manuelle", aide_echec="x", check="test -f /x")
    barre = barre_action(etape, Etat.A_FAIRE, aide_echec=True, titre_suivante="Suite")
    assert _roles(barre) == ["echec_manuelle", "verifier", "cocher"]
    assert barre.principal().libelle == "C'est fait"
    sans_aide = barre_action(_etape(type="manuelle"), Etat.A_FAIRE)
    assert _roles(sans_aide) == ["cocher"]


def test_barre_en_cours_avec_les_legendes_et_arreter_grise_par_defaut():
    barre = barre_action(_etape(commandes=_cmd()), Etat.EN_COURS, legendes=["Fait le travail."])
    assert barre.mode == "en_cours"
    assert _roles(barre) == ["arreter"] and not barre.boutons[0].actif
    assert barre.principal() is None
    assert barre.resume.startswith("En cours · Fait le travail")


def test_barre_en_cours_commande_k_sur_n_et_arreter():
    barre = barre_action(_etape(commandes=_cmd()), Etat.EN_COURS, legendes=["Fait le travail."],
                         commande=(2, 3, "Installe Docker."), arret="possible")
    assert barre.resume == "Commande 2 sur 3 · Installe Docker"
    assert _roles(barre) == ["arreter"] and barre.boutons[0].actif
    assert barre.boutons[0].style == "secondaire"
    sans_legende = barre_action(_etape(commandes=_cmd()), Etat.EN_COURS, commande=(1, 2, ""))
    assert sans_legende.resume == "Commande 1 sur 2"


def test_arreter_grise_pendant_la_verification_avec_explication():
    barre = barre_action(_etape(commandes=_cmd()), Etat.EN_COURS, arret="verification")
    bouton = barre.boutons[0]
    assert bouton.role == "arreter" and not bouton.actif
    assert bouton.info == "Vérification en cours, quelques secondes."
    speciale = barre_action(_etape(commandes=_cmd()), Etat.EN_COURS, arret="impossible")
    assert not speciale.boutons[0].actif and "attendez sa fin" in speciale.boutons[0].info


def test_arreter_sur_stdin_dit_honnetement_la_limite():
    bouton = barre_action(_etape(commandes=_cmd()), Etat.EN_COURS, arret="sans_coupure").boutons[0]
    assert bouton.actif
    assert "peut aller à son terme" in bouton.info and "les suivantes ne partiront pas" in bouton.info


def test_arreter_vise_l_etape_en_cours_depuis_une_autre_etape():
    barre = barre_action(_etape(commandes=_cmd()), Etat.A_FAIRE, arret="possible",
                         en_cours_ailleurs="Installer Docker")
    assert _roles(barre)[0] == "arreter" and barre.boutons[0].actif
    assert "« Installer Docker »" in barre.boutons[0].info
    assert barre.principal().role == "executer"
    # Rien ne tourne ailleurs : pas de bouton.
    assert "arreter" not in _roles(barre_action(_etape(commandes=_cmd()), Etat.A_FAIRE))


def test_enchainement_dit_aussi_la_commande():
    ench = Enchainement(2, 5, None)
    barre = barre_action(_etape(commandes=_cmd()), Etat.EN_COURS, enchainement=ench,
                         commande=(1, 3, "Télécharge"))
    assert barre.resume.endswith("· commande 1 sur 3 · Télécharge")
    assert _roles(barre) == ["arreter_enchainement"]


def test_barre_reussie_bilan_en_une_ligne_et_suivante_en_vert():
    barre = barre_action(_etape(commandes=_cmd()), Etat.REUSSIE,
                         titre_suivante="Régler le fuseau",
                         bilan="Ubuntu est à jour. Redémarrez plus tard.")
    assert barre.mode == "en_place" and barre.icone == "✓"
    assert barre.resume == "C'est en place. Ubuntu est à jour."
    assert _roles(barre) == ["copier_bilan", "suivant"]
    assert barre.principal().libelle == "Étape suivante : Régler le fuseau"
    assert barre.principal().style == "succes"
    assert "Redémarrez plus tard." in barre.detail


def test_barre_derniere_etape_le_dit_et_n_a_pas_de_suivante():
    barre = barre_action(_etape(commandes=_cmd()), Etat.DEJA_FAIT)
    assert barre.resume.startswith("Déjà en place sur ce serveur.")
    assert barre.resume.endswith("C'était la dernière étape.")
    assert barre.principal() is None


def test_barre_cochee_permet_d_annuler():
    barre = barre_action(_etape(type="manuelle"), Etat.COCHEE, titre_suivante="Suite")
    assert _roles(barre) == ["decocher", "suivant"]


def test_barre_echec_raison_aide_et_reessayer():
    etape = _etape(commandes=_cmd(), sensible=True)
    barre = barre_action(etape, Etat.ECHOUEE, aide_echec=True, raison="Permission refusée")
    assert barre.mode == "echouee" and barre.icone == "!"
    assert barre.resume == "Échec · Permission refusée"
    assert _roles(barre) == ["lire_aide", "reessayer"]
    assert barre.principal().libelle == "Réessayer…"
    sans_raison = barre_action(_etape(commandes=_cmd()), Etat.ECHOUEE)
    assert "activité du serveur" in sans_raison.resume
    # Étape manuelle en échec : on ne « réessaie » pas un geste fait à la main.
    manuelle = barre_action(_etape(type="manuelle"), Etat.ECHOUEE, aide_echec=True)
    assert manuelle.principal().role == "cocher"


def test_barre_enchainement_prime_sur_tout():
    ench = Enchainement(rang=2, total=5, arret="Installer Ubuntu")
    barre = barre_action(_etape(commandes=_cmd()), Etat.EN_COURS, enchainement=ench)
    assert barre.mode == "enchainement"
    assert barre.resume == ("Enchaînement · étape 2 sur 5 · prochain arrêt : Installer Ubuntu")
    assert _roles(barre) == ["arreter_enchainement"]
    jusqu_au_bout = barre_action(_etape(), Etat.A_FAIRE, enchainement=Enchainement(1, 1, None))
    assert jusqu_au_bout.resume.endswith("prochain arrêt : fin du parcours")


def test_barre_sans_connexion_grise_les_actions():
    barre = barre_action(_etape(commandes=_cmd()), Etat.NON_VERIFIEE, connecte=False)
    assert barre.mode == "sans_connexion"
    assert barre.resume == CONSIGNE_SANS_CONNEXION
    # Seul « Se connecter » reste actif : il ouvre la connexion des parcours.
    assert [b.role for b in barre.boutons if b.actif] == ["connecter"]
    assert not any(b.actif for b in barre.boutons if b.role != "connecter")
    # Étape manuelle du début : on peut lire la suivante, si elle est lisible.
    lisible = barre_action(_etape(type="manuelle"), Etat.NON_VERIFIEE, connecte=False,
                           titre_suivante="Première connexion")
    assert lisible.principal().role == "suivant" and lisible.principal().actif
    bloquee = barre_action(_etape(type="manuelle"), Etat.NON_VERIFIEE, connecte=False,
                           titre_suivante="Mettre à jour", suivante_lisible=False)
    assert not bloquee.principal().actif
    assert bloquee.resume == CONSIGNE_SANS_CONNEXION


def test_toutes_les_etapes_livrees_ont_au_plus_un_bouton_plein():
    for parcours, _etat, _checks in charger_tous_les_parcours():
        for etape in parcours.etapes:
            legendes = [c.legende for c in etape.commandes]
            for etat in Etat:
                for connecte in (True, False):
                    barre = barre_action(
                        etape, etat, legendes=legendes, titre_suivante="Suite",
                        connecte=connecte, bilan=etape.bilan, aide_echec=bool(etape.aide_echec),
                    )
                    pleins = [b for b in barre.boutons if b.style in ("principal", "succes")]
                    assert len(pleins) <= 1, (parcours.parcours_id, etape.etape_id, etat)
                    assert barre.resume, (parcours.parcours_id, etape.etape_id, etat)
                    assert "\n" not in barre.resume
                    # Une commande brute n'apparaît jamais dans la ligne de résumé.
                    for commande in etape.commandes:
                        if len(commande.shell) > 30:
                            assert commande.shell not in barre.resume


def test_premiere_phrase():
    assert premiere_phrase("Le **pare-feu** est actif. Le reste suit.") == "Le pare-feu est actif."
    assert premiere_phrase("Sans point final") == "Sans point final"
    # Un point dans un nom de fichier n'est pas une fin de phrase.
    assert premiere_phrase("Fichier /etc/ssh/sshd_config.d écrit. Ensuite…") == (
        "Fichier /etc/ssh/sshd_config.d écrit."
    )


# ------------------------------------------------------------ chapitres
def _etats(**kw):
    return {eid: etat for eid, etat in kw.items()}


def test_segments_comptent_le_fait_et_marquent_le_courant():
    chaps = [Chapitre("A", ("a1", "a2")), Chapitre("B", ("b1", "b2", "b3"))]
    etats = _etats(a1=Etat.DEJA_FAIT, a2=Etat.REUSSIE, b1=Etat.COCHEE, b2=Etat.PASSEE)
    segs = segments_chapitres(chaps, etats, "b2")
    assert [(s.titre, s.fait, s.total, s.courant) for s in segs] == [
        ("A", 2, 2, False), ("B", 1, 3, True),
    ]
    # Aucune étape affichée : aucun chapitre courant.
    assert not any(s.courant for s in segments_chapitres(chaps, {}, None))


def test_clic_sur_un_chapitre_mene_a_la_premiere_etape_qui_attend():
    chap = Chapitre("B", ("b1", "b2", "b3"))
    etats = _etats(b1=Etat.DEJA_FAIT, b2=Etat.NON_CONCERNEE, b3=Etat.A_FAIRE)
    assert etape_cible_du_chapitre(chap, etats) == "b3"
    # Tout est réglé : retour au début du chapitre, pour relire.
    tout = _etats(b1=Etat.DEJA_FAIT, b2=Etat.PASSEE, b3=Etat.REUSSIE)
    assert etape_cible_du_chapitre(chap, tout) == "b1"
    # Rien de connu (sans connexion) : la première étape.
    assert etape_cible_du_chapitre(chap, {}) == "b1"


def test_les_chapitres_des_parcours_livres_couvrent_toutes_les_etapes():
    from core.presentation_etape import chapitres

    for parcours, _etat, _checks in charger_tous_les_parcours():
        chaps = chapitres(parcours.etapes)
        ids = [eid for c in chaps for eid in c.etape_ids]
        assert ids == [e.etape_id for e in parcours.etapes], parcours.parcours_id
        segs = segments_chapitres(chaps, {}, parcours.etapes[0].etape_id)
        assert sum(s.courant for s in segs) == 1, parcours.parcours_id


# ---------------------------------------------------------- enchaînement
def test_prochain_arret_saute_le_fait_et_s_arrete_sur_le_manuel():
    etapes = [
        _etape("a", commandes=_cmd()),
        _etape("b", commandes=_cmd()),
        _etape("m", titre="Coller la config", type="manuelle"),
        _etape("c", commandes=_cmd()),
    ]
    assert prochain_arret(etapes, {}, "a") == "Coller la config"
    # Étape manuelle déjà cochée : l'enchaînement ira jusqu'au bout.
    assert prochain_arret(etapes, _etats(m=Etat.COCHEE), "a") is None
    # On est déjà après l'étape manuelle.
    assert prochain_arret(etapes, {}, "m") is None


def test_prochain_arret_sur_un_second_serveur_non_connecte():
    etapes = [_etape("a", commandes=_cmd()),
              _etape("r", titre="Préparer le réplica", cible="replica", commandes=_cmd())]
    assert prochain_arret(etapes, {}, "a", second_connecte=False) == "Préparer le réplica"
    assert prochain_arret(etapes, {}, "a", second_connecte=True) is None


# ---------------------------------------------------------------- largeur
def test_agencement_une_seule_regle_la_largeur():
    etroit = agencement(824)
    assert not etroit.rail and not etroit.lexique_a_droite and not etroit.barre_complete
    assert etroit.taille_titre == 22
    moyen = agencement(SEUIL_RAIL)
    assert moyen.rail and not moyen.lexique_a_droite and moyen.barre_complete
    large = agencement(SEUIL_LEXIQUE_A_DROITE)
    assert large.rail and large.lexique_a_droite and large.taille_titre == 28
    # Plus large ne réduit jamais : chaque seuil ne fait qu'ajouter.
    precedent = agencement(0)
    for largeur in range(0, 2000, 50):
        courant = agencement(largeur)
        assert courant.taille_titre >= precedent.taille_titre
        assert courant.rail >= precedent.rail
        precedent = courant


def test_titre_sans_numero_d_ordre():
    assert titre_sans_numero("1 - Base saine (Ubuntu → serveur sécurisé)") == (
        "Base saine (Ubuntu → serveur sécurisé)"
    )
    assert titre_sans_numero("Accéder à ses services") == "Accéder à ses services"
    assert titre_sans_numero("2. Docker") == "Docker"


# ------------------------------------------- « C'est fait » et « Ignorer » (27/12/2026)
def test_manuelle_sans_connexion_dit_comment_cocher():
    """Constat de Yannis : « C'est fait » avait disparu, sans un mot. La
    connexion DES PARCOURS manquait (barre du haut), le reste de l'appli était
    connecté. La barre le dit et propose « Se connecter »."""
    from core.presentation_etape import CONSIGNE_COCHER_SANS_CONNEXION
    barre = barre_action(_etape(type="manuelle"), Etat.NON_VERIFIEE, connecte=False,
                         titre_suivante="Première connexion")
    assert _roles(barre) == ["connecter", "suivant"]
    assert CONSIGNE_COCHER_SANS_CONNEXION in barre.resume
    connectee = barre_action(_etape(type="manuelle"), Etat.NON_VERIFIEE, connecte=True)
    assert connectee.principal().role == "cocher"


def test_manuelle_facultative_peut_etre_ignoree():
    barre = barre_action(_etape(type="manuelle", optionnelle=True), Etat.NON_VERIFIEE)
    assert _roles(barre) == ["passer", "cocher"]
    assert barre.boutons[0].libelle == "Ignorer" and barre.boutons[0].style == "discret"
    obligatoire = barre_action(_etape(type="manuelle"), Etat.NON_VERIFIEE)
    assert "passer" not in _roles(obligatoire)
    executee = barre_action(_etape(commandes=_cmd(), optionnelle=True), Etat.A_FAIRE)
    assert executee.boutons[0].libelle == "Ignorer"
    # Une facultative en échec s'ignore aussi.
    echec = barre_action(_etape(commandes=_cmd(), optionnelle=True), Etat.ECHOUEE)
    assert "passer" in _roles(echec)


def test_etape_ignoree_distincte_d_une_faite_et_reversible():
    ignoree = barre_action(_etape(type="manuelle", optionnelle=True), Etat.PASSEE,
                           titre_suivante="Suite")
    assert ignoree.mode == "terminee"            # pas « en place » (vert)
    assert ignoree.resume.startswith("Étape ignorée.")
    assert "ne_plus_ignorer" in _roles(ignoree)
    faite = barre_action(_etape(type="manuelle"), Etat.COCHEE, titre_suivante="Suite")
    assert faite.mode == "en_place" and "ne_plus_ignorer" not in _roles(faite)
    # Sans connexion, rien à défaire.
    hors_ligne = barre_action(_etape(type="manuelle", optionnelle=True), Etat.PASSEE,
                              connecte=False)
    assert "ne_plus_ignorer" not in _roles(hors_ligne)


# ============================================================================
#            ONGLET SELON LE MOMENT (règle de Yannis, 02/01/2027)
# ============================================================================
from core.presentation_etape import onglet_du_moment

_TOUS = ["pourquoi", "commandes", "plus_loin", "echec"]


def test_onglet_ouverture_toujours_pourquoi():
    assert onglet_du_moment("ouverture", _TOUS, actuel="echec") == "pourquoi"
    # Sans « Pourquoi » : le premier onglet, jamais l'onglet lu avant.
    assert onglet_du_moment("ouverture", ["commandes", "echec"], actuel="echec") == "commandes"


def test_onglet_execution_reussite_echec():
    assert onglet_du_moment("execution", _TOUS, actuel="pourquoi") == "commandes"
    assert onglet_du_moment("execution", ["pourquoi", "blocs"], actuel="pourquoi") == "blocs"
    assert onglet_du_moment("reussite", _TOUS, actuel="commandes") == "plus_loin"
    assert onglet_du_moment("echec", _TOUS, actuel="commandes") == "echec"


def test_onglet_absent_on_reste_sur_l_onglet_lu():
    sans = ["pourquoi", "commandes"]
    assert onglet_du_moment("reussite", sans, actuel="commandes") == "commandes"
    assert onglet_du_moment("echec", sans, actuel="commandes") == "commandes"
    assert onglet_du_moment("reussite", sans, actuel=None) == "pourquoi"
    assert onglet_du_moment("reussite", [], actuel=None) is None
