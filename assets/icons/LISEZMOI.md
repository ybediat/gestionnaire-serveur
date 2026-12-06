# Icônes de navigation

Jeu d'icônes SVG monochromes (trait 2 px, `viewBox 0 0 24 24`, dessinées en
noir) utilisé par la barre latérale via `ui/icones.py`.

`ui/icones.icone(nom, couleur, taille)` charge le SVG, le **recolore** par
composition (`SourceIn`) — en blanc pour la barre latérale — et met le résultat
en cache. Un fichier manquant fait retomber la barre sur l'emoji historique
(`EMOJI_REPLI`), sans erreur.

Un `nom` correspond à un `page_id` (`accueil`, `dashboard`, `logs`, `console`,
`apps`, `sauvegardes`, `updates`, `sante`, `postgres`, `depannage`, `audit`,
`services`, `securite`, `installation`) ou à un chevron (`chevron_gauche`,
`chevron_droit`).

Dessinées à la main pour ce projet (style inspiré des jeux libres type Lucide,
licence ISC). Libres de modification.
