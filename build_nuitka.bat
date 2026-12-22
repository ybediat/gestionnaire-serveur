@echo off
setlocal
cd /d "%~dp0"
REM ============================================
REM Build Gestionnaire Serveur avec Nuitka
REM Venv de build isole (comme pour GUSH Master 4000)
REM ============================================

REM --- Venv de build ---
if not exist venv_build (
    echo === Creation du venv de build isole ===
    python -m venv venv_build
)

REM Nuitka EPINGLE en 4.1.3 : la 4.4.1 produit un binaire qui plante au
REM demarrage (constate sous Linux). Ne monter de version qu'apres un essai
REM --fake --smoke du binaire compile.
REM Bornes des autres paquets : les memes que requirements.txt (guillemets
REM obligatoires, sinon < et > sont des redirections).
echo === Installation des dependances dans le venv ===
venv_build\Scripts\python -m pip install --upgrade pip
venv_build\Scripts\pip install ^
    nuitka==4.1.3 ordered-set ^
    "PySide6>=6.11,<7" ^
    "paramiko>=5.0,<6" ^
	markdown ^
    "cryptography>=44" ^
    "keyring>=25"

REM Trousseau Windows (cle des fichiers locaux) : keyring.backends.Windows et
REM win32ctypes sont nommes explicitement, keyring les cherche sinon par
REM metadonnees. Pas de REM DANS la commande ci-dessous : une ligne REM au
REM milieu des ^ coupe la commande en deux.
REM --assume-yes-for-downloads : pas de question interactive (utile en CI).

echo === Compilation Nuitka en cours... ===
echo (Premiere compilation = longue, les suivantes sont incrementales)
echo.

venv_build\Scripts\python -m nuitka ^
    --standalone ^
    --assume-yes-for-downloads ^
    --enable-plugin=pyside6 ^
    --include-windows-runtime-dlls=yes ^
    --windows-console-mode=disable ^
    --output-dir=dist_nuitka ^
    --output-filename=GestionnaireServeur.exe ^
    --jobs=5 ^
    --include-data-dir=fixtures=fixtures ^
    --include-data-dir=assets=assets ^
    --include-module=paramiko ^
    --include-module=cryptography ^
    --include-module=keyring.backends.Windows ^
    --include-package=win32ctypes ^
    --include-package=core ^
    --include-package=ui ^
    --include-package=modules ^
    --include-package=parcours ^
    --include-module=PySide6.QtSvg ^
	--include-module=markdown ^
    --nofollow-import-to=pytest ^
    --nofollow-import-to=_pytest ^
    --nofollow-import-to=tkinter ^
    --nofollow-import-to=wx ^
    --nofollow-import-to=PyQt5 ^
    --nofollow-import-to=PyQt6 ^
    --nofollow-import-to=PySide2 ^
    --nofollow-import-to=kivy ^
    --nofollow-import-to=pandas ^
    --nofollow-import-to=matplotlib ^
    --nofollow-import-to=scipy ^
    --nofollow-import-to=sklearn ^
    --nofollow-import-to=numpy ^
    --nofollow-import-to=IPython ^
    --nofollow-import-to=jupyter ^
    --nofollow-import-to=flask ^
    --nofollow-import-to=django ^
    --nofollow-import-to=sqlalchemy ^
    --nofollow-import-to=pymongo ^
    --nofollow-import-to=redis ^
    --nofollow-import-to=twisted ^
    --nofollow-import-to=curses ^
    --nofollow-import-to=PySide6.QtWebEngine ^
    --nofollow-import-to=PySide6.QtWebEngineCore ^
    --nofollow-import-to=PySide6.QtWebEngineWidgets ^
    --nofollow-import-to=PySide6.QtQml ^
    --nofollow-import-to=PySide6.QtQuick ^
    --nofollow-import-to=PySide6.QtQuickWidgets ^
    --nofollow-import-to=PySide6.QtMultimedia ^
    --nofollow-import-to=PySide6.QtMultimediaWidgets ^
    --nofollow-import-to=PySide6.QtSql ^
    --nofollow-import-to=PySide6.QtPrintSupport ^
    --nofollow-import-to=PySide6.QtSvgWidgets ^
    --nofollow-import-to=PySide6.QtCharts ^
    --nofollow-import-to=PySide6.QtConcurrent ^
    --nofollow-import-to=PySide6.QtUiTools ^
    --nofollow-import-to=PySide6.QtPdf ^
    --nofollow-import-to=PySide6.QtPdfWidgets ^
    --nofollow-import-to=PySide6.QtNetworkAuth ^
    --nofollow-import-to=PySide6.QtNfc ^
    --nofollow-import-to=PySide6.QtVirtualKeyboard ^
    --nofollow-import-to=PySide6.QtWebChannel ^
    --nofollow-import-to=PySide6.QtWebView ^
    --nofollow-import-to=PySide6.QtLocation ^
    --nofollow-import-to=PySide6.Qt3DCore ^
    --nofollow-import-to=PySide6.Qt3DRender ^
    --nofollow-import-to=PySide6.Qt3DInput ^
    --nofollow-import-to=PySide6.Qt3DLogic ^
    --nofollow-import-to=PySide6.Qt3DAnimation ^
    --nofollow-import-to=PySide6.Qt3DExtras ^
    --nofollow-import-to=PySide6.QtDataVisualization ^
    --nofollow-import-to=PySide6.QtStateMachine ^
    --nofollow-import-to=PySide6.QtScxml ^
    --nofollow-import-to=PySide6.QtSpatialAudio ^
    --nofollow-import-to=PySide6.QtOpenGL ^
    --nofollow-import-to=PySide6.QtOpenGLWidgets ^
    --nofollow-import-to=PySide6.QtDBus ^
    --nofollow-import-to=PySide6.QtDesigner ^
    --nofollow-import-to=PySide6.QtHelp ^
    --nofollow-import-to=PySide6.QtTest ^
    --nofollow-import-to=PySide6.QtSensors ^
    --nofollow-import-to=PySide6.QtSerialPort ^
    --nofollow-import-to=PySide6.QtPositioning ^
    --nofollow-import-to=PySide6.QtBluetooth ^
    --nofollow-import-to=PySide6.QtWebSockets ^
    --nofollow-import-to=PySide6.QtRemoteObjects ^
    --nofollow-import-to=PySide6.QtTextToSpeech ^
    --nofollow-import-to=PySide6.QtXml ^
    main.py

set BUILD_RC=%ERRORLEVEL%
if %BUILD_RC% EQU 0 (
    echo.
    echo === Build OK ! ===
    echo Resultat dans: dist_nuitka\main.dist\
    echo Executable: dist_nuitka\main.dist\GestionnaireServeur.exe
) else (
    echo.
    echo === ERREUR de build ===
    echo Verifiez les messages ci-dessus.
)

REM Pas de pause sur GitHub Actions (variable CI posee par le runner) :
REM elle bloquerait le job. Le code de retour signale l'echec au workflow.
if not defined CI pause
exit /b %BUILD_RC%
