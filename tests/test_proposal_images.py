"""Exercise embedded proposal figures from Git objects through the model request."""
import base64
import json
import sys
import tempfile
import unittest
from io import BytesIO, StringIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github/scripts"))
from proposal_review import proposal_materials, same_materials
from rubric_review import MAX_IMAGE_BYTES, download_image, extract_image_urls, fetch_image_blocks, main


PNG = b"\x89PNG\r\n\x1a\n"
TASK = "tasks/science/astronomy/period"
FIGURE = TASK + "/figures/curve 1.png"


class ProposalImagesTest(unittest.TestCase):
    def test_commit_images_and_public_attachment_reach_only_the_scientific_request(self):
        remote = "https://github.com/user-attachments/assets/123-abc"
        instruction = f'![overview]({remote})\n\n## Author Information\n### Profile\n![avatar](private.png)\nExpert A'
        scoring = ('See ![curve][curve].\n\n[curve]: <../figures/curve 1.png> "example"\n\n'
                   '<img src="../figures/curve%201.png"> <img src="curve.png">')
        blobs = {"task": instruction.encode(), "criteria": scoring.encode(),
                 "curveA": PNG + b"A", "curveB": PNG + b"B"}

        def api(endpoint):
            key = endpoint.split("/git/")[1]
            if key == "commits/pinned-head":
                return {"tree": {"sha": "root"}}
            for idx, part in enumerate(TASK.split("/")):
                if key == f"trees/{'root' if idx == 0 else idx-1}":
                    return {"tree": [{"path": part, "type": "tree", "sha": str(idx)}]}
            if key == "trees/3?recursive=1":
                paths = {"instruction.md": "task", "tests/verification.md": "criteria",
                         "figures/curve 1.png": "curveA", "tests/curve.png": "curveB",
                         "private.png": "never-read", "other.png": "never-read"}
                return {"truncated": False, "tree": [
                    {"path": name, "sha": sha, "mode": "100644", "size": 10} for name, sha in paths.items()]}
            return {"content": base64.b64encode(blobs[key.removeprefix("blobs/")]).decode()}

        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        with patch("proposal_review.api", side_effect=api):
            target, paths = proposal_materials("repos/a/b", "pinned-head", TASK, Path(temp.name))
        self.assertEqual(paths, [FIGURE, TASK + "/tests/curve.png"])
        responses = [BytesIO(json.dumps({"choices": [{"message": {"content": msg}}]}).encode()) for msg in
                     ("Decision: Accept", "Author-Fit: Direct\nCOI: None")]
        with patch("rubric_review.download_image", return_value=PNG) as get, patch(
                "rubric_review.urlopen", side_effect=responses) as service, patch(
                "rubric_review.review_model", return_value={"model": "test", "endpoint": "https://test.invalid/v1",
                                                           "surface": "openai", "api_key_secret": "TEST_KEY"}):
            with patch.object(sys, "argv", ["rubric_review.py", "--model", "test", "--author-fit", str(target)]), patch(
                    "sys.stdout", new_callable=StringIO) as output:
                main()
            result = json.loads(output.getvalue())
        get.assert_called_once_with(remote)
        self.assertEqual(result["decision"], "Accept")
        first, second = [json.loads(call.args[0].data)["messages"][1]["content"] for call in service.call_args_list]
        self.assertEqual([base64.b64decode(b["image_url"]["url"].split(",")[1]) for b in first[:-1]],
                         [PNG, PNG + b"A", PNG + b"B"])
        self.assertNotIn("avatar", first[-1]["text"])
        self.assertIsInstance(second, str)
        self.assertIn("Expert A", second)

    def test_tbs_file_cli_discovers_images_and_author_fit_is_opt_in(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            target = root / "proposal.md"
            target.write_text("![chart](chart.png)\n\n## Author Information\nExpert A")
            (root / "chart.png").write_bytes(PNG)
            rubric = root / "rubric.md"
            rubric.write_text("Test rubric")
            with patch.object(sys, "argv", ["rubric_review.py", "-m", "test", "-r", str(rubric), str(target)]), patch(
                    "rubric_review.call_llm", return_value="Decision: Accept") as model, patch(
                    "sys.stdout", new_callable=StringIO) as output:
                main()
            model.assert_called_once()
            system, user, model_name = model.call_args.args
            self.assertEqual((system, model_name), ("Test rubric", "test"))
            self.assertEqual(user[0]["type"], "image")
            self.assertNotIn("Expert A", user[-1]["text"])
            self.assertIsNone(json.loads(output.getvalue())["author_fit"])

    def test_image_dependency_invalidates_approval_only_for_referenced_paths(self):
        record = {"path": TASK, "head": "old", "image_paths": [FIGURE]}
        for change, expected in [({"filename": FIGURE}, False),
                                 ({"filename": "archive/new.png", "previous_filename": FIGURE}, False),
                                 ({"filename": TASK + "/figures/unrelated.png"}, True)]:
            with self.subTest(change=change), patch("proposal_review.api", return_value={"status": "ahead", "files": [change]}):
                self.assertEqual(same_materials("repos/a/b", record, "new", TASK), expected)

    def test_image_syntax_ignores_ordinary_links_and_code(self):
        text = '[paper](paper.png) `![example](code.png)`\n\n![actual](graph.png "title")'
        self.assertEqual(extract_image_urls(text), ["graph.png"])

    def test_invalid_oversized_and_missing_images_leave_text_available(self):
        with patch("sys.stderr", new_callable=StringIO), patch(
                "rubric_review.download_image", side_effect=[b"Not a PNG", PNG + bytes(MAX_IMAGE_BYTES), OSError()]):
            self.assertEqual(fetch_image_blocks(["https://example.com/a.png"] * 3, None), [])

    def test_download_never_connects_to_a_private_address(self):
        with patch("rubric_review.socket.getaddrinfo", return_value=[(None, None, None, None, ("127.0.0.1", 443))]), patch(
                "rubric_review.socket.create_connection") as connect, self.assertRaises(ValueError):
            download_image("https://example.test/a.png")
        connect.assert_not_called()
