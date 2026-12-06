"""tests/test_diagnostic.py — le moteur d'interprétation et les parseurs (lot F).

Ces tests portent sur `core/diagnostic.py`, socle partagé des briques 31
(Dépannage) et 32 (Audit). Aucun Qt : on lit des fixtures et on vérifie des
verdicts.

C'est ici que passe la valeur des vingt fichiers « serveur malade / mal réglé »
de `fixtures/`. Le cadrage du 24/07/2026 (CLAUDE.md, §Mode fake) est explicite :
ces sorties valent bien davantage comme données de test que comme démo
cliquable. **Chaque fixture du jeu est donc lue par au moins un test de ce
fichier**, et produit le verdict attendu — c'est ce qui ne se dégrade pas avec
le temps, et c'est ce qui justifie de les avoir écrites.

Deux points sont testés plus sérieusement que les autres, parce que ce sont les
deux endroits où une erreur passerait inaperçue en production :

  * le **calcul des jours restants** d'un certificat, cas déjà expiré compris ;
  * la **règle cardinale du moteur** : un code retour non nul donne
    INDETERMINE, jamais « problème ».
"""
from datetime import datetime

import pytest

from core import diagnostic as dg
from tests.conftest import lire_fixture


# ============================================================================
#                      RÈGLE CARDINALE : LE CODE RETOUR
# ============================================================================
def test_code_retour_non_nul_donne_indetermine():
    """Une commande qui a échoué est un trou d'information, pas une panne.

    Le cas concret : `dmesg` refusé à un utilisateur non root, `journalctl`
    absent, `openssl` non installé. Annoncer « c'est probablement ça » parce
    qu'une commande manque enverrait chercher au mauvais endroit quelqu'un qui
    cherche déjà dans le noir.
    """
    verdict = dg.evaluer("dmesg: read kernel buffer failed: Operation not permitted", 1)
    assert verdict.etat == dg.INDETERMINE
    assert verdict.niveau == "info"


def test_le_code_retour_prime_sur_un_motif_de_probleme_present():
    """Même si le motif fautif est là, un code ≠ 0 ne conclut pas.

    C'est le cas vicieux : une commande peut écrire un message d'erreur qui
    contient par hasard le motif recherché. Le code retour tranche d'abord.
    """
    verdict = dg.evaluer("no space left on device", 2, motif_probleme="no space left")
    assert verdict.etat == dg.INDETERMINE


def test_le_code_retour_prime_aussi_sur_un_seuil():
    verdict = dg.evaluer(lire_fixture("df_plein.txt"), 127, seuil="disque>90")
    assert verdict.etat == dg.INDETERMINE
    assert verdict.mesure is None


def test_sortie_vide_donne_indetermine():
    """Rien à lire, donc rien à conclure."""
    for vide in ("", "   ", "\n\n"):
        assert dg.evaluer(vide, 0, motif_ok="ok").etat == dg.INDETERMINE


# ============================================================================
#                        MOTIFS : CONFIRMEE / ECARTEE / SUSPECTE
# ============================================================================
def test_motif_probleme_confirme_la_piste():
    verdict = dg.evaluer("Status: dead", 0, motif_probleme="dead", motif_ok="running")
    assert verdict.etat == dg.CONFIRMEE
    assert verdict.niveau == "probleme"


def test_motif_ok_ecarte_la_piste():
    verdict = dg.evaluer("Status: running", 0, motif_probleme="dead", motif_ok="running")
    assert verdict.etat == dg.ECARTEE
    assert verdict.niveau == "reussite"


def test_le_motif_probleme_est_consulte_avant_le_motif_ok():
    """Les deux présents : le problème l'emporte. On ne rassure jamais à tort."""
    verdict = dg.evaluer("running puis dead", 0, motif_probleme="dead", motif_ok="running")
    assert verdict.etat == dg.CONFIRMEE


def test_aucun_motif_trouve_donne_suspecte():
    verdict = dg.evaluer("sortie inattendue", 0, motif_probleme="dead", motif_ok="running")
    assert verdict.etat == dg.SUSPECTE
    assert verdict.niveau == "info"


def test_une_regex_invalide_ne_leve_jamais():
    """Le contenu des deux briques est de la donnée : une coquille dans une
    regex ne doit pas faire tomber un diagnostic entier."""
    verdict = dg.evaluer("texte", 0, motif_probleme="((((", motif_ok="*invalide")
    assert verdict.etat == dg.SUSPECTE


def test_les_motifs_sont_insensibles_a_la_casse():
    assert dg.evaluer("FATAL ERROR", 0, motif_probleme="fatal").etat == dg.CONFIRMEE


# ============================================================================
#                                  SEUILS
# ============================================================================
def test_disque_a_96_pourcent_confirme_la_piste():
    """`df_plein.txt` : le « / » est à 96 %, au-delà du seuil de 90."""
    verdict = dg.evaluer(lire_fixture("df_plein.txt"), 0, seuil="disque>90")
    assert verdict.etat == dg.CONFIRMEE
    assert verdict.mesure == 96
    assert "96" in verdict.resume


def test_un_disque_sain_ecarte_la_piste():
    """`df.txt` : le plus rempli est /srv à 88 %, sous le seuil."""
    verdict = dg.evaluer(lire_fixture("df.txt"), 0, seuil="disque>90")
    assert verdict.etat == dg.ECARTEE
    assert verdict.mesure == 88


def test_inodes_pleins_alors_que_l_espace_parait_libre():
    """La panne incompréhensible : « No space left » avec un `df -h` rassurant.

    Les deux fixtures se lisent ENSEMBLE, et c'est tout l'intérêt du test :
    l'espace (`df.txt`, 88 % au pire) écarte la piste, tandis que les inodes
    (`df_inodes.txt`, 100 % sur « / ») la confirment. Une vérification seule
    aurait conclu que tout allait bien.
    """
    espace = dg.evaluer(lire_fixture("df.txt"), 0, seuil="disque>90")
    inodes = dg.evaluer(lire_fixture("df_inodes.txt"), 0, seuil="inodes>90")
    assert espace.etat == dg.ECARTEE
    assert inodes.etat == dg.CONFIRMEE
    assert inodes.mesure == 100


