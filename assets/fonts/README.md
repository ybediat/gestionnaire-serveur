# Police de l'interface

Police utilisée : **Faune Text** (Alice Savoie / CNAP, licence SIL Open Font
License 1.1), plus la graisse **Faune Display Black**, réservée aux titres.
Fichiers présents :

- `Faune-Text_Regular.ttf`
- `Faune-Text_Bold.ttf`
- `Faune-Text_Italic.ttf`
- `Faune-Display_Black.ttf`

`common_styles._charger_polices_ui()` enregistre au démarrage **tout** `.ttf` /
`.otf` de ce dossier et sépare les familles selon le nom de fichier : tout
fichier dont le nom contient « Display » alimente `UI_FONT_STACK_DISPLAY`
(titres principaux, mot « Serveur » de la barre latérale) ; les autres
alimentent `UI_FONT_STACK` (tout le reste de l'interface — et c'est aussi la
police par défaut posée par `app.setFont`). Sans fichier `*Display*`,
`UI_FONT_STACK_DISPLAY` retombe simplement sur `UI_FONT_STACK`.

**Changer de police** = déposer les `.ttf` voulus ici (en nommant `*Display*`
la graisse réservée aux titres) et retirer les autres : aucune ligne de code
à toucher, la famille est détectée automatiquement.

**Dossier vide** = l'application fonctionne normalement, sur `Segoe UI` (pile de
repli définie dans `common_styles._REPLI_UI`).
