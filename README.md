# SiliconLoop

An agent that writes a circuit from a description, runs your tests, and repairs what fails. Each repair sees the test files and what happened around the first failed check.

**On 178 NVIDIA chip design tasks it passed 175 (98%). One try passed 98 (55%). The best simple method, for the same money, passed 154 (87%).**

Live demo: https://siliconloop.mjeneidi.com

## The result

The tasks come from [NVIDIA CVDP](https://github.com/NVlabs/cvdp_benchmark): write a module, complete one, change one, or fix a bug. Each has its own cocotb tests. A pass means the full test set passes twice, with random seeds that no method has seen.

| Method, all with Claude Haiku 5.5 | Passed of 178 | List cost | SiliconLoop is ahead by (95% range) |
| --- | ---: | ---: | ---: |
| One try from the description | 98 (55.1%) | $0.60 | 43 points (36 to 51) |
| Ask again until it passes | 117 (65.7%) | $1.89 | 33 points (25 to 41) |
| SiliconLoop, October version | 136 (76.4%) | $1.13 | 22 points (15 to 29) |
| One try with the test files in the prompt | 149 (83.7%) | $1.35 | 15 points (9 to 21) |
| Same prompt, ask again until it passes | 154 (86.5%) | $2.09 | **12 points (7 to 18)** |
| **SiliconLoop** | **175 (98.3%)** | **$2.04** | |

Both "ask again" methods could spend on each task at least what SiliconLoop spent there. They stop when a task passes.

**Does it only fit the tests it sees?** On the 46 tasks with two or more tests, I deleted every second test from what the loop sees and runs. The full set still decided the score. The loop passed 40 of 46, asking again 29, one try 22. Of the 20 designs it repaired, 18 also passed the hidden tests. With all tests visible it passed 46.

**Missing names.** 14 of the 80 failed first tries failed because the tests use a name that the description never gives. Without those 14 tasks the loop passes 162 of 164 and the best simple method 146. I looked at this split after the run.

**What matters.** I removed one part of the repair prompt at a time, on the 84 development tasks. The full loop passes 82.

| Removed | Passed of 84 | Loss (95% range) |
| --- | ---: | ---: |
| The test files | 70 | 14 points (7 to 23) |
| The log and the waveform table | 76 | 7 points (2 to 13) |
| The waveform table only | 82 | none, same result on every task |

So the test files and the log do the work. The waveform table did not help here. It stays because it was part of the method that I fixed before the final run.

The method, the rivals and the measure were written down in [PLAN.md](PLAN.md) and committed before the final run. The 84 tasks used to build the method are on other designs.

## How it works

1. Write the file from the description. Most easy tasks end here.
2. Run the tests in Icarus Verilog with two random seeds.
3. On a failure, find the first failed check in the log. Read the recorded waveform and keep the last 24 value changes of the top module.
4. Ask for a repair with the design, the tests, the log near the failure and the waveform table.
5. If the same check fails again, drop the design and start over from the description and the tests. Stop after five calls.

The October version pasted the first 6,000 characters of the raw log. On these tests that is mostly start-up messages.

| File | What it does |
| --- | --- |
| `src/agent.py` | Prompts, evidence, the loop and the blind retries |
| `src/cvdp.py` | Runs a task's own tests in a scratch folder, reads the waveform, hides half of the tests |
| `scripts/run_cvdp.py` | All methods on one split, with ranges |
| `data/cvdp/final.json.gz` | Every design, verdict and cost from the final run |
| `data/cvdp/parts.json` | Results with one part removed |

## How to run

You need Python 3.11 or 3.12 and Icarus Verilog (`brew install icarus-verilog` or `sudo apt install iverilog`).

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

The tests need no model and no download. To run the saved designs again, also without a model:

```bash
.venv/bin/python scripts/download_cvdp.py
.venv/bin/python scripts/run_cvdp.py --recheck
```

I did this on 30 December 2026 for SiliconLoop and the best simple method. All 712 verdicts were the same as in the final run.

To repeat the experiment, sign in to the Claude Code CLI. The final split makes about 1,000 calls and took several hours at four calls at a time. It costs about $6 at list price, and it can resume.

```bash
.venv/bin/python scripts/run_cvdp.py --split final --out data/cvdp/runs/again
.venv/bin/python scripts/run_cvdp.py --split dev --ablate --out data/cvdp/runs/parts
```

On macOS the tests run in a sandbox: no network, no writes outside a scratch folder. On Linux there is no sandbox, so use a container for designs you do not trust.

To see the site: `python3 -m http.server 8000 --bind 127.0.0.1 --directory site`

## Limits

- One model at low effort, one run per task. The ranges cover the choice of tasks, not a second run of the model.
- The loop reads the tests. This is not the official CVDP setting, where the model sees only the description. Do not compare 98% with the CVDP leaderboard.
- Many tests use fixed inputs, so new seeds change nothing for them. The hidden-test check above is the stronger one.
- When the description and the tests disagree, the loop follows the tests. In some repairs the code says so in a comment. A wrong test gives a wrong circuit.
- Passing tests does not prove a circuit right for every input. Nothing here checks area, timing or synthesis.
- The tasks are public, so the model may have seen some of them in training. All methods use the same model.
- 40 of the 302 public tasks need Verilator or Yosys and are left out.

## The earlier test

The first version ran on 60 [VerilogEval](https://github.com/NVlabs/verilog-eval) problems. It passed 56, asking again 48 and one try 41. One coding rule, an explicit enum cast that Icarus asks for, explained 13 of the 15 gains, and one warning in the prompt got 54 in one try. That is why I moved to a harder set. The [runs](site/data/comparison.json) and `scripts/run_experiment.py` are still here.

## Data and licences

- CVDP v1.1.0 by NVIDIA: text under CC BY 4.0, code under Apache 2.0, with parts from other open source projects listed in its [NOTICE](https://huggingface.co/datasets/nvidia/cvdp-benchmark-dataset/blob/main/NOTICE). The dataset is downloaded, not copied here. `final.json.gz` holds designs that the model wrote for these tasks, and some change code from the dataset. `site/data/cvdp.json` quotes one task.
- VerilogEval by NVlabs: MIT.
- SiliconLoop: MIT.

Built by Mohammad Jeneidi. Final run: 30 December 2026.
