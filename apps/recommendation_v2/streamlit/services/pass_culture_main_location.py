"""
Location of the local `pass-culture-main` repository (pcapi lives in its `api/` folder).

The repository isn't at the same place for everyone, and there is no default: the path must be
chosen once from the "Parcours QPI (local)" page, which saves it in `LOCAL_SETTINGS_PATH`
(gitignored). Until then the page blocks the workflow and asks for it.

Paths are resolved at call time (never cached at import), so a path saved from the page is
used immediately by the other services.
"""

import json
import platform
import subprocess
import sys
from pathlib import Path


LOCAL_SETTINGS_PATH = Path(__file__).resolve().parents[1] / ".qpi_workflow_settings.json"
_LOCAL_SETTINGS_KEY = "pass_culture_main_dir"
_DIRECTORY_PICKER_PROMPT = "Sélectionner le repo pass-culture-main"
_DIRECTORY_PICKER_TIMEOUT_SECONDS = 600


class PassCultureMainDirNotConfiguredError(RuntimeError):
    """Raised when a pcapi path is needed but no `pass-culture-main` location has been saved yet."""


def get_pass_culture_main_dir() -> Path | None:
    """The saved `pass-culture-main` repository path, or None if none has been saved yet."""
    if not LOCAL_SETTINGS_PATH.is_file():
        return None
    try:
        saved_dir = json.loads(LOCAL_SETTINGS_PATH.read_text()).get(_LOCAL_SETTINGS_KEY)
    except (OSError, ValueError, AttributeError):
        return None
    return Path(saved_dir).expanduser() if saved_dir else None


def get_pcapi_dir() -> Path:
    """`<pass-culture-main>/api`, pcapi's working directory."""
    pass_culture_main_dir = get_pass_culture_main_dir()
    if pass_culture_main_dir is None:
        raise PassCultureMainDirNotConfiguredError(
            "Emplacement du repo pass-culture-main non renseigné (page « Parcours QPI (local) »)."
        )
    return pass_culture_main_dir / "api"


def get_pass_culture_main_dir_error(pass_culture_main_dir: Path | None) -> str | None:
    """Why this path isn't a usable `pass-culture-main` checkout, or None if it is."""
    if pass_culture_main_dir is None:
        return "Emplacement du repo pass-culture-main non renseigné : sélectionnez-le ci-dessous."
    if not pass_culture_main_dir.is_dir():
        return f"Dossier introuvable : `{pass_culture_main_dir}`"
    if not (pass_culture_main_dir / "api" / "src" / "pcapi").is_dir():
        return f"`{pass_culture_main_dir}` n'est pas le repo pass-culture-main (pas de `api/src/pcapi`)."
    return None


def save_pass_culture_main_dir(pass_culture_main_dir: Path) -> None:
    """Persist the path in `LOCAL_SETTINGS_PATH` so it's reused on the next launches."""
    LOCAL_SETTINGS_PATH.write_text(json.dumps({_LOCAL_SETTINGS_KEY: str(pass_culture_main_dir)}, indent=2) + "\n")


def pick_directory(initial_dir: Path | None = None) -> Path | None:
    """Open the OS folder picker (Streamlit runs locally) and return the chosen folder, or None if cancelled.

    Raises RuntimeError when no native picker is available (e.g. headless machine).
    """
    start_dir = initial_dir if initial_dir is not None and initial_dir.is_dir() else Path.home()
    if platform.system() == "Darwin":
        command = [
            "osascript",
            "-e",
            f'POSIX path of (choose folder with prompt "{_DIRECTORY_PICKER_PROMPT}" '
            f'default location (POSIX file "{start_dir}"))',
        ]
    else:
        # Tk must own the main thread: run it in a child process, not in Streamlit's script thread.
        tk_script = (
            "import sys, tkinter, tkinter.filedialog as fd\n"
            "root = tkinter.Tk(); root.withdraw(); root.attributes('-topmost', True)\n"
            "print(fd.askdirectory(initialdir=sys.argv[1], title=sys.argv[2]) or '')\n"
        )
        command = [sys.executable, "-c", tk_script, str(start_dir), _DIRECTORY_PICKER_PROMPT]

    try:
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=_DIRECTORY_PICKER_TIMEOUT_SECONDS, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RuntimeError(f"Impossible d'ouvrir l'explorateur de fichiers : {error}") from error

    chosen_dir = result.stdout.strip()
    if result.returncode != 0:
        # osascript exits with -128 ("User canceled") when the dialog is dismissed.
        if "-128" in result.stderr:
            return None
        raise RuntimeError(f"Impossible d'ouvrir l'explorateur de fichiers : {result.stderr.strip()}")
    return Path(chosen_dir) if chosen_dir else None
