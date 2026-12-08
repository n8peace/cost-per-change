import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "cost_per_change.py"


class CliTest(unittest.TestCase):
    def test_self_test(self):
        result = subprocess.run([sys.executable, str(SCRIPT), "--self-test"],
                                text=True, capture_output=True, check=True)
        self.assertEqual(result.stdout.strip(), "self-test ok")

    def test_json_fixture(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            repo = base / "fixture"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test Contributor"], check=True)
            subprocess.run(["git", "-C", str(repo), "config", "user.email", ""], check=True)
            (repo / "sample.txt").write_text("content\n")
            subprocess.run(["git", "-C", str(repo), "add", "sample.txt"], check=True)
            env = dict(os.environ, GIT_AUTHOR_DATE="2026-01-02T12:00:00Z",
                       GIT_COMMITTER_DATE="2026-01-02T12:00:00Z")
            subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "ship sample"],
                           env=env, check=True)
            log = base / "session.jsonl"
            log.write_text(json.dumps({"cwd": str(repo), "type": "assistant",
                                       "timestamp": "2026-01-02T10:00:00Z",
                                       "message": {"id": "one", "model": "claude-haiku",
                                                   "usage": {"input_tokens": 12,
                                                             "output_tokens": 8}}}) + "\n")
            config = base / "config.toml"
            config.write_text(f'claude_logs = "{log}"\ncodex_logs = "{base / "missing"}"\n'
                              f'repos = ["{repo}"]\n')
            result = subprocess.run([sys.executable, str(SCRIPT), "--config", str(config),
                                     "--since", "2026-01-01", "--until", "2026-01-04",
                                     "--json"], text=True, capture_output=True, check=True)
            rows = json.loads(result.stdout)
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["claude"], {"Haiku": 20})
            self.assertEqual(rows[0]["shipped_changes"], 1)
            self.assertEqual(rows[0]["tokens_per_change"], 20)


if __name__ == "__main__":
    unittest.main()
