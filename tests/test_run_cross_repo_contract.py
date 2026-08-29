import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class CrossRepoContractRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.api_repo = self.root / "canonical-api"
        self.api_repo.mkdir()
        self.observed = self.root / "interpreter-observation.json"
        self.interpreter_target = self.root / "verified-api-python-target"
        self.interpreter_target.write_text(
            "#!/usr/bin/env python3\n"
            "import json\n"
            "import os\n"
            "from pathlib import Path\n"
            "import sys\n"
            "Path(os.environ['CONTRACT_RUNNER_OBSERVATION']).write_text(\n"
            "    json.dumps({\n"
            "        'argv': sys.argv[1:],\n"
            "        'interpreter': sys.argv[0],\n"
            "        'cwd': os.getcwd(),\n"
            "        'pi_repo': os.environ.get('ROADWATCH_PI_REPO'),\n"
            "        'pythonpath': os.environ.get('PYTHONPATH'),\n"
            "    })\n"
            ")\n",
            encoding="utf-8",
        )
        self.interpreter_target.chmod(0o755)
        self.api_python = self.root / "verified-api-python"
        self.api_python.symlink_to(self.interpreter_target)

    def test_explicit_interpreter_runs_contract_from_separate_api_checkout(self):
        script = Path(__file__).parents[1] / "scripts" / "run_cross_repo_contract.py"
        environment = os.environ | {"CONTRACT_RUNNER_OBSERVATION": str(self.observed)}

        result = subprocess.run(
            [
                sys.executable,
                str(script),
                "--api-repo",
                str(self.api_repo),
                "--api-python",
                str(self.api_python),
            ],
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        observation = json.loads(self.observed.read_text(encoding="utf-8"))
        self.assertEqual(observation["interpreter"], str(self.api_python))
        self.assertEqual(
            observation["argv"],
            ["-m", "pytest", "app/tests/test_pi_connection_contract.py", "-v"],
        )
        self.assertEqual(observation["cwd"], str(self.api_repo.resolve()))
        self.assertEqual(observation["pi_repo"], str(script.parents[1]))
        self.assertEqual(
            observation["pythonpath"].split(os.pathsep)[0], str(script.parents[1])
        )


if __name__ == "__main__":
    unittest.main()
