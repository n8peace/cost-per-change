#!/usr/bin/env python3
"""Count local AI coding tokens per change shipped on a git default branch."""

import argparse
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
import fnmatch
import glob
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError):
        return None


def number(value):
    return int(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0 else 0


def run(args, **kwargs):
    return subprocess.check_output(args, text=True, stderr=subprocess.DEVNULL, **kwargs)


def git(repo, *args, runner=run):
    return runner(["git", "-C", str(repo), *args]).strip()


def root_for(path, runner=run):
    try:
        return str(Path(git(path, "rev-parse", "--show-toplevel", runner=runner)).resolve())
    except (OSError, subprocess.CalledProcessError):
        return None


def paths_for(patterns):
    found = set()
    for pattern in patterns:
        expanded = os.path.expanduser(str(pattern))
        found.update(glob.glob(expanded, recursive=True))
    return sorted(found)


def excluded(path, patterns):
    path = str(path)
    return any(fnmatch.fnmatch(path, os.path.expanduser(str(pattern))) or
               fnmatch.fnmatch(path + "/", os.path.expanduser(str(pattern)).rstrip("/") + "/*")
               for pattern in patterns)


def family(model):
    name = str(model or "").lower()
    for label in ("opus", "sonnet", "haiku", "fable"):
        if label in name:
            return label.title()
    return "Other"


def claude_usage(path, start, end):
    seen = {}
    cwd = None
    try:
        lines = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return None, Counter()
    with lines:
        for line in lines:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            if isinstance(item.get("cwd"), str):
                cwd = item["cwd"]
            if item.get("type") != "assistant":
                continue
            when = timestamp(item.get("timestamp"))
            if when is None or not start <= when < end:
                continue
            message = item.get("message") or {}
            if not isinstance(message, dict):
                continue
            usage = message.get("usage") or {}
            if not isinstance(usage, dict):
                continue
            key = message.get("id") or item.get("uuid")
            if not key:
                continue
            tokens = sum(number(usage.get(field)) for field in
                         ("input_tokens", "output_tokens", "cache_read_input_tokens",
                          "cache_creation_input_tokens"))
            seen[key] = (family(message.get("model")), tokens)
    totals = Counter()
    for model, tokens in seen.values():
        totals[model] += tokens
    return cwd, totals


def codex_usage(path, start, end):
    cwd = None
    model = "unknown"
    events = []
    try:
        lines = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return None, Counter()
    with lines:
        for line in lines:
            try:
                item = json.loads(line)
            except ValueError:
                continue
            if not isinstance(item, dict):
                continue
            payload = item.get("payload") or {}
            if not isinstance(payload, dict):
                continue
            if item.get("type") in ("session_meta", "turn_context"):
                if isinstance(payload.get("cwd"), str):
                    cwd = payload["cwd"]
                if isinstance(payload.get("model"), str):
                    model = payload["model"]
            if payload.get("type") != "token_count":
                continue
            usage = (payload.get("info") or {}).get("total_token_usage") or {}
            if not isinstance(usage, dict) or "total_tokens" not in usage:
                continue
            when = timestamp(item.get("timestamp"))
            if when is not None:
                events.append((when, model, number(usage["total_tokens"])))
    totals = Counter()
    previous = 0
    for when, model, cumulative in sorted(events, key=lambda event: event[0]):
        delta = cumulative - previous if cumulative >= previous else cumulative
        if start <= when < end and delta > 0:
            totals[model] += delta
        previous = cumulative
    return cwd, totals


def branch_for(repo, configured, runner=run):
    if configured:
        return configured
    try:
        symbolic = git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", runner=runner)
        return symbolic.rsplit("/", 1)[-1]
    except (OSError, subprocess.CalledProcessError):
        pass
    for branch in ("main", "master"):
        try:
            git(repo, "rev-parse", "--verify", "refs/heads/" + branch, runner=runner)
            return branch
        except (OSError, subprocess.CalledProcessError):
            pass
    try:
        return git(repo, "branch", "--show-current", runner=runner) or None
    except (OSError, subprocess.CalledProcessError):
        return None


def commits(repo, branch, start, end, first_parent=False, runner=run):
    args = ["log", branch, "--no-merges", "--format=%x1e%H%x00%cI%x00%B%x00",
            "--name-only", "--since=" + start.isoformat(), "--until=" + end.isoformat()]
    if first_parent:
        args.append("--first-parent")
    try:
        raw = git(repo, *args, runner=runner)
    except (OSError, subprocess.CalledProcessError):
        return []
    result = []
    for record in raw.split("\x1e"):
        parts = record.split("\x00", 3)
        if len(parts) != 4:
            continue
        sha, when, message, files = parts
        at = timestamp(when)
        if at is not None and start <= at < end:
            result.append({"sha": sha, "time": at, "subject": message.splitlines()[0] if message else "",
                           "message": message, "files": set(files.splitlines()) - {""}})
    return result


def pull_requests(repo, branch, start, end, runner=run):
    if not shutil.which("gh"):
        return []
    fields = "number,mergedAt,mergeCommit,commits,files,title"
    try:
        raw = runner(["gh", "pr", "list", "--state", "merged", "--base", branch,
                      "--limit", "1000", "--json", fields], cwd=repo)
        items = json.loads(raw)
    except (OSError, subprocess.CalledProcessError, ValueError):
        return []
    result = []
    for item in items:
        at = timestamp(item.get("mergedAt"))
        if at is None or not start <= at < end:
            continue
        merge = item.get("mergeCommit") or {}
        shas = {str(commit.get("oid")) for commit in item.get("commits") or [] if commit.get("oid")}
        if merge.get("oid"):
            shas.add(str(merge["oid"]))
        result.append({"time": at, "sha": str(merge.get("oid") or ""),
                       "subject": str(item.get("title") or ""),
                       "files": {str(f.get("path")) for f in item.get("files") or [] if f.get("path")},
                       "shas": shas, "number": item.get("number")})
    return result


def is_fix(message, words):
    first = message.splitlines()[0].casefold() if message else ""
    return any(re.search(r"(?<!\w)" + re.escape(word.casefold()) + r"(?=\b|:|\()", first)
               for word in words if word)


def is_revert(candidate, change):
    message = candidate["message"]
    targets = re.findall(r"This reverts commit ([0-9a-f]{7,40})", message, re.I)
    if change["sha"] and any(change["sha"].startswith(target) for target in targets):
        return True
    return candidate["subject"].startswith("Revert ") and \
        candidate["subject"][7:].strip().strip('"') == change["subject"]


def quality(changes, candidates, window_days, now, fix_words):
    window = timedelta(days=window_days)
    mature = redone = 0
    for change in changes:
        if change["time"] + window > now:
            continue
        mature += 1
        for candidate in candidates:
            if not change["time"] < candidate["time"] <= change["time"] + window:
                continue
            if change["files"] & candidate["files"] and \
                    (is_fix(candidate["message"], fix_words) or is_revert(candidate, change)):
                redone += 1
                break
    return {"redone": redone, "mature": mature, "share": redone / mature if mature else None}


def report(config, start, end, repo_args=(), runner=run, now=None):
    now = now or datetime.now(timezone.utc)
    excludes = config.get("exclude_paths", [])
    repo_paths = paths_for([*config.get("repos", []), *repo_args])
    roots = {root_for(path, runner) for path in repo_paths if not excluded(path, excludes)}
    usage = defaultdict(lambda: {"claude": Counter(), "codex": Counter()})
    cwd_roots = {}
    for kind, key, parser in (("claude", "claude_logs", claude_usage),
                              ("codex", "codex_logs", codex_usage)):
        for path in paths_for([config.get(key, "")]):
            if not path.endswith(".jsonl") or excluded(path, excludes):
                continue
            try:
                if os.path.getmtime(path) < start.timestamp():
                    continue
            except OSError:
                continue
            cwd, tokens = parser(path, start, end)
            if not cwd or not sum(tokens.values()) or excluded(cwd, excludes):
                continue
            if cwd not in cwd_roots:
                cwd_roots[cwd] = root_for(cwd, runner)
            root = cwd_roots[cwd]
            if root and not excluded(root, excludes):
                roots.add(root)
                usage[root][kind].update(tokens)
    roots.discard(None)
    rows = []
    window_days = int(config.get("window_days", 7))
    if window_days < 1:
        raise ValueError("window_days must be positive")
    fix_words = config.get("fix_words", ["fix", "fixup", "hotfix", "revert"])
    labels = config.get("product_names", {})
    for root in sorted(roots):
        branch = branch_for(root, config.get("default_branch"), runner)
        if not branch:
            continue
        prs = pull_requests(root, branch, start, end, runner)
        all_commits = commits(root, branch, start, min(now, end + timedelta(days=window_days)), runner=runner)
        direct = commits(root, branch, start, end, first_parent=True, runner=runner)
        pr_shas = set().union(*(pr["shas"] for pr in prs)) if prs else set()
        pr_numbers = {str(pr["number"]) for pr in prs}
        direct = [commit for commit in direct if commit["sha"] not in pr_shas and
                  not (pr_numbers and re.search(r"\(#(" + "|".join(map(re.escape, pr_numbers)) + r")\)$",
                                                commit["subject"]))]
        changes = [*prs, *direct]
        for pr in prs:
            if not pr["files"] and pr["sha"]:
                try:
                    pr["files"] = set(git(root, "diff", "--name-only", pr["sha"] + "^1",
                                               pr["sha"], runner=runner).splitlines())
                except (OSError, subprocess.CalledProcessError):
                    pass
        q = quality(changes, all_commits, window_days, now, fix_words)
        label = next((str(value) for pattern, value in labels.items()
                      if fnmatch.fnmatch(root, os.path.expanduser(pattern))), Path(root).name)
        claude = dict(sorted(usage[root]["claude"].items()))
        codex = dict(sorted(usage[root]["codex"].items()))
        total = sum(claude.values()) + sum(codex.values())
        rows.append({"repo": root, "product": label, "claude": claude, "codex": codex,
                     "merged_prs": len(prs), "direct_commits": len(direct),
                     "shipped_changes": len(changes), "tokens": total,
                     "tokens_per_change": total / len(changes) if changes else None,
                     "quality": q})
    return rows


def table(rows):
    headers = ("Repo", "Product", "Claude by family", "Codex by model", "PRs", "Direct", "Changes",
               "Tokens/change", "Fix/revert share")
    body = []
    for row in rows:
        models = lambda values: ", ".join(f"{key}:{value:,}" for key, value in values.items()) or "-"
        q = row["quality"]
        body.append((row["repo"], row["product"], models(row["claude"]), models(row["codex"]),
                     str(row["merged_prs"]), str(row["direct_commits"]),
                     str(row["shipped_changes"]),
                     f'{row["tokens_per_change"]:,.0f}' if row["tokens_per_change"] is not None else "n/a",
                     f'{q["share"]:.1%} ({q["redone"]}/{q["mature"]})' if q["share"] is not None else "n/a"))
    widths = [max(len(str(value)) for value in column) for column in zip(headers, *body)] if body else list(map(len, headers))
    lines = ["  ".join(value.ljust(width) for value, width in zip(headers, widths)),
             "  ".join("-" * width for width in widths)]
    lines += ["  ".join(value.ljust(width) for value, width in zip(row, widths)) for row in body]
    return "\n".join(lines)


def load_config(path):
    if not path.is_file():
        return {}
    with path.open("rb") as stream:
        return tomllib.load(stream)


def self_test():
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp)
        repo = base / "sample"
        repo.mkdir()
        subprocess.check_call(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.name", "Test Contributor")
        git(repo, "config", "user.email", "")

        def commit(name, contents, subject, when):
            (repo / name).write_text(contents)
            git(repo, "add", name)
            env = dict(os.environ, GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)
            subprocess.check_call(["git", "-C", str(repo), "commit", "-q", "-m", subject], env=env)
            return git(repo, "rev-parse", "HEAD")

        first = commit("one.txt", "one\n", "feature one", "2026-01-02T12:00:00Z")
        commit("one.txt", "fixed\n", "fix: one", "2026-01-03T12:00:00Z")
        second = commit("two.txt", "two\n", "feature two", "2026-01-04T12:00:00Z")
        env = dict(os.environ, GIT_AUTHOR_DATE="2026-01-05T12:00:00Z",
                   GIT_COMMITTER_DATE="2026-01-05T12:00:00Z")
        subprocess.check_call(["git", "-C", str(repo), "revert", "--no-edit", second],
                              stdout=subprocess.DEVNULL, env=env)
        claude = base / "claude.jsonl"
        claude.write_text("\n".join(json.dumps(item) for item in [
            {"cwd": str(repo), "type": "assistant", "timestamp": "2026-01-02T10:00:00Z",
             "message": {"id": "a", "model": "claude-sonnet", "usage": {
                 "input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 30,
                 "cache_creation_input_tokens": 40}}},
            {"cwd": str(repo), "type": "assistant", "timestamp": "2026-01-02T10:00:00Z",
             "message": {"id": "a", "model": "claude-sonnet", "usage": {
                 "input_tokens": 10, "output_tokens": 20, "cache_read_input_tokens": 30,
                 "cache_creation_input_tokens": 40}}}]) + "\n")
        codex = base / "codex.jsonl"
        codex.write_text("\n".join(json.dumps(item) for item in [
            {"type": "session_meta", "payload": {"cwd": str(repo)}},
            {"type": "turn_context", "payload": {"model": "gpt-test"}},
            {"timestamp": "2026-01-02T11:00:00Z", "payload": {"type": "token_count",
             "info": {"total_token_usage": {"total_tokens": 50}}}},
            {"timestamp": "2026-01-03T11:00:00Z", "payload": {"type": "token_count",
             "info": {"total_token_usage": {"total_tokens": 150}}}}]) + "\n")

        def fake_run(args, **kwargs):
            if args[:3] == ["gh", "pr", "list"]:
                return json.dumps([{"number": 9, "mergedAt": "2026-01-04T12:00:00Z",
                                    "mergeCommit": {"oid": second},
                                    "commits": [{"oid": second}], "files": [{"path": "two.txt"}],
                                    "title": "feature two"}])
            return run(args, **kwargs)

        original_which = shutil.which
        try:
            shutil.which = lambda name: "gh" if name == "gh" else original_which(name)
            rows = report({"claude_logs": str(claude), "codex_logs": str(codex),
                           "repos": [str(repo)]},
                          datetime(2026, 1, 1, tzinfo=timezone.utc),
                          datetime(2026, 1, 6, tzinfo=timezone.utc),
                          runner=fake_run, now=datetime(2026, 1, 20, tzinfo=timezone.utc))
        finally:
            shutil.which = original_which
        assert len(rows) == 1, rows
        row = rows[0]
        assert row["claude"] == {"Sonnet": 100}, row
        assert row["codex"] == {"gpt-test": 150}, row
        assert (row["merged_prs"], row["direct_commits"], row["shipped_changes"]) == (1, 3, 4), row
        assert row["tokens_per_change"] == 62.5, row
        assert row["quality"] == {"redone": 2, "mature": 4, "share": 0.5}, row
    print("self-test ok")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--since", type=date.fromisoformat)
    parser.add_argument("--until", type=date.fromisoformat)
    parser.add_argument("--days", type=int, default=7)
    parser.add_argument("--repo", action="append", default=[])
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--config", type=Path, default=Path("~/.config/cost-per-change/config.toml").expanduser())
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        self_test()
        return 0
    if args.days < 1:
        parser.error("--days must be positive")
    try:
        config = load_config(args.config.expanduser())
        config.setdefault("claude_logs", "~/.claude/projects/**/*.jsonl")
        config.setdefault("codex_logs", "~/.codex/sessions/**/*.jsonl")
        end = (datetime.combine(args.until, datetime.min.time(), timezone.utc) if args.until
               else datetime.now(timezone.utc))
        start = (datetime.combine(args.since, datetime.min.time(), timezone.utc) if args.since
                 else end - timedelta(days=args.days))
        if start >= end:
            parser.error("--since must be before --until")
        rows = report(config, start, end, args.repo)
    except (OSError, ValueError, tomllib.TOMLDecodeError) as error:
        parser.error(str(error))
    print(json.dumps(rows, indent=2) if args.json else table(rows))
    return 0


if __name__ == "__main__":
    sys.exit(main())