def test_restart_count_eleve_detecte_la_boucle():
    """`docker_inspect_restartcount.txt` : 47 redémarrages, ce n'est plus un
    incident, c'est une boucle."""
    verdict = dg.evaluer(lire_fixture("docker_inspect_restartcount.txt"), 0,
                         seuil=f"redemarrages>{dg.SEUIL_REDEMARRAGES}")
    assert verdict.etat == dg.CONFIRMEE
    assert verdict.mesure == 47


def test_un_conteneur_qui_ne_boucle_pas_est_ecarte():
    verdict = dg.evaluer("2\n", 0, seuil="redemarrages>3")
    assert verdict.etat == dg.ECARTEE


def test_oom_confirme_par_le_journal_du_noyau():
    """`dmesg_oom.txt` : deux processus tués par le tueur de mémoire."""
    verdict = dg.evaluer(lire_fixture("dmesg_oom.txt"), 0, seuil="oom>0")
    assert verdict.etat == dg.CONFIRMEE
    assert verdict.mesure == 2


def test_absence_d_oom_est_une_piste_ecartee_et_non_un_indetermine():
    """« Aucun processus tué » est une excellente nouvelle : elle doit
    s'afficher en vert, pas en « on ne sait pas ».

    C'est la raison pour laquelle `build_dmesg_oom_cmd` ne filtre PAS avec un
    `grep` côté serveur : le code retour de `grep` vaut 1 quand il ne trouve
    rien, et la bonne nouvelle deviendrait un échec de commande.
    """
    verdict = dg.evaluer("[Tue Jul 21 03:14:52 2026] tout va bien\n", 0, seuil="oom>0")
    assert verdict.etat == dg.ECARTEE
    assert verdict.mesure == 0


def test_taille_de_log_volumineuse_confirmee():
    """`du_docker_logs.txt` : un `-json.log` de 2,4 Go."""
    verdict = dg.evaluer(lire_fixture("du_docker_logs.txt"), 0,
                         seuil=f"taille_log_mo>{dg.SEUIL_LOG_MO}")
    assert verdict.etat == dg.CONFIRMEE
    assert verdict.mesure == pytest.approx(2457.6, rel=1e-3)


def test_journal_systemd_volumineux():
    """`journalctl_disk_usage.txt` : 3,8 Go de journal jamais borné."""
    verdict = dg.evaluer(lire_fixture("journalctl_disk_usage.txt"), 0,
                         seuil=f"journal_go>{dg.SEUIL_JOURNAL_GO}")
    assert verdict.etat == dg.CONFIRMEE
    assert verdict.mesure == pytest.approx(3.8, rel=1e-3)


def test_seuil_illisible_donne_indetermine():
    assert dg.evaluer("96", 0, seuil="n'importe quoi").etat == dg.INDETERMINE


def test_mesure_inconnue_donne_indetermine():
    assert dg.evaluer("96", 0, seuil="temperature>60").etat == dg.INDETERMINE


def test_mesure_introuvable_dans_la_sortie_donne_indetermine():
    """Un seuil sur une sortie qui ne contient pas la valeur : on ne conclut pas."""
    verdict = dg.evaluer("bonjour", 0, seuil="disque>90")
    assert verdict.etat == dg.INDETERMINE


def test_le_seuil_prime_sur_les_motifs():
    """Quand un seuil est donné, la mesure décide seule."""
    verdict = dg.evaluer(lire_fixture("df.txt"), 0, seuil="disque>90",
                         motif_probleme="Mounted")
    assert verdict.etat == dg.ECARTEE


# ============================================================================
#                    CERTIFICATS — le calcul des jours restants
# ============================================================================
def test_lecture_de_la_date_d_expiration():
    fin = dg.parse_enddate(lire_fixture("openssl_enddate.txt"))
    assert fin == datetime(2026, 7, 30, 8, 15, 0)


def test_certificat_a_cinq_jours():
    """`openssl_enddate.txt` expire le 30/07/2026 ; au 25/07 il reste 5 jours."""
    fin = dg.parse_enddate(lire_fixture("openssl_enddate.txt"))
    assert dg.jours_restants(fin, datetime(2026, 7, 25, 14, 2, 11)) == 5


def test_le_nombre_de_jours_ne_depend_pas_de_l_heure_de_la_journee():
    """Différence de DATES, pas d'instants : sinon le seuil de 7 jours
    basculerait tout seul en cours de journée, et « il reste 5 jours » ne
    voudrait pas dire la même chose le matin et le soir."""
    fin = dg.parse_enddate(lire_fixture("openssl_enddate.txt"))
    matin = dg.jours_restants(fin, datetime(2026, 7, 25, 6, 0, 0))
    soir = dg.jours_restants(fin, datetime(2026, 7, 25, 23, 59, 59))
    assert matin == soir == 5


def test_certificat_deja_expire_rend_un_nombre_negatif():
    """`openssl_enddate_expire.txt` : expiré depuis le 03/04/2026.

    Surtout pas 0, qui se lirait « expire aujourd'hui ». Cette fixture teste
    aussi le format à double espace d'OpenSSL sur les jours à un chiffre
    (« Apr  3 »), qui casserait un `strptime` naïf.
    """
    fin = dg.parse_enddate(lire_fixture("openssl_enddate_expire.txt"))
    assert fin == datetime(2026, 4, 3, 22, 47, 19)
    jours = dg.jours_restants(fin, datetime(2026, 7, 25, 14, 2, 11))
    assert jours == -113
    assert jours < 0


