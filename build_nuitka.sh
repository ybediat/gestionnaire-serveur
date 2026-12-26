#!/usr/bin/env bash
# ============================================================================
# Build Linux de Gestionnaire Serveur avec Nuitka (pendant de build_nuitka.bat)
#
# Venv de build isolé (venv_build/), comme sous Windows. Résultat :
#   dist_nuitka/main.dist/GestionnaireServeur   (dossier autonome, à copier entier)
#
# Prérequis système (Debian/Ubuntu) : gcc, patchelf, pythonX.Y-dev, pythonX.Y-venv.
# Le binaire exige une glibc au moins égale à celle de la machine de build :
# compiler sur un système ANCIEN (Ubuntu 22.04 dans le workflow GitHub) pour
# qu'il tourne sur le plus de distributions possible.
#
# Variables facultatives :
#   PYTHON=python3.12   interpréteur qui crée le venv (défaut : python3)
#   JOBS=4              compilations C en parallèle (défaut : nombre de cœurs)
# ============================================================================
set -euo pipefail
cd "$(dirname "$0")"

PYTHON="${PYTHON:-python3}"
JOBS="${JOBS:-$(nproc 2>/dev/null || echo 2)}"

# --- Venv de build ---
if [ ! -x venv_build/bin/python ]; then
    echo "=== Création du venv de build isolé ==="
    "$PYTHON" -m venv venv_build
fi

echo "=== Installation des dépendances dans le venv ==="
venv_build/bin/python -m pip install --upgrade pip
# Mêmes paquets que build_nuitka.bat. Sous Linux, keyring tire SecretStorage
# et jeepney (accès D-Bus au trousseau GNOME / KDE).
# Nuitka ÉPINGLÉ en 4.1.3 : avec la 4.4.1, le binaire Linux plante au
# démarrage (erreur « embedded null byte » de PySide6 puis segfault à
# l'import de ui.main_window). Ne monter de version qu'après un essai
# « --fake --smoke » du binaire compilé. Bornes des autres paquets : les
# mêmes que requirements.txt.
venv_build/bin/python -m pip install \
    nuitka==4.1.3 ordered-set \
    "PySide6>=6.11,<7" \
    "paramiko>=5.0,<6" \
    markdown \
    "cryptography>=44" \
    "keyring>=25"

echo "=== Compilation Nuitka en cours... ==="
echo "(Première compilation = longue, les suivantes sont incrémentales)"

# Liste des modules écartés : la même que dans build_nuitka.bat, à garder
# alignée. Tableau bash pour pouvoir commenter les options librement.
options=(
    --standalone
    --enable-plugin=pyside6
    # Pas de question interactive (téléchargements d'outils) : utile en CI.
    --assume-yes-for-downloads
    --output-dir=dist_nuitka
    --output-filename=GestionnaireServeur
    --jobs="$JOBS"
    --include-data-dir=fixtures=fixtures
    --include-data-dir=assets=assets
    --include-module=paramiko
    --include-module=cryptography
    # Trousseau Linux (clé des fichiers locaux) : backend Secret Service nommé
    # explicitement, keyring le cherche sinon par métadonnées (absentes de
    # l'exécutable). SecretStorage et jeepney parlent à D-Bus en pur Python.
    # KWallet (dbus-python, paquet système) n'est pas embarqué : facultatif
    # dans core/fichiers_proteges.py.
    --include-module=keyring.backends.SecretService
    --include-package=secretstorage
    --include-package=jeepney
    --include-package=core
    --include-package=ui
    --include-package=modules
    --include-package=parcours
    --include-module=PySide6.QtSvg
    --include-module=markdown
    --nofollow-import-to=pytest
    --nofollow-import-to=_pytest
    --nofollow-import-to=tkinter
    --nofollow-import-to=wx
    --nofollow-import-to=PyQt5
    --nofollow-import-to=PyQt6
    --nofollow-import-to=PySide2
    --nofollow-import-to=kivy
    --nofollow-import-to=pandas
    --nofollow-import-to=matplotlib
    --nofollow-import-to=scipy
    --nofollow-import-to=sklearn
    --nofollow-import-to=numpy
    --nofollow-import-to=IPython
    --nofollow-import-to=jupyter
    --nofollow-import-to=flask
    --nofollow-import-to=django
    --nofollow-import-to=sqlalchemy
    --nofollow-import-to=pymongo
    --nofollow-import-to=redis
    --nofollow-import-to=twisted
    --nofollow-import-to=curses
    --nofollow-import-to=PySide6.QtWebEngine
    --nofollow-import-to=PySide6.QtWebEngineCore
    --nofollow-import-to=PySide6.QtWebEngineWidgets
    --nofollow-import-to=PySide6.QtQml
    --nofollow-import-to=PySide6.QtQuick
    --nofollow-import-to=PySide6.QtQuickWidgets
    --nofollow-import-to=PySide6.QtMultimedia
    --nofollow-import-to=PySide6.QtMultimediaWidgets
    --nofollow-import-to=PySide6.QtSql
    --nofollow-import-to=PySide6.QtPrintSupport
    --nofollow-import-to=PySide6.QtSvgWidgets
    --nofollow-import-to=PySide6.QtCharts
    --nofollow-import-to=PySide6.QtConcurrent
    --nofollow-import-to=PySide6.QtUiTools
    --nofollow-import-to=PySide6.QtPdf
    --nofollow-import-to=PySide6.QtPdfWidgets
    --nofollow-import-to=PySide6.QtNetworkAuth
    --nofollow-import-to=PySide6.QtNfc
    --nofollow-import-to=PySide6.QtVirtualKeyboard
    --nofollow-import-to=PySide6.QtWebChannel
    --nofollow-import-to=PySide6.QtWebView
    --nofollow-import-to=PySide6.QtLocation
    --nofollow-import-to=PySide6.Qt3DCore
    --nofollow-import-to=PySide6.Qt3DRender
    --nofollow-import-to=PySide6.Qt3DInput
    --nofollow-import-to=PySide6.Qt3DLogic
    --nofollow-import-to=PySide6.Qt3DAnimation
    --nofollow-import-to=PySide6.Qt3DExtras
    --nofollow-import-to=PySide6.QtDataVisualization
    --nofollow-import-to=PySide6.QtStateMachine
    --nofollow-import-to=PySide6.QtScxml
    --nofollow-import-to=PySide6.QtSpatialAudio
    --nofollow-import-to=PySide6.QtOpenGL
    --nofollow-import-to=PySide6.QtOpenGLWidgets
    --nofollow-import-to=PySide6.QtDBus
    --nofollow-import-to=PySide6.QtDesigner
    --nofollow-import-to=PySide6.QtHelp
    --nofollow-import-to=PySide6.QtTest
    --nofollow-import-to=PySide6.QtSensors
    --nofollow-import-to=PySide6.QtSerialPort
    --nofollow-import-to=PySide6.QtPositioning
    --nofollow-import-to=PySide6.QtBluetooth
    --nofollow-import-to=PySide6.QtWebSockets
    --nofollow-import-to=PySide6.QtRemoteObjects
    --nofollow-import-to=PySide6.QtTextToSpeech
    --nofollow-import-to=PySide6.QtXml
)

if venv_build/bin/python -m nuitka "${options[@]}" main.py; then
    echo
    echo "=== Build OK ! ==="
    echo "Résultat dans : dist_nuitka/main.dist/"
    echo "Exécutable    : dist_nuitka/main.dist/GestionnaireServeur"
else
    code=$?
    echo
    echo "=== ERREUR de build ==="
    echo "Vérifiez les messages ci-dessus."
    exit "$code"
fi
