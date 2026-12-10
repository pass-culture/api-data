"""
Local process manager for `pass-culture-main/api` (pcapi, Flask).

Lets the "Parcours QPI (local)" Streamlit page start/stop a local `pcapi` process
in the background, as a convenience alternative to the manual steps described in
`docs/backend_testing_guide.md` (section 2 "Lancer les APIs"), and seed a test user
through `flask shell` (section 3 "Obtenir un utilisateur de test").

Assumes PostgreSQL and Redis are already running via
`docker compose -f docker-compose-backend.yml up --detach postgres postgres-test redis`
(run once per machine/session, not managed here) and that
`pass-culture-main/api/.venv` has already been created (`uv sync` / `pip install`).
The `pass-culture-main` location is configurable, see `pass_culture_main_location.py`.
"""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from services.pass_culture_main_location import get_pcapi_dir


PCAPI_LOG_PATH = Path(tempfile.gettempdir()) / "pcapi_streamlit.log"


def get_pcapi_venv_python() -> Path:
    return get_pcapi_dir() / ".venv" / "bin" / "python"


def get_pcapi_venv_flask() -> Path:
    return get_pcapi_dir() / ".venv" / "bin" / "flask"


def is_pcapi_dir_available() -> bool:
    """Whether `pass-culture-main/api` and its virtualenv are present on this machine."""
    return get_pcapi_dir().is_dir() and get_pcapi_venv_python().is_file()


def start_pcapi() -> subprocess.Popen:
    """Start `python src/pcapi/app.py` in the background, logging to `PCAPI_LOG_PATH`.

    The working directory is set to `get_pcapi_dir()` because `pcapi.settings` loads
    `.env.<ENV>` from a path relative to the current working directory.

    Returns:
        The spawned `subprocess.Popen` handle (store it, e.g. in
        `st.session_state`, to be able to stop it later).

    Raises:
        FileNotFoundError: If the pcapi directory or its virtualenv don't exist.
    """
    if not is_pcapi_dir_available():
        raise FileNotFoundError(f"pcapi venv not found at {get_pcapi_venv_python()}")

    log_file = PCAPI_LOG_PATH.open("w")
    return subprocess.Popen(
        [str(get_pcapi_venv_python()), "src/pcapi/app.py"],
        cwd=get_pcapi_dir(),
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


_CREATE_USER_RESULT_MARKER = "QPI_WORKFLOW_USER_RESULT"
_CREATE_USER_RESULT_PATTERN = re.compile(rf"{_CREATE_USER_RESULT_MARKER} (\{{.*\}})")
# The email is passed through an env var (never interpolated into the script) and the
# factory sets the password to `settings.TEST_DEFAULT_PASSWORD`. No compound statements,
# so that the script behaves the same whether `flask shell` uses IPython or the plain REPL.
_CREATE_USER_SCRIPT = f"""
import json, os
from pcapi.core.users.factories import BeneficiaryGrant18Factory
from pcapi.core.users.models import User
from pcapi.models import db
email = os.environ["QPI_WORKFLOW_USER_EMAIL"]
user = db.session.query(User).filter_by(email=email).one_or_none()
created = user is None
user = user or BeneficiaryGrant18Factory(email=email)
db.session.commit()
print("{_CREATE_USER_RESULT_MARKER} " + json.dumps({{"id": user.id, "email": user.email, "created": created}}))
"""


def create_or_get_test_user(email: str, timeout_seconds: int = 120) -> dict:
    """Get the pcapi user with this email, or create it with `BeneficiaryGrant18Factory`.

    Runs `flask shell` in pcapi's virtualenv (requires PostgreSQL to be up, not pcapi itself).

    Returns:
        `{"id": int, "email": str, "created": bool}`.

    Raises:
        FileNotFoundError: If pcapi's virtualenv isn't available.
        RuntimeError: If the script fails or its output can't be parsed (includes the output tail).
    """
    if not (is_pcapi_dir_available() and get_pcapi_venv_flask().is_file()):
        raise FileNotFoundError(f"flask not found at {get_pcapi_venv_flask()}")

    completed_process = subprocess.run(
        [str(get_pcapi_venv_flask()), "shell"],
        cwd=get_pcapi_dir(),
        input=_CREATE_USER_SCRIPT,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        env={**os.environ, "QPI_WORKFLOW_USER_EMAIL": email},
        check=False,
    )
    output = f"{completed_process.stdout}\n{completed_process.stderr}"
    match = _CREATE_USER_RESULT_PATTERN.search(completed_process.stdout)
    if match is None:
        output_tail = "\n".join(output.strip().splitlines()[-30:])
        raise RuntimeError(f"flask shell failed (exit code {completed_process.returncode}):\n{output_tail}")
    return json.loads(match.group(1))