def test_certificat_expirant_aujourd_hui_vaut_zero():
    fin = dg.parse_enddate("notAfter=Jul 25 08:15:00 2026 GMT")
    assert dg.jours_restants(fin, datetime(2026, 7, 25, 23, 0, 0)) == 0


def test_date_illisible_ou_absente_rend_none():
    assert dg.parse_enddate("") is None
    assert dg.parse_enddate("connexion refusée") is None
    assert dg.parse_enddate("notAfter=pas une date") is None
    assert dg.jours_restants(None) is None


def test_le_fuseau_utc_est_accepte_comme_gmt():
    assert dg.parse_enddate("notAfter=Jul 30 08:15:00 2026 UTC") == datetime(2026, 7, 30, 8, 15)


def test_seuil_sur_le_certificat_de_la_fixture():
    """Le seuil `jours<7` appliqué directement à la sortie OpenSSL.

    Le nombre de jours dépend de la date du jour : on vérifie donc l'état
    plutôt que la valeur, ce qui reste vrai après juillet 2026 (le certificat
    de la fixture sera alors expiré, donc encore sous le seuil).
    """
    verdict = dg.evaluer(lire_fixture("openssl_enddate_expire.txt"), 0, seuil="jours<7")
    assert verdict.etat == dg.CONFIRMEE


def test_verdict_certificat_selon_les_seuils():
    assert dg.verdict_certificat(-113) == dg.PROBLEME
    assert dg.verdict_certificat(0) == dg.PROBLEME
    assert dg.verdict_certificat(5) == dg.PROBLEME
    assert dg.verdict_certificat(6) == dg.PROBLEME
    assert dg.verdict_certificat(7) == dg.A_AMELIORER
    assert dg.verdict_certificat(20) == dg.A_AMELIORER
    assert dg.verdict_certificat(21) == dg.CONFORME
    assert dg.verdict_certificat(90) == dg.CONFORME


def test_domaine_injoignable_est_non_applicable_et_non_une_erreur():
    assert dg.verdict_certificat(None) == dg.NON_APPLICABLE


# ============================================================================
#                  ACCESSIBILITÉ DES SERVICES PUBLIÉS (32)
# ============================================================================
def test_parse_http_status_nominal():
    statut = dg.parse_http_status("HTTP 200 TEMPS 0.087 EXIT 0")
    assert statut.code == 200
    assert statut.temps == pytest.approx(0.087)
    assert statut.erreur_curl == 0


def test_parse_http_status_service_injoignable():
    """curl a échoué (délai) : HTTP 000, code de sortie non nul conservé."""
    statut = dg.parse_http_status("HTTP 000 TEMPS 10.001 EXIT 28")
    assert statut.code == 0
    assert statut.erreur_curl == 28


def test_parse_http_status_curl_absent_ne_leve_pas():
    """curl introuvable : pas de token HTTP, seulement le code de sortie du shell."""
    statut = dg.parse_http_status(" EXIT 127")
    assert statut.code == 0
    assert statut.temps is None
    assert statut.erreur_curl == 127


def test_parse_http_status_vide():
    statut = dg.parse_http_status("")
    assert statut.code == 0 and statut.erreur_curl is None


def test_verdict_accessibilite_selon_le_code():
    assert dg.verdict_accessibilite(200, 0) == dg.CONFORME
    assert dg.verdict_accessibilite(301, 0) == dg.CONFORME   # redirection = saine
    assert dg.verdict_accessibilite(403, 0) == dg.CONFORME   # protégé, mais répond
    assert dg.verdict_accessibilite(429, 0) == dg.CONFORME   # limité, mais répond
    assert dg.verdict_accessibilite(502, 0) == dg.PROBLEME   # l'angle mort
    assert dg.verdict_accessibilite(503, 0) == dg.PROBLEME
    assert dg.verdict_accessibilite(404, 0) == dg.A_AMELIORER
    # Impossible de se connecter (délai, DNS, hairpin absent) : on ne conclut
    # pas depuis le serveur — jamais « problème », comme la règle des certificats.
    assert dg.verdict_accessibilite(0, 28) == dg.NON_APPLICABLE


def test_message_curl_nomme_les_causes_frequentes():
    assert "DNS" in dg.message_curl(6)
    assert dg.message_curl(28)                     # délai dépassé, texte non vide
    assert dg.message_curl(0) == ""                # requête aboutie : aucun message
    assert dg.message_curl(999)                    # code inconnu → message générique


def test_la_commande_http_est_en_lecture_seule_et_ferme_curl():
    cmd = dg.build_http_status_cmd("cloud.exemple.fr")
    assert cmd.startswith("curl -s -o /dev/null")
    assert "--max-time" in cmd and "EXIT $?" in cmd
    assert ">" not in cmd                          # -o /dev/null, aucune redirection
    for interdit in (" rm ", "truncate", " restart", "prune"):
        assert interdit not in cmd


def test_la_commande_http_quote_le_domaine():
    cmd = dg.build_http_status_cmd("exemple.fr; rm -rf /")
    assert "'exemple.fr; rm -rf /'" in cmd


# ============================================================================
#                          PARSEURS — df, tailles
# ============================================================================
def test_parse_df_sur_un_disque_plein():
    lignes = dg.parse_df(lire_fixture("df_plein.txt"))
    assert [l.target for l in lignes] == ["/", "/boot", "/srv"]
    assert lignes[0].pct == 96
    assert lignes[0].avail == "1.2G"
    pire = dg.pire_occupation(lignes)
    assert pire is not None and pire.target == "/"


def test_parse_df_inodes():
    lignes = dg.parse_df_inodes(lire_fixture("df_inodes.txt"))
    assert len(lignes) == 3
    assert dg.pire_occupation(lignes).pct == 100


def test_parse_df_ignore_l_entete_et_les_lignes_incompletes():
    assert dg.parse_df("") == []
    assert dg.parse_df("Mounted on Size Used Avail Use%\n") == []
    assert dg.parse_df("/ 1G\n") == []
    assert dg.parse_df("/ 1G 1G 0G pas-un-nombre\n") == []


