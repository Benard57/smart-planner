"""Script de compilation PyInstaller pour SmartPlanner (`dist\\SmartPlanner.exe`).

Étapes exécutées automatiquement :
1. Lit `DEFAULT_GEMINI_API_KEY` depuis l'environnement ou `.env` (via `src.paths`).
2. Génère temporairement `src/_embedded_secrets.py` (ignoré par Git) afin
   d'embarquer la clé API Gemini directement dans l'archive PyInstaller.
3. Vérifie la présence de `assets/icon.ico` et de `credentials.json`.
4. Lance PyInstaller en mode `--onefile --windowed` via `SmartPlanner.spec`.
5. Supprime `src/_embedded_secrets.py` en fin de build pour ne laisser aucune
   copie en clair supplémentaire dans `src/`.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.paths import get_default_gemini_api_key, get_default_tasks_api_token  # noqa: E402
from src.version import APP_VERSION, is_universal_version  # noqa: E402

SPEC_FILE = ROOT_DIR / "SmartPlanner.spec"
EMBEDDED_SECRETS_FILE = ROOT_DIR / "src" / "_embedded_secrets.py"
CREDENTIALS_FILE = ROOT_DIR / "credentials.json"
ICON_FILE = ROOT_DIR / "assets" / "icon.ico"
WEB_INDEX_FILE = ROOT_DIR / "src" / "ui" / "web" / "index.html"
DIST_EXE = ROOT_DIR / "dist" / "SmartPlanner.exe"
DIST_ONEDIR_EXE = ROOT_DIR / "dist" / "SmartPlanner" / "SmartPlanner.exe"

NETFX_EXE_CONFIG_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<configuration>\n"
    "  <runtime>\n"
    '    <loadFromRemoteSources enabled="true" />\n'
    "  </runtime>\n"
    "</configuration>\n"
)


def _write_netfx_exe_config(exe_path: Path) -> Path:
    """Écrit `<exe>.config` avec `loadFromRemoteSources=true` pour éviter le blocage MOTW .NET."""
    config_path = exe_path.with_name(f"{exe_path.name}.config")
    config_path.write_text(NETFX_EXE_CONFIG_XML, encoding="utf-8", newline="\n")
    return config_path


def _verify_onedir_runtime_assets(exe_path: Path) -> None:
    """Vérifie la présence des DLLs critiques pythonnet/clr_loader/webview dans le bundle onedir."""
    internal_dir = exe_path.parent / "_internal"
    if not internal_dir.is_dir():
        return
    required = [
        exe_path.with_name(f"{exe_path.name}.config"),
        internal_dir / "pythonnet" / "runtime" / "Python.Runtime.dll",
        internal_dir / "clr_loader" / "ffi" / "dlls" / "amd64" / "ClrLoader.dll",
        internal_dir / "webview" / "lib" / "Microsoft.Web.WebView2.Core.dll",
    ]
    missing = [str(p.relative_to(exe_path.parent)) for p in required if not p.is_file()]
    if missing:
        raise RuntimeError(
            "Bundle PyInstaller incomplet — fichiers critiques manquants : " + ", ".join(missing)
        )


def _write_embedded_secrets(api_key: str, tasks_api_token: str = "") -> None:
    content = (
        '"""Secrets embarqués au build PyInstaller (généré par build.py, ignoré par Git)."""\n\n'
        f"DEFAULT_GEMINI_API_KEY = {api_key!r}\n"
        f"DEFAULT_TASKS_API_TOKEN = {tasks_api_token!r}\n"
    )
    EMBEDDED_SECRETS_FILE.write_text(content, encoding="utf-8", newline="\n")


def _cleanup_embedded_secrets() -> None:
    if EMBEDDED_SECRETS_FILE.exists():
        EMBEDDED_SECRETS_FILE.unlink()
    pycache = EMBEDDED_SECRETS_FILE.parent / "__pycache__"
    if pycache.is_dir():
        for pyc in pycache.glob("_embedded_secrets*.pyc"):
            try:
                pyc.unlink()
            except OSError:
                pass


def build(*, strict: bool = False) -> Path:
    """Compile `dist/SmartPlanner.exe` via PyInstaller."""
    if not SPEC_FILE.is_file():
        raise FileNotFoundError(f"Fichier spec introuvable : {SPEC_FILE}")
    if not ICON_FILE.is_file():
        raise FileNotFoundError(f"Icône introuvable : {ICON_FILE}")
    if not WEB_INDEX_FILE.is_file():
        raise FileNotFoundError(f"Interface web pywebview introuvable : {WEB_INDEX_FILE}")

    is_public_universal = is_universal_version(APP_VERSION)
    api_key = "" if is_public_universal else get_default_gemini_api_key()
    tasks_api_token = "" if is_public_universal else get_default_tasks_api_token()
    has_creds = CREDENTIALS_FILE.is_file()

    print(f"[build] Version                   : {APP_VERSION}")
    print(f"[build] Icône détectée            : {ICON_FILE.relative_to(ROOT_DIR)}")
    print(f"[build] Interface web détectée    : {WEB_INDEX_FILE.relative_to(ROOT_DIR)}")
    print(f"[build] credentials.json détecté  : {'oui' if has_creds else 'non'}")
    print(f"[build] Clé Gemini par défaut     : {'non (build public universal)' if is_public_universal else ('oui' if api_key else 'non')}")
    print(f"[build] Token API tâches          : {'non (build public universal)' if is_public_universal else ('oui' if tasks_api_token else 'non')}")

    if strict and not has_creds:
        raise RuntimeError("Mode --strict : credentials.json requis à la racine du projet.")
    if strict and not is_public_universal and not api_key:
        raise RuntimeError("Mode --strict : DEFAULT_GEMINI_API_KEY requise (env ou .env).")

    try:
        if api_key or tasks_api_token:
            _write_embedded_secrets(api_key, tasks_api_token)
            print("[build] Module temporaire src/_embedded_secrets.py généré.")

        cmd = [
            sys.executable,
            "-m",
            "PyInstaller",
            "--clean",
            "--noconfirm",
            str(SPEC_FILE),
        ]
        print(f"[build] Exécution : {' '.join(cmd)}")
        subprocess.run(cmd, cwd=str(ROOT_DIR), check=True)
    finally:
        _cleanup_embedded_secrets()
        print("[build] Nettoyage de src/_embedded_secrets.py terminé.")

    built_exe = DIST_EXE if DIST_EXE.is_file() else (DIST_ONEDIR_EXE if DIST_ONEDIR_EXE.is_file() else None)
    if built_exe is None:
        raise RuntimeError(f"Compilation terminée mais ni {DIST_EXE} ni {DIST_ONEDIR_EXE} n'a été trouvé.")

    config_path = _write_netfx_exe_config(built_exe)
    _verify_onedir_runtime_assets(built_exe)

    size_mb = built_exe.stat().st_size / (1024 * 1024)
    print(f"[build] Config .NET générée       : {config_path.relative_to(ROOT_DIR)}")
    print(f"[build] Succès ! Exécutable prêt : {built_exe} ({size_mb:.1f} Mo)")
    return built_exe


def main() -> None:
    parser = argparse.ArgumentParser(description="Compile SmartPlanner.exe via PyInstaller.")
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Échoue si credentials.json ou DEFAULT_GEMINI_API_KEY est manquant.",
    )
    args = parser.parse_args()
    build(strict=args.strict)


if __name__ == "__main__":
    main()
