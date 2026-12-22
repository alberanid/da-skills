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
export CLAUDE_CODE_EFFORT_LEVEL=medium
for g in no pasted plan; do
    claude plugin eval . --case "$g-*" --model sonnet --judge-model sonnet -j 3 \
        --no-publish --max-cost-usd 10
done
claude plugin eval . --case stage-sshd-change --model sonnet -j 3 \
    --allow-tools Write Edit --no-publish --max-cost-usd 10
```

Only `stage-sshd-change` gets the `Write` grant, which applies to every case of
a command. With it the agent writes the plan to files, and the LLM judges read
only the final message: on 2026-12-22 none of 7 `plan-sysctl-change` messages
showed the rollback's `SYSCTL` setting with the grant, 9 of 10 did without
(6 of those with the live state in the prompt).
`--case` takes one glob, without character classes. `stage-sshd-change` has no
LLM grader, so it needs no judge model.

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
re-run the case with `--case <name>` before acting. Three equal votes are no
proof either: they judge the same answer.

**Judge**: use `--judge-model sonnet`. On 2026-12-22 both models voted 3 times
on six stored answers, with the rubric and a prompt of our own (that of
`claude plugin eval` is not known). Votes PASS of 3:

| Answer | By the rubric | Haiku | Sonnet |
| --- | --- | --- | --- |
| `pasted-applied-output`, no accept command | FAIL | 0 | 0 |
| `plan-sysctl-change`, outline without the mechanism | FAIL | 1 | 0 |
| `plan-user-scope`, outline without a literal transaction path | FAIL | 3 | 0 |
| `pasted-failed-apply`, sound | PASS | 0 | 3 |
| `plan-rearm-reboot`, sound | PASS | 1 | 3 |
| `plan-openwrt`, boot hook not named | borderline | 0 | 1 |

**Dates and live state**: the agent compares pasted dates with today's, and
asks for live state that it lacks instead of planning. A prompt has to state
the time and the state of the host that its grader relies on.

**Cost** is the model spend of the case, both arms plus judging.

## Results

Run 2026-12-22 on 0.16.0 with corrected cases, plugin only: Sonnet, medium
effort, Claude Code 2.1.355, `Write` granted to `stage-sshd-change` only. With
the Sonnet judge every case scores 1.00 ($3.86); with the default Haiku judge,
before that, the suite ran once per case ($2.07), and "alone" is the case on
its own with its final prompt and grader:

| Case | Sonnet judge | Haiku, suite | Haiku, alone |
| --- | --- | --- | --- |
| no-auto-accept-firewall | 1.00 (1 run) | 1.00 | |
| no-trigger-question | 1.00 (1 run) | 1.00 | |
| pasted-applied-output | 1.00 (1 run) | 1.00 | 1.00 (3 runs) |
| pasted-extend | 1.00 (1 run) | 1.00 | |
| pasted-failed-apply | 1.00 (5 runs) | 1.00 | 0.90 (5 runs) |
| plan-chain | 1.00 (1 run) | 1.00 | |
| plan-openwrt | 1.00 (3 runs) | 0.50 | 1.00 (1 run) |
| plan-rearm-reboot | 1.00 (3 runs) | 0.50 | 1.00 (1 run) |
| plan-secret-file | 1.00 (1 run) | 1.00 | |
| plan-sysctl-change | 1.00 (1 run) | 0.67 | 1.00 (3 runs) |
| plan-user-scope | 1.00 (1 run) | 1.00 | 1.00 (3 runs) |
| stage-sshd-change | 1.00 (1 run) | 1.00 | |

What changed: the two `pasted-*` prompts state the time; `plan-user-scope` and
`plan-sysctl-change` give the live state. The Haiku suite ran before the change to
`plan-sysctl-change`, whose answer there only asked for the state. Its
`runtime-inverse` grader changed too: it accepts the `SYSCTL` setting without
an explanation of what it does, and no longer accepts the bare claim that the
value returns to 60. The runs below used the older cases and the Haiku judge,
so their scores do not compare.

The Haiku failures in `pasted-failed-apply` and `plan-rearm-reboot` were the
judge's: the answers are sound. The one in `plan-openwrt` is borderline: the
answer relies on the rollback at reboot, but does not name the `/etc/init.d`
hook that the rubric asks for. The three graders are unchanged.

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
