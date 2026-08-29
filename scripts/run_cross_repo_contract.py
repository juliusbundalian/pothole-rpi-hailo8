"""Run the local API/Pi fixture contract test without network or hardware."""

import argparse
import os
from pathlib import Path
import subprocess


def is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def main_checkout_root(pi_root: Path) -> Path:
    common_dir = subprocess.run(
        ["git", "-C", str(pi_root), "rev-parse", "--git-common-dir"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return Path(common_dir).resolve().parent


def discovered_api_repo(pi_root: Path) -> Path:
    local_candidate = (pi_root / ".roadwatch-api-worktree").resolve()
    if local_candidate.is_dir() and is_within(local_candidate, pi_root):
        return local_candidate

    main_root = main_checkout_root(pi_root)
    main_candidate = (main_root / ".roadwatch-api-worktree").resolve()
    if main_candidate.is_dir() and is_within(main_candidate, main_root):
        return main_candidate

    raise FileNotFoundError(
        "Could not find a local .roadwatch-api-worktree under the Pi or main checkout"
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run the local Pi/API fixture contract gate."
    )
    parser.add_argument(
        "--api-repo",
        type=Path,
        help="API repository path; overrides automatic local discovery.",
    )
    parser.add_argument(
        "--api-python",
        type=Path,
        help="API Python interpreter path; defaults to the API checkout virtualenv.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    pi_root = Path(__file__).resolve().parents[1]
    api_repo = args.api_repo.resolve() if args.api_repo else discovered_api_repo(pi_root)
    api_python = (
        args.api_python.absolute()
        if args.api_python
        else api_repo / ".venv" / "bin" / "python"
    )
    if not api_python.resolve().is_file():
        raise FileNotFoundError(f"API Python interpreter not found: {api_python}")

    environment = os.environ.copy()
    environment["ROADWATCH_PI_REPO"] = str(pi_root)
    python_path = environment.get("PYTHONPATH")
    environment["PYTHONPATH"] = (
        os.pathsep.join((str(pi_root), python_path))
        if python_path
        else str(pi_root)
    )
    result = subprocess.run(
        [
            str(api_python),
            "-m",
            "pytest",
            "app/tests/test_pi_connection_contract.py",
            "-v",
        ],
        cwd=api_repo,
        env=environment,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