def test_pire_occupation_sur_une_liste_vide():
    assert dg.pire_occupation([]) is None


def test_taille_en_octets():
    assert dg.taille_en_octets("2.4G") == int(2.4 * 1024 ** 3)
    assert dg.taille_en_octets("180M") == 180 * 1024 ** 2
    assert dg.taille_en_octets("4.0K") == 4096
    assert dg.taille_en_octets("512") == 512
    assert dg.taille_en_octets("3,8G") == int(3.8 * 1024 ** 3)   # virgule décimale
    assert dg.taille_en_octets("") is None
    assert dg.taille_en_octets("beaucoup") is None


def test_taille_lisible():
    assert dg.taille_lisible(None) == "?"
    assert dg.taille_lisible(512) == "512 o"
    assert dg.taille_lisible(4096) == "4.0 Ko"
    assert dg.taille_lisible(int(2.4 * 1024 ** 3)) == "2.4 Go"


def test_parse_journal_usage():
    octets = dg.parse_journal_usage(lire_fixture("journalctl_disk_usage.txt"))
    assert octets == int(3.8 * 1024 ** 3)
    assert dg.parse_journal_usage("") is None
    assert dg.parse_journal_usage("commande absente") is None


# ============================================================================
#                    PARSEURS — Docker (état, politiques, logs)
# ============================================================================
def test_parse_restart_count():
    assert dg.parse_restart_count(lire_fixture("docker_inspect_restartcount.txt")) == 47
    assert dg.parse_restart_count("") is None
    assert dg.parse_restart_count("Error: No such object") is None


def test_parse_restart_policies_sur_le_serveur_mal_regle():
    """`docker_inspect_restart.txt` : six conteneurs, deux en `no`."""
    politiques = dg.parse_restart_policies(lire_fixture("docker_inspect_restart.txt"))
    assert len(politiques) == 6
    # Le « / » que `docker inspect` colle devant les noms est retiré une fois ici.
    assert politiques[0].nom == "dockge"
    assert not any(p.nom.startswith("/") for p in politiques)
    fragiles = [p.nom for p in politiques if not p.sure]
    assert fragiles == ["nextcloud-cron-1", "uptime-kuma"]


def test_politiques_sures_et_fragiles():
    assert dg.PolitiqueConteneur("a", "always").sure
    assert dg.PolitiqueConteneur("b", "unless-stopped").sure
    assert not dg.PolitiqueConteneur("c", "no").sure
    assert not dg.PolitiqueConteneur("d", "on-failure").sure


def test_une_politique_absente_vaut_no():
    """Docker écrit une politique vide pour un conteneur créé sans `restart:`."""
    politiques = dg.parse_restart_policies("/solo\n")
    assert politiques[0].politique == "no"
    assert not politiques[0].sure


def test_politique_d_un_seul_conteneur():
    """`docker_inspect_policy_un.txt` : un conteneur qui ne reviendra pas."""
    politique = lire_fixture("docker_inspect_policy_un.txt").strip()
    assert politique == "no"
    assert not dg.PolitiqueConteneur("uptime-kuma", politique).sure


def test_etat_de_sortie_d_un_conteneur_tue_par_l_oom():
    """`docker_inspect_etat.txt` : code 137 et OOMKilled à true.

    C'est la différence entre « l'application a décidé de s'arrêter » et
    « quelque chose l'a tuée » — deux cas qui n'appellent pas la même
    réparation.
    """
    sortie = lire_fixture("docker_inspect_etat.txt")
    assert sortie.strip() == "137|true|"
    verdict = dg.evaluer(sortie, 0, motif_probleme=r"^(137|139|1|2)\|",
                         motif_ok=r"^(0|143)\|")
    assert verdict.etat == dg.CONFIRMEE


def test_parse_du_logs():
    fichiers = dg.parse_du_logs(lire_fixture("du_docker_logs.txt"))
    assert len(fichiers) == 4
    assert fichiers[0].taille_lisible == "2.4G"
    assert fichiers[0].mega_octets == pytest.approx(2457.6, rel=1e-3)
    # Tri décroissant garanti côté Python, sans s'en remettre au `sort -rh`.
    assert [f.octets for f in fichiers] == sorted(
        (f.octets for f in fichiers), reverse=True
    )
    volumineux = [f for f in fichiers if f.mega_octets > dg.SEUIL_LOG_MO]
    assert len(volumineux) == 2


def test_parse_du_logs_ignore_les_lignes_illisibles():
    assert dg.parse_du_logs("") == []
    assert dg.parse_du_logs("du: cannot access\n") == []


def test_parse_compose_ls():
    projets = dg.parse_compose_ls(lire_fixture("compose_ls.txt"))
    assert [p.nom for p in projets] == [
        "dockge", "npm", "nextcloud", "postgres", "glance", "listmonk"
    ]
    assert projets[2].statut == "running(2)"
    assert projets[0].fichier.endswith("compose.yaml")
    # `find` connaît sept dossiers de compose : vaultwarden n'est pas lancée.
    # C'est le constat de la règle `stacks_au_boot` de la brique 32.
    trouves = {ligne.strip().split("/")[3]
               for ligne in lire_fixture("find_stacks.txt").splitlines() if ligne.strip()}
    assert trouves - {p.nom for p in projets} == {"vaultwarden"}


def test_parse_compose_ls_tolere_une_sortie_illisible():
    assert dg.parse_compose_ls("") == []
    assert dg.parse_compose_ls("pas du json") == []
    assert dg.parse_compose_ls('{"Name":"x"}') == []      # objet et non liste
    assert dg.parse_compose_ls('[{"Status":"running"}]') == []   # sans nom


