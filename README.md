# cost-per-change

Count AI coding tokens per shipped change in local git repos. Tokens per shipped change is more useful than tokens per day because it relates usage to work that reached the default branch.

## Install

Requires Python 3.11 or newer and git. GitHub CLI (`gh`) is optional.

```sh
pipx install git+https://github.com/n8peace/cost-per-change
```

## Use

```sh
cost-per-change --days 7
cost-per-change --since 2026-01-01 --until 2026-02-01 --repo ~/code/widget-shop --json
cost-per-change --config ~/.config/cost-per-change/config.toml
cost-per-change --self-test
```

`--since` is inclusive. `--until` is exclusive. Dates use UTC. `--since` overrides the start computed from `--days`.

The tool reads Claude Code assistant usage from `~/.claude/projects/**/*.jsonl` and Codex CLI `token_count` events from `~/.codex/sessions/**/*.jsonl`. Claude totals include input, output, cache read, and cache creation tokens. Repeated Claude message IDs are counted once per log. Codex cumulative totals are converted to deltas. Usage is grouped by model and mapped to a local git repo from the session working directory. The output never includes prompt or message text.

## Config

All keys are optional. The default file is `~/.config/cost-per-change/config.toml`. See [examples/config.toml](examples/config.toml). `claude_logs` and `codex_logs` are glob patterns. `repos` is a list of local paths or globs. `product_names` maps path globs to display labels. `exclude_paths` prevents matching logs or working directories from being counted. `fix_words` sets commit subject terms. `window_days` sets the quality window. `default_branch` overrides branch detection. A `--repo` path adds a repo for that run.

## Counting

A shipped change is a merged PR or a direct, nonmerge commit on the default branch. If `gh` is available and can list merged PRs, the tool excludes their commit IDs from direct commits. It also excludes commits ending in a listed PR number. Without `gh`, merged PRs cannot be counted and some squash commits may appear as direct commits.

The quality column is the share of mature changes followed within `window_days` by a fix or revert commit touching the same files. A change is mature only after the full window has passed. `n/a` means no mature changes. The numerator and denominator appear beside the percentage.

This measures cost in tokens, not dollars. Development and production usage are not split. Local logs, missing working directories, unavailable PR data, and PR list limits can leave counts incomplete. Tokens in a time window are divided by changes in that window; the tool does not attribute each token to an individual change.

## Test

```sh
python3 cost_per_change.py --self-test
python3 -m unittest discover -s tests
```
