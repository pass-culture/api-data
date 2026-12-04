"""
Local process manager for `pass-culture-main/api` (pcapi, Flask).

Lets the "Backend Local Tests" Streamlit page start/stop a local `pcapi` process
in the background, as a convenience alternative to the manual steps described in
`docs/backend_testing_guide.md` (section 2 "Lancer les APIs").

Assumes PostgreSQL and Redis are already running via
`docker compose -f docker-compose-backend.yml up --detach postgres postgres-test redis`
(run once per machine/session, not managed here) and that
`pass-culture-main/api/.venv` has already been created (`uv sync` / `pip install`).
"""

import subprocess
import tempfile
from pathlib import Path


# `pass-culture-main/api` is a sibling of `api-data`, both under the workspace root.
# streamlit/services/pcapi_process_manager.py -> services -> streamlit -> recommendation_v2
# -> apps -> api-data -> <workspace root>
PCAPI_DIR = Path(__file__).resolve().parents[5] / "pass-culture-main" / "api"
PCAPI_VENV_PYTHON = PCAPI_DIR / ".venv" / "bin" / "python"
PCAPI_LOG_PATH = Path(tempfile.gettempdir()) / "pcapi_streamlit.log"


def is_pcapi_dir_available() -> bool:
    """Whether `pass-culture-main/api` and its virtualenv are present on this machine."""
    return PCAPI_DIR.is_dir() and PCAPI_VENV_PYTHON.is_file()


def start_pcapi() -> subprocess.Popen:
    """Start `python src/pcapi/app.py` in the background, logging to `PCAPI_LOG_PATH`.

    The working directory is set to `PCAPI_DIR` because `pcapi.settings` loads
    `.env.<ENV>` from a path relative to the current working directory.

    Returns:
        The spawned `subprocess.Popen` handle (store it, e.g. in
        `st.session_state`, to be able to stop it later).

    Raises:
        FileNotFoundError: If `PCAPI_DIR` or its virtualenv don't exist.
    """
    if not is_pcapi_dir_available():
        raise FileNotFoundError(f"pcapi venv not found at {PCAPI_VENV_PYTHON}")

    log_file = PCAPI_LOG_PATH.open("w")
    return subprocess.Popen(
        [str(PCAPI_VENV_PYTHON), "src/pcapi/app.py"],
        cwd=PCAPI_DIR,
        stdout=log_file,
        stderr=subprocess.STDOUT,
    )


def stop_pcapi(process: subprocess.Popen) -> None:
    """Terminate a `pcapi` process previously started with `start_pcapi`."""
    if process.poll() is None:
        process.terminate()


def read_log_tail(max_lines: int = 60) -> str:
    """Return the last `max_lines` lines of the `pcapi` background process log."""
    if not PCAPI_LOG_PATH.is_file():
        return ""
    lines = PCAPI_LOG_PATH.read_text(errors="replace").splitlines()
    return "\n".join(lines[-max_lines:])
