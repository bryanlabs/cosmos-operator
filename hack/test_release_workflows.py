"""Local release gate checks: python3 -m unittest discover -s hack -p 'test_*.py'.

Requires PyYAML. These checks do not build images or contact a registry.
"""

from pathlib import Path
import subprocess
import unittest

import yaml


WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"


def workflow(name):
    return yaml.safe_load((WORKFLOWS / name).read_text())


class ReleaseGateTests(unittest.TestCase):
    def setUp(self):
        self.publisher = workflow("publish-image.yaml")
        self.steps = self.publisher["jobs"]["build-scan-and-push"]["steps"]

    def test_both_entrypoints_require_unit_and_control_plane_tests(self):
        for name in ("release.yaml", "manual-release.yaml"):
            with self.subTest(workflow=name):
                jobs = workflow(name)["jobs"]
                release = jobs["build-and-push-image"]
                self.assertEqual(release["needs"], "test")
                self.assertEqual(release["uses"], "./.github/workflows/publish-image.yaml")
                self.assertNotIn("if", release)
                test = jobs["test"]
                self.assertNotIn("continue-on-error", test)
                commands = [step.get("run") for step in test["steps"]]
                self.assertIn("go test ./...", commands)
                self.assertIn("make test-envtest", commands)
                for step in test["steps"]:
                    self.assertNotIn("continue-on-error", step)
                    self.assertNotIn("if", step)

    def test_each_architecture_is_built_without_pushing(self):
        builds = [step for step in self.steps if step.get("uses", "").startswith("docker/build-push-action@")]
        self.assertEqual(len(builds), 2)
        for arch, step in zip(("amd64", "arm64"), builds):
            self.assertIs(step["with"]["push"], False)
            self.assertEqual(step["with"]["platforms"], f"linux/{arch}")
            self.assertEqual(step["with"]["outputs"], f"type=docker,dest=${{{{ runner.temp }}}}/image-{arch}.tar")
            self.assertEqual(step["with"]["tags"], f"local/cosmos-operator:{arch}")

    def test_scan_precedes_all_registry_writes(self):
        names = [step.get("name", "") for step in self.steps]
        scan = names.index("Scan both archives before publishing")
        login = names.index("Log in to the Container registry")
        publish = names.index("Publish scanned archives and multi-architecture manifest")
        self.assertLess(scan, login)
        self.assertLess(login, publish)
        for index, step in enumerate(self.steps):
            self.assertNotIn("continue-on-error", step)
            self.assertNotIn("if", step)
            if "docker push" in step.get("run", ""):
                self.assertGreater(index, scan)

    def test_scan_is_fail_closed_and_covers_both_archives(self):
        scan = next(step["run"] for step in self.steps if step.get("name") == "Scan both archives before publishing")
        self.assertIn("set -euo pipefail", scan)
        self.assertIn("for arch in amd64 arm64; do", scan)
        self.assertIn('--input "/artifacts/image-$arch.tar"', scan)
        self.assertIn("--exit-code 1 --severity CRITICAL --ignore-unfixed", scan)
        self.assertIn('[ "$i" -lt 3 ] || exit 1', scan)
        self.assertNotIn("|| true", scan)

    def test_publication_loads_scanned_archives_without_rebuilding(self):
        publish = self.steps[-1]["run"]
        self.assertIn('docker load --input "$RUNNER_TEMP/image-$arch.tar"', publish)
        self.assertIn('docker tag "local/cosmos-operator:$arch"', publish)
        self.assertIn('scan-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT-$arch', publish)
        self.assertIn('docker buildx imagetools create "${tags[@]}" "${refs[@]}"', publish)
        self.assertNotIn("build-push-action", str(self.steps[-1]))
        self.assertNotIn("docker build ", publish)

    def test_shell_blocks_parse(self):
        for name in ("release.yaml", "manual-release.yaml", "publish-image.yaml"):
            for job in workflow(name)["jobs"].values():
                for step in job.get("steps", []):
                    if "run" in step:
                        result = subprocess.run(["bash", "-n"], input=step["run"], text=True, capture_output=True)
                        self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == "__main__":
    unittest.main()