# ============================================================================
#                          PARSEURS — daemon.json
# ============================================================================
def test_daemon_json_sans_log_opts():
    """`daemon_json.txt` : le fichier existe mais ne borne pas les logs.

    C'est le cas du serveur mal réglé : un `-json.log` peut y grossir sans
    aucune limite. On garde le contenu pour pouvoir COMPLÉTER le fichier sans
    perdre les clés existantes.
    """
    etat = dg.parse_daemon_json(lire_fixture("daemon_json.txt"))
    assert etat.etat == "sans_log_opts"
    assert not etat.rotation_active
    assert etat.contenu["storage-driver"] == "overlay2"
    assert etat.contenu["live-restore"] is True


def test_daemon_json_absent():
    etat = dg.parse_daemon_json(dg.MARQUEUR_ABSENT)
    assert etat.etat == "absent"
    assert not etat.rotation_active


def test_daemon_json_vide():
    assert dg.parse_daemon_json("").etat == "absent"
    assert dg.parse_daemon_json("{}").etat == "vide"


def test_daemon_json_invalide_ne_leve_pas():
    """Un fichier qu'on n'a pas su lire ne doit surtout pas être écrasé."""
    assert dg.parse_daemon_json("{ceci n'est pas du json").etat == "invalide"
    assert dg.parse_daemon_json("[1, 2, 3]").etat == "invalide"


def test_daemon_json_correct():
    etat = dg.parse_daemon_json(
        '{"log-driver":"json-file","log-opts":{"max-size":"10m","max-file":"3"}}'
    )
    assert etat.etat == "correct"
    assert etat.rotation_active
    assert etat.max_size == "10m"
    assert etat.max_file == "3"


def test_daemon_json_avec_log_opts_incomplet():
    """`log-opts` présent mais sans `max-size` : la rotation ne s'applique pas."""
    assert dg.parse_daemon_json('{"log-opts":{"max-file":"3"}}').etat == "sans_log_opts"


# ============================================================================
#                     PARSEURS — systemd, OOM, réseau, sshd
# ============================================================================
def test_parse_systemctl_is_active():
    assert dg.parse_systemctl(lire_fixture("systemctl_is_active.txt")) == "active"


def test_parse_systemctl_is_enabled():
    """`systemctl_is_enabled.txt` : Docker ne démarre PAS au boot."""
    assert dg.parse_systemctl(lire_fixture("systemctl_is_enabled.txt")) == "disabled"


def test_parse_systemctl_sur_une_sortie_vide():
    assert dg.parse_systemctl("") == ""
    assert dg.parse_systemctl("\n \n") == ""


def test_parse_dmesg_oom():
    noms = dg.parse_dmesg_oom(lire_fixture("dmesg_oom.txt"))
    assert noms == ["php-fpm", "postgres"]
    assert dg.parse_dmesg_oom("") == []
    assert dg.parse_dmesg_oom("journal calme") == []


def test_parse_ss_ports():
    """`ss_lntp.txt` : six ports en écoute, dont Postgres en local seulement."""
    ports = dg.parse_ss_ports(lire_fixture("ss_lntp.txt"))
    assert [p.port for p in ports] == [22, 80, 443, 5001, 8080, 5432]
    assert ports[0].processus == "sshd"
    assert ports[1].processus == "docker-proxy"
    postgres = [p for p in ports if p.port == 5432][0]
    assert postgres.adresse == "127.0.0.1"
    assert not postgres.public          # base de données correctement enfermée
    assert all(p.public for p in ports if p.port != 5432)


def test_parse_ss_ports_ignore_l_entete():
    assert dg.parse_ss_ports("State Recv-Q Send-Q Local Address:Port\n") == []
    assert dg.parse_ss_ports("") == []


def test_parse_ufw_ports():
    """La règle 9443 est ouverte sans rien derrière : c'est l'oubli à signaler."""
    ports = dg.parse_ufw_ports(lire_fixture("ufw_status_numbered.txt"))
    assert ports == [80, 443, 9443]


def test_parse_ufw_ignore_les_regles_nommees():
    """« OpenSSH » n'a pas de numéro : se taire vaut mieux qu'accuser à tort."""
    ports = dg.parse_ufw_ports("[ 1] OpenSSH   ALLOW IN    Anywhere\n")
    assert ports == []


def test_parse_ports_publies_developpe_les_plages():
    """« 0.0.0.0:80-81->80-81/tcp » : sans développer, 81 paraîtrait orphelin."""
    ports = dg.parse_ports_publies(lire_fixture("docker_ps_ports.txt"))
    assert ports == [80, 81, 443, 5001, 5432, 8080, 8280, 9000]


def test_croisement_ufw_et_ports_publies():
    """Le cœur de la règle `ports_exposes` : 9443 ouvert, rien derrière."""
    ouverts = dg.parse_ufw_ports(lire_fixture("ufw_status_numbered.txt"))
    publies = dg.parse_ports_publies(lire_fixture("docker_ps_ports.txt"))
    orphelins = [p for p in ouverts if p not in publies]
    assert orphelins == [9443]


def test_parse_sshd_config():
    reglages = dg.parse_sshd_config(lire_fixture("sshd_config.txt"))
    assert reglages["permitrootlogin"] == "yes"
    assert reglages["passwordauthentication"] == "yes"
    assert reglages["port"] == "22"


def test_parse_sshd_config_ignore_les_commentaires():
    reglages = dg.parse_sshd_config("#PermitRootLogin no\nPort 2222\n\n")
    assert "permitrootlogin" not in reglages
    assert reglages["port"] == "2222"


def test_parse_sshd_config_garde_la_premiere_valeur():
    """sshd applique la PREMIÈRE occurrence d'une directive, pas la dernière."""
    assert dg.parse_sshd_config("Port 22\nPort 2222\n")["port"] == "22"


def _verif(verif_id):
    """La vérification réelle de la brique 31 — pas une copie de ses motifs.

    Recopier le motif dans le test le rendrait complaisant : il continuerait de
    passer après un changement dans `diagnostics.py`, ce qui est exactement le
    contraire du service attendu.
    """
    import diagnostics
    return next(v for v in diagnostics.VERIFICATIONS if v.verif_id == verif_id)


