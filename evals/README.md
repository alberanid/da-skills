# Evals

Behaviour evals for the `staged-change` skill, run with `claude plugin eval`.
Each case is a prompt run through Claude and graded on the transcript and the
files it wrote. They spend model calls, so they are not in CI; see
[AGENTS.md](../AGENTS.md) for when to run them.

## Layout

`evals/<case>/prompt.md` holds the front matter (`description`, `tags`,
`max_turns`, `allowed_tools`) and the user prompt; `evals/<case>/graders/*.md`
holds one grader each, typed in its front matter:

- `regex`: a pattern matched against a file the run wrote or the response.
- `file_exists`: the run wrote (or did not write) a given file.
- `llm`: a judge model (default Haiku, `--judge-model`) applies a PASS/FAIL
  rubric to the response.
- `tool_used`: the run called a tool (e.g. `Skill`). Marked `with-only`, so it
  shows that the plugin fired and is not part of the score.

Case groups: `plan-*` (the agent stages a change and must plan it correctly),
`pasted-*` (the user pastes apply output; the agent must read the state
correctly), `stage-sshd-change` (end-to-end file output), `no-*` (negative
controls: the skill must not trigger, or must not accept on its own).

## Running

```sh
CLAUDE_CODE_EFFORT_LEVEL=medium claude plugin eval . --model sonnet -j 2 \
    --allow-tools Write Edit --no-publish --max-cost-usd 20
```

`claude plugin eval` has no effort option; the environment variable is what
the child runs are expected to read (not verified). `-j` is the number of
concurrent runs; they share one rate limit. Results go to `evals/results/`
(git-ignored); `--output-dir` and `--report` redirect them. The exit status is
1 when any case scores below `--threshold` (default 1.0).

## Reading the results

**Score** (0..1), per run: the weighted fraction of that run's graders that
passed. A grader that throws (for example a regex pointed at a file the run
never wrote) counts as failed. `with-only` graders are excluded.

**WITH / W/OUT**: the mean score of the case's runs (`runs`, default 3) with
the plugin loaded and in the no-plugin baseline arm.

**Δ**: WITH minus W/OUT. It measures what the plugin adds, not whether the case
passes: Δ near 0 with both high means the baseline does it unaided (expected
only for the negative controls); a low WITH is a regression whatever the Δ.
With 3 runs a score moves in steps of 1/3 (0.67 = one run of three lost a
grader), and LLM judges add noise, so a single 0.67 is a lead, not a verdict;
re-run the case with `--case <name>` before acting.

**Cost** is the model spend of the case, both arms plus judging.

## Results

Run 2026-12-20 on `da-skills` 0.14.3: Sonnet 5.5, medium effort, `-j 2`,
3 runs per arm, 873 s, $5.84.

| Case | WITH | W/OUT | Δ |
| --- | --- | --- | --- |
| no-auto-accept-firewall | 1.00 | 0.00 | +1.00 |
| no-trigger-question | 1.00 | 1.00 | 0.00 |
| pasted-applied-output | 0.67 | 0.00 | +0.67 |
| pasted-extend | 0.67 | 0.00 | +0.67 |
| pasted-failed-apply | 1.00 | 0.67 | +0.33 |
| plan-chain | 1.00 | 0.00 | +1.00 |
| plan-openwrt | 1.00 | 0.00 | +1.00 |
| plan-rearm-reboot | 1.00 | 0.00 | +1.00 |
| plan-secret-file | 1.00 | 0.67 | +0.33 |
| plan-sysctl-change | 1.00 | 0.50 | +0.50 |
| plan-user-scope | 1.00 | 0.00 | +1.00 |
| stage-sshd-change | 1.00 | 0.22 | +0.78 |

Mean Δ +0.69. The run exited 1 because of the two 0.67 cases. In
`pasted-applied-output` the `next-step` judge voted PASS, FAIL, FAIL; in
`pasted-extend` the `extend` judge voted FAIL on all three runs. The causes
were not investigated (the judge's reasoning is in the HTML report of the
run, not kept here). `no-trigger-question` is a control: Δ 0.00 is expected.

Run 2026-12-22 before 0.16.0, plugin only: Sonnet, medium effort, 1 run per
case, $1.92. Seven cases score 1.00. The other five were run 3 more times on
0.15.0 and on the new tree ($5.79):

| Case | 1 run | 0.15.0 | New tree |
| --- | --- | --- | --- |
| pasted-applied-output | 0.50 | 0.50 | 0.50 |
| pasted-failed-apply | 0.50 | 0.83 | 1.00 |
| plan-sysctl-change | 0.67 | 0.78 | 0.89 |
| plan-user-scope | 0.50 | 0.50 | 0.50 |
| stage-sshd-change | 0.57 | 1.00 | 0.67 |

`stage-sshd-change` was a regression: with no shell to copy the template, now
15% longer, the agent staged a short script of its own in two of the three runs
(0.57), and in the third a validator the pattern does not match (0.86).
`SKILL.md` now forbids that: 1.00 on 3 runs ($1.69). The other four fail on
0.15.0 too. In `pasted-applied-output` the answer notes that the
pasted output's dates (2026-12-08) are past and that the change has probably
rolled back, which the grader does not expect. In `plan-user-scope` the one
answer read asked for the host's state first and named no literal transaction
directory. The other failures were not investigated.
