"""Exercise actual files from a committed expert submission."""

import json
from pathlib import Path
import subprocess
import tempfile
import sys
import unittest
from unittest.mock import MagicMock, patch
import zipfile

from scripts.inspect_materials import data_sample, data_urls, inspect, probe_url, tool_example


class MaterialsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name).resolve()
        self.root = self.repo / "tasks/physical-sciences/astronomy/orbit"
        self.write("instruction.md", "根据光变曲线估计周期")
        self.write("solution/method.md", "用参考星校正")
        self.write("tests/verification.md", "单位为秒，误差 1%")
        self.write("data/light.csv", "time,flux\n0,3\n1,4\n")
        self.git("init", "-q")

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), *args]).decode().strip()

    def report(self):
        self.git("add", ".")
        self.git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "material test")
        return inspect(self.repo, self.root.relative_to(self.repo).as_posix(), self.git("rev-parse", "HEAD"), set(), "unused")

    def test_solution_score_data_and_word(self):
        path = self.root / "instruction.docx"
        with zipfile.ZipFile(path, "w") as doc:
            doc.writestr("word/document.xml", '<w:t xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">任务目标</w:t>')
        r = self.report()
        self.assertEqual(r["issues"], [])
        self.assertIn("time, flux", r["sources"]["data/light.csv"]["sample"])
        self.assertEqual(r["sources"]["instruction.docx"]["excerpt"], "任务目标")
        self.assertEqual(r["sources"]["solution/method.md"]["excerpt"], "用参考星校正")
        self.write("data/light.csv", "time,flux\n0,3,4\n")
        new = self.report()
        self.assertNotEqual(new["tree"], r["tree"])
        self.assertTrue(any("列数" in msg for msg in new["issues"]))

    def test_draft_workflow_accepts_word_original_without_harbor_package(self):
        (self.root / "instruction.md").unlink()
        with zipfile.ZipFile(self.root / "instruction.docx", "w") as doc:
            doc.writestr("word/document.xml", '<w:t xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">专家原稿</w:t>')
        self.git("-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "--allow-empty", "-qm", "base")
        base = self.git("rev-parse", "HEAD")
        self.report()
        engine = Path(__file__).resolve().parents[1]
        subprocess.run([sys.executable, str(engine / "scripts/check_pr.py"), base, "HEAD"], cwd=self.repo, check=True)
        output = self.repo / "report.json"
        subprocess.run([sys.executable, "-m", "scripts.inspect_materials", str(self.repo), base, str(output)],
                       cwd=engine, check=True)
        report = json.loads(output.read_text())
        self.assertEqual(report["task"], "tasks/physical-sciences/astronomy/orbit")
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["sources"]["instruction.docx"]["excerpt"], "专家原稿")

    def test_build_config_does_not_change_reviewed_material_version(self):
        original = self.report()
        self.write("environment/Dockerfile", "FROM scratch")
        self.assertEqual(self.report()["tree"], original["tree"])
        self.write("solution/solve.sh", "echo 3")
        updated = self.report()
        self.assertNotEqual(updated["tree"], original["tree"])
        self.assertIn("solution/solve.sh", updated["sources"])

    def test_review_committed_input_expected_output_and_grading_reference(self):
        self.write("solution/expected/result.csv", "period_days\n2.5\n")
        self.write("tests/reference/measured.csv", "period_days\n2.5\n")
        self.write("instruction.md", "Read `data/missing.csv` and return period_days.")
        report = self.report()
        self.assertEqual(report["sources"]["solution/expected/result.csv"]["role"], "expected")
        self.assertEqual(report["sources"]["tests/reference/measured.csv"]["role"], "reference")
        self.assertTrue(any("data/missing.csv" in issue for issue in report["issues"]))

    def test_optional_tools_and_non_executable_description(self):
        self.write("tools/mcp.md", "接口说明")
        self.assertIn("最小调用示例", " ".join(self.report()["issues"]))

    def test_downloaded_sample_is_parsed(self):
        urls = data_urls("instruction.md", "## 数据集\nhttps://science.example/orbit.csv\n## 参考文献\nhttps://example.org")
        self.assertEqual(urls, ["https://science.example/orbit.csv"])
        response = MagicMock()
        response.status, response.headers = 200, {}
        response.read.return_value = b"time,flux\n0,3\n"
        opener = MagicMock()
        opener.open.return_value.__enter__.return_value = response
        with patch("scripts.inspect_materials.build_opener", return_value=opener):
            summary = probe_url(urls[0], {"science.example"})
        self.assertIn("time, flux", summary)
        self.assertIn("SHA256", summary)

    def test_pdb_coordinates_are_sampled(self):
        pdb = b"ATOM      1  CA  GLY A   1      11.104  13.207   2.100  1.00 20.00           C\n"
        self.assertIn("1 条坐标", data_sample("input.pdb", pdb))
        with self.assertRaises(ValueError):
            data_sample("input.pdb", b"not coordinates")

    def test_documented_tool_example_has_an_assertion(self):
        self.write("tools/README.md", "## 调用示例\n```sh\necho 4\n```\n## 预期输出\n```text\n4\n```")
        entry, command = tool_example(self.root, ["tools/README.md"])
        self.assertEqual(entry, "tools/README.md")
        self.assertIn("cmp", command[1])
        self.assertEqual(command[-2:], ["echo 4", "4"])

    def test_tool_failure_is_returned(self):
        self.write("tools/smoke.sh", "exit 1")
        with patch("scripts.inspect_materials.smoke", side_effect=ValueError("退出码 1")):
            self.assertIn("退出码 1", " ".join(self.report()["issues"]))

    def test_private_links_and_symlinks(self):
        self.write("data/download.md", "https://example.invalid/data.csv?sig=secret")
        (self.root / "solution/link").symlink_to("/etc/hosts")
        r = self.report()
        self.assertEqual(len(r["issues"]), 2)
        self.assertNotIn("secret", json.dumps(r))
        with self.assertRaises(ValueError):
            probe_url("http://localhost/d.csv", set())