def _evaluer_avec(verif_id, sortie, code=0):
    """Évalue une sortie EXACTEMENT comme la page le ferait."""
    verif = _verif(verif_id)
    return dg.evaluer(sortie, code, motif_probleme=verif.motif_probleme,
                      motif_ok=verif.motif_ok, seuil=verif.seuil,
                      pour_information=verif.pour_information,
                      libelle_motif=verif.libelle_motif,
                      codes_valides=verif.codes_valides,
                      etat_vide=verif.etat_vide)


def test_systemctl_inactif_est_une_reponse_exploitable_du_diagnostic():
    verdict = _evaluer_avec("docker_actif", "inactive\n", code=3)
    assert verdict.etat == dg.CONFIRMEE


def test_systemctl_absent_reste_indetermine():
    verdict = _evaluer_avec("docker_actif", "systemctl: not found\n", code=127)
    assert verdict.etat == dg.INDETERMINE


def test_conteneur_absent_est_un_probleme_et_non_un_trou_d_information():
    verdict = _evaluer_avec("conteneur_etat", "", code=0)
    assert verdict.etat == dg.CONFIRMEE


def test_les_journaux_ne_rendent_jamais_de_verdict():
    """Un extrait de journal est une pièce à conviction, pas une conclusion.

    C'est le défaut du 28/07/2026 : quatre délais d'attente DNS en trois jours
    suffisaient à faire annoncer « le disque est plein, piste confirmée ».
    """
    for verif_id, fixture in (("journal_ssh", "journalctl_ssh.txt"),
                              ("journal_docker", "journalctl_docker.txt")):
        verdict = _evaluer_avec(verif_id, lire_fixture(fixture))
        assert verdict.etat == dg.INFORMATIF, verif_id
        assert verdict.niveau == "info", verif_id


def test_le_journal_docker_dit_ce_qu_il_a_surligne():
    """« j'ai bien une erreur, mais ce n'est pas mon problème » doit être lisible."""
    verdict = _evaluer_avec("journal_docker", lire_fixture("journalctl_docker.txt"))
    assert "level=error" in verdict.resume          # ce qu'on a cherché, en clair
    assert "manques de place" in verdict.resume
    assert "PAS un verdict" in verdict.resume


def test_un_journal_sans_ligne_notable_le_dit_aussi():
    calme = "Jul 25 09:12:01 serveur sshd[1841]: Server listening on 0.0.0.0 port 22.\n"
    verdict = _evaluer_avec("journal_ssh", calme)
    assert verdict.etat == dg.INFORMATIF
    assert "rien à signaler" in verdict.resume


def test_un_journal_refuse_reste_indetermine():
    """`pour_information` ne masque pas un trou d'information : la règle cardinale
    (code retour non nul → INDETERMINE) passe avant."""
    assert _evaluer_avec("journal_docker", "", code=1).etat == dg.INDETERMINE


def test_les_motifs_des_journaux_ne_surlignent_que_le_pertinent():
    """Les motifs ne jugent plus, mais ils décident de ce qui saute aux yeux."""
    for texte, attendu in (
        # Bruit d'un serveur exposé, et `error=` qui n'est pas une erreur.
        ('Jul 25 04:02:11 serveur sshd[9]: error: kex_exchange_identification: '
         'Connection closed by remote host', False),
        ('Jul 25 09:12:01 serveur sshd[1841]: msg="stopping" error="<nil>"', False),
        # Un vrai échec de sshd.
        ('Jul 25 04:02:11 serveur sshd[9]: error: Bind to port 22 on 0.0.0.0 '
         'failed: Address already in use.', True),
    ):
        verif = _verif("journal_ssh")
        surligne = bool(dg._lignes_marquees(verif.motif_probleme, [texte], 0))
        assert surligne is attendu, texte


def test_le_demarrage_normal_de_docker_ne_surligne_rien():
    """Les lignes nftables sont de niveau `info` — Docker efface des règles qui
    n'existent pas encore — et la signature d'image est un défaut de format."""
    verif = _verif("journal_docker")
    demarrage = [
        ligne for ligne in lire_fixture("journalctl_docker.txt").splitlines()
        if " 03:1" not in ligne or "03:10" in ligne or "signature" in ligne
    ]
    assert any("nftables" in l for l in demarrage)
    assert any("validate image signature" in l for l in demarrage)
    assert not dg._lignes_marquees(verif.motif_probleme, demarrage, 0)


# ============================================================================
#              TRONCATURE : NE JAMAIS COUPER LA PREUVE (28/07/2026)
# ============================================================================
def test_extrait_court_rendu_tel_quel():
    assert dg.extrait_pertinent("a\nb\nc", r"z", lignes_max=25) == "a\nb\nc"


def test_extrait_sans_motif_garde_le_debut():
    """Comportement historique conservé : `docker ps`, `df` — l'entête compte."""
    sortie = "\n".join(f"ligne {n}" for n in range(40))
    extrait = dg.extrait_pertinent(sortie, "", lignes_max=10)
    assert extrait.startswith("ligne 0")
    assert extrait.endswith("… (30 lignes de plus)")


def test_extrait_garde_la_ligne_qui_accuse_meme_tout_en_bas():
    """Le défaut constaté : le verdict disait « problème », l'extrait ne montrait rien.

    `journalctl -n 50` rend les dernières lignes dans l'ordre chronologique :
    l'incident est en bas, la troncature par le début le jetait.
    """
    verif = _verif("journal_docker")
    journal = lire_fixture("journalctl_docker.txt")
    extrait = dg.extrait_pertinent(journal, verif.motif_probleme, lignes_max=25)
    assert "no space left on device" in extrait
    assert "stream copy error" in extrait
    assert len(extrait.splitlines()) <= 25 + 2      # + les marqueurs de trou
    assert "masquée" in extrait                      # le trou est annoncé


