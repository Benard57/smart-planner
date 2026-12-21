"""Génère le manifeste OTA `latest.json` (avec empreinte SHA-256) pour GitHub Releases.

Exemples :
    python scripts/generate_update_manifest.py dist/SmartPlanner.exe --version 0.2.0 \
        --url https://github.com/Benard57/smart-planner/releases/download/v0.2.0/SmartPlanner.exe \
        --notes "Corrections mineures" --output dist/latest.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.updater import compute_sha256  # noqa: E402
from src.version import APP_VERSION, normalize_version, parse_version  # noqa: E402


def generate_manifest(
    artifact_path: Path,
    *,
    version: str,
    url: str,
    notes: str = "",
    output_path: Path | None = None,
) -> dict[str, str]:
    """Calcule le SHA-256 de l'artefact et écrit `latest.json`."""
    resolved = Path(artifact_path)
    if not resolved.is_file():
        raise FileNotFoundError(f"Artefact introuvable : {resolved}")

    parse_version(version)
    clean_version = normalize_version(version)
    clean_url = str(url or "").strip()
    if not clean_url:
        raise ValueError("L'URL de téléchargement (--url) est obligatoire.")

    manifest = {
        "version": clean_version,
        "url": clean_url,
        "sha256": compute_sha256(resolved),
        "notes": str(notes or "").strip(),
    }

    target = Path(output_path) if output_path is not None else (resolved.parent / "latest.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Génère latest.json pour les mises à jour OTA SmartPlanner.")
    parser.add_argument("artifact", type=Path, help="Chemin vers le binaire (.exe ou .zip).")
    parser.add_argument("--version", default=APP_VERSION, help="Version de la release (ex. 0.2.0 ou v0.2.0).")
    parser.add_argument("--url", required=True, help="URL publique directe du fichier .exe ou .zip.")
    parser.add_argument("--notes", default="", help="Notes de version affichées dans l'application.")
    parser.add_argument("--output", type=Path, default=None, help="Chemin de sortie (défaut: latest.json à côté de l'artefact).")
    args = parser.parse_args()

    manifest = generate_manifest(
        args.artifact,
        version=args.version,
        url=args.url,
        notes=args.notes,
        output_path=args.output,
    )
    print(f"[manifest] latest.json généré pour v{manifest['version']} (sha256={manifest['sha256']})")


if __name__ == "__main__":
    main()