def test_extrait_garde_du_contexte_autour_de_la_ligne_marquee():
    sortie = "\n".join(f"ligne {n}" for n in range(40)) + "\nBOUM\ndernière"
    extrait = dg.extrait_pertinent(sortie, "BOUM", lignes_max=5, contexte=1)
    assert "ligne 39" in extrait and "BOUM" in extrait and "dernière" in extrait


def test_extrait_ne_leve_pas_sur_une_regex_invalide():
    sortie = "\n".join(f"ligne {n}" for n in range(40))
    assert dg.extrait_pertinent(sortie, "(", lignes_max=10).startswith("ligne 0")


def test_logs_de_conteneur_en_erreur():
    """`docker_logs_erreur.txt` : « No space left on device » puis « Killed »."""
    verdict = dg.evaluer(lire_fixture("docker_logs_erreur.txt"), 0,
                         motif_probleme=r"(no space left|fatal|panic|refused|denied|killed)")
    assert verdict.etat == dg.CONFIRMEE


def test_horloge_synchronisee_ecarte_la_piste():
    """`timedatectl.txt` : horloge juste et fuseau Europe/Paris.

    Attention au piège de la fixture : elle contient aussi « RTC in local TZ:
    no », qui ne doit pas être pris pour un défaut de synchronisation.
    """
    sortie = lire_fixture("timedatectl.txt")
    verdict = dg.evaluer(sortie, 0, motif_probleme=r"synchronized:\s*no",
                         motif_ok=r"synchronized:\s*yes")
    assert verdict.etat == dg.ECARTEE
    assert "Europe/Paris" in sortie


def test_horloge_desynchronisee_confirme_la_piste():
    verdict = dg.evaluer("System clock synchronized: no\n      NTP service: inactive\n", 0,
                         motif_probleme=r"synchronized:\s*no",
                         motif_ok=r"synchronized:\s*yes")
    assert verdict.etat == dg.CONFIRMEE


# ============================================================================
#                      CONSTRUCTEURS DE COMMANDES
# ============================================================================
def test_les_commandes_du_moteur_sont_en_lecture_seule():
    commandes = [
        dg.build_df_cmd(), dg.build_df_inodes_cmd(),
        dg.build_restart_count_cmd("nextcloud"), dg.build_restart_policies_cmd(),
        dg.build_enddate_cmd("cloud.exemple.fr"), dg.build_journal_usage_cmd(),
        dg.build_daemon_json_cmd(), dg.build_is_active_cmd("docker"),
        dg.build_is_enabled_cmd("docker"), dg.build_dmesg_oom_cmd(),
        dg.build_du_logs_docker_cmd(), dg.build_compose_ls_cmd(),
    ]
    for cmd in commandes:
        assert " rm " not in cmd and "truncate" not in cmd
        assert " restart" not in cmd and " stop " not in cmd
        assert "prune" not in cmd


def test_le_daemon_json_distingue_absent_de_vide():
    """Sans le marqueur, « fichier absent » et « fichier vide » seraient
    indiscernables — or ce n'est pas le même diagnostic."""
    assert dg.MARQUEUR_ABSENT in dg.build_daemon_json_cmd()


def test_dmesg_ne_filtre_pas_cote_serveur():
    """Un `| grep` remplacerait le code retour de `dmesg` par celui de `grep`."""
    assert "grep" not in dg.build_dmesg_oom_cmd()


def test_les_valeurs_utilisateur_sont_quotees():
    """Nom de conteneur et domaine viennent d'une saisie et finissent dans un
    shell distant."""
    cmd = dg.build_restart_count_cmd("mon conteneur; rm -rf /")
    assert "'mon conteneur; rm -rf /'" in cmd
    assert dg.build_enddate_cmd("").count("''") >= 1


def test_la_commande_de_certificat_ferme_l_entree_standard():
    """Sans `echo |`, `s_client` reste ouvert et ne rend jamais la main."""
    cmd = dg.build_enddate_cmd("cloud.exemple.fr")
    assert cmd.startswith("echo |")
    assert "-servername" in cmd


# ============================================================================
#                        SYNTHÈSES ET NIVEAUX (brique 24)
# ============================================================================
def test_les_niveaux_restent_les_trois_de_la_brique_24():
    """Pas de quatrième palette : quatre états, trois couleurs."""
    niveaux = {dg.Verdict(etat).niveau for etat in dg.ETATS}
    assert niveaux == {"info", "reussite", "probleme"}


def test_les_verdicts_d_audit_aussi():
    niveaux = {dg.niveau_audit(v) for v in dg.VERDICTS_AUDIT}
    assert niveaux == {"info", "reussite", "probleme"}


def test_libelles_des_etats():
    assert dg.Verdict(dg.CONFIRMEE).libelle == "piste confirmée"
    assert dg.Verdict(dg.ECARTEE).libelle == "piste écartée"


def test_synthese_compte_chaque_etat():
    verdicts = [dg.Verdict(dg.CONFIRMEE), dg.Verdict(dg.CONFIRMEE),
                dg.Verdict(dg.SUSPECTE), dg.Verdict(dg.ECARTEE),
                dg.Verdict(dg.ECARTEE), dg.Verdict(dg.INDETERMINE)]
    assert dg.synthese(verdicts) == (2, 1, 2, 1)
    assert dg.niveau_synthese(verdicts) == "probleme"


def test_texte_de_synthese_omet_les_zeros_et_accorde():
    verdicts = [dg.Verdict(dg.CONFIRMEE), dg.Verdict(dg.CONFIRMEE), dg.Verdict(dg.SUSPECTE)]
    assert dg.texte_synthese(verdicts) == "2 pistes confirmées, 1 suspecte"
    assert dg.texte_synthese([dg.Verdict(dg.CONFIRMEE)]) == "1 piste confirmée"
    assert dg.texte_synthese([]) == "aucune vérification"


def test_niveau_de_synthese_une_seule_piste_confirmee_suffit():
    assert dg.niveau_synthese([dg.Verdict(dg.ECARTEE), dg.Verdict(dg.CONFIRMEE)]) == "probleme"
    assert dg.niveau_synthese([dg.Verdict(dg.ECARTEE)]) == "reussite"
    assert dg.niveau_synthese([dg.Verdict(dg.INDETERMINE)]) == "info"
    assert dg.niveau_synthese([]) == "info"


def test_les_informatives_sont_comptees_a_part_mais_comptees():
    """Six vérifications qui totalisent quatre ressemblerait à un bug."""
    verdicts = [dg.Verdict(dg.ECARTEE), dg.Verdict(dg.ECARTEE),
                dg.Verdict(dg.INFORMATIF), dg.Verdict(dg.INFORMATIF)]
    assert dg.synthese(verdicts) == (0, 0, 2, 0)
    assert dg.compter_informatifs(verdicts) == 2
    assert dg.texte_synthese(verdicts) == "2 écartées, 2 pour information"


def test_une_informative_ne_colore_jamais_le_bandeau():
    """Ni rouge (elle ne confirme rien), ni vert (elle n'écarte rien)."""
    informative = [dg.Verdict(dg.INFORMATIF)]
    assert dg.niveau_synthese(informative) == "info"
    assert dg.niveau_synthese(informative + [dg.Verdict(dg.ECARTEE)]) == "reussite"
    assert dg.niveau_synthese(informative + [dg.Verdict(dg.CONFIRMEE)]) == "probleme"


def test_synthese_d_audit():
    verdicts = [dg.CONFORME] * 9 + [dg.A_AMELIORER] * 3
    assert dg.synthese_audit(verdicts) == (9, 3, 0, 0)
    assert dg.texte_synthese_audit(verdicts) == "9 règles conformes, 3 à améliorer"
    assert dg.niveau_synthese_audit(verdicts) == "info"


def test_synthese_d_audit_avec_probleme():
    verdicts = [dg.CONFORME, dg.PROBLEME, dg.NON_APPLICABLE]
    assert dg.synthese_audit(verdicts) == (1, 0, 1, 1)
    assert dg.niveau_synthese_audit(verdicts) == "probleme"
    assert dg.texte_synthese_audit(verdicts) == (
        "1 règle conforme, 1 problème, 1 non applicable"
    )


def test_synthese_d_audit_tout_conforme():
    assert dg.niveau_synthese_audit([dg.CONFORME, dg.CONFORME]) == "reussite"
    assert dg.texte_synthese_audit([]) == "aucune règle évaluée"
    assert dg.niveau_synthese_audit([]) == "info"


# ============================================================================
#        TAILLE DES SERVICES : `du -sb --max-depth=1` (brique 71)
# ============================================================================
def test_la_commande_de_taille_est_en_octets_et_cite_le_dossier():
    """`-b` et non `-h` : un seuil se compare à un nombre, pas à « 2,4G »."""
    cmd = dg.build_du_services_cmd("/opt/mes stacks")
    # Pas de `-s` : `du` le refuse avec `--max-depth` (« la synthèse entre en conflit »).
    assert "du -b --max-depth=1" in cmd
    assert " -sb" not in cmd
    assert cmd.startswith("sudo ")
    assert "'/opt/mes stacks'" in cmd


def test_parse_du_octets_classe_du_plus_gros_au_plus_petit():
    sortie = (
        "1048576\t/opt/stacks/dockge\n"
        "24696061952\t/opt/stacks/wordpress\n"
        "3221225472\t/opt/stacks/sftpgo\n"
    )
    assert dg.parse_du_octets(sortie) == [
        ("wordpress", 24696061952),
        ("sftpgo", 3221225472),
        ("dockge", 1048576),
    ]


def test_parse_du_octets_ecarte_la_ligne_du_dossier_racine():
    """Sinon le total serait toujours le « plus gros service » du classement."""
    sortie = "1048576\t/opt/stacks/dockge\n46769639424\t/opt/stacks\n"
    assert dg.parse_du_octets(sortie, "/opt/stacks") == [("dockge", 1048576)]
    # Racine donnée avec une barre finale : même résultat.
    assert dg.parse_du_octets(sortie, "/opt/stacks/") == [("dockge", 1048576)]


def test_parse_du_octets_accepte_un_chemin_a_espaces():
    """`du` sépare par une TABULATION — c'est ce qui rend le cas lisible."""
    sortie = "512\t/opt/stacks/mon site\n"
    assert dg.parse_du_octets(sortie) == [("mon site", 512)]


def test_parse_du_octets_exploite_une_sortie_partielle():
    """`du` sort en code 1 sur un dossier refusé APRÈS avoir imprimé le reste.

    C'est exactement ce qui arrive quand l'audit tourne sans sudo : refuser la
    sortie n'afficherait jamais rien sur un compte non-root.
    """
    sortie = "du: impossible de lire « /opt/stacks/secret »\n2048\t/opt/stacks/npm\n"
    assert dg.parse_du_octets(sortie) == [("npm", 2048)]


@pytest.mark.parametrize("sortie", ["", "   ", "du: /opt/stacks: Permission denied\n"])
def test_parse_du_octets_sans_rien_a_lire(sortie):
    assert dg.parse_du_octets(sortie) == []


def test_la_fixture_de_taille_est_coherente(fixture_texte):
    """Une fixture qui dérive du réel ferait passer au vert un bug.

    Contrôle croisé : la ligne racine doit couvrir la somme de ses enfants.
    """
    texte = fixture_texte("du_stacks.txt")
    mesures = dg.parse_du_octets(texte, "/opt/stacks")
    assert len(mesures) == 7
    assert mesures[0][0] == "wordpress"
    racine = next(int(l.split("\t")[0]) for l in texte.splitlines()
                  if l.endswith("\t/opt/stacks"))
    assert racine >= sum(octets for _, octets in mesures)
