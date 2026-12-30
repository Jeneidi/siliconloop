# SiliconLoop

An agent that writes a circuit from a description, runs your tests, and repairs what fails. Each repair sees the test files and what happened around the first failed check.

**When it may read and run your tests, it passed 175 of 178 NVIDIA chip design tasks (98%). Giving the same model the same tests and asking again, up to five times like the loop, passed 165. The version from October passed 136.**

**On tests that nobody showed it, it has no clear lead: 65 of 84 against 62.** So use it when you have good tests. It does not replace them.

**Thinking longer closes most of the gap.** All methods ran at low effort. When the simple method may also think longer on the tasks it failed, it reaches 172 of 178, for $3.21 against $2.04. That is no longer a clear difference in passes.

Live demo: https://siliconloop.mjeneidi.com

## Use it on your own circuit

You need a text file that says what the circuit does, and tests written in Python with [cocotb](https://www.cocotb.org). Install as in [How to run](#how-to-run) and sign in to the Claude Code CLI. This example is in the repo:

```console
$ .venv/bin/python scripts/solve.py --spec examples/fifo/spec.md --tests examples/fifo/tests --top fifo --out fifo.sv
Attempt 1: a test failed: AssertionError: rdata holds the last word that was popped ($0.0011)
Attempt 2: all tests passed ($0.0019)
Passed, also with two random seeds it had not seen. Wrote fifo.sv. 2 calls, $0.0030 at list price.
```

The description of this small queue does not say when a popped word appears on the output. The tests do, so the first try failed and the repair fixed it. This is one real run, and yours can differ. Its result is in [examples/fifo/result](examples/fifo/result/fifo.sv).

- `--source other.sv` adds a file that the design uses. `--edit` starts from the file at `--out` and replaces it only when the tests pass.
- `--cap 0.25` starts no new call after that many dollars at list price. The last call can go a little over it.
- Before the first call it checks that your tests run, and that they fail on an empty module or on your current file. Tests that already pass cannot show anything.
- If no design passes, it exits with 1 and saves the last one as `fifo.failed.sv`. A wrong input exits with 2.
- The description, the Python files in the test folder and the source files go to Claude.

The command uses the same loop as the second test below, with one difference: the first prompt also names the top module. The first test ran on a slightly older version of the prompts, see [How to run](#how-to-run).

## The result

The tasks come from [NVIDIA CVDP](https://github.com/NVlabs/cvdp_benchmark): write a module, complete one, change one, or fix a bug. Each has its own cocotb tests. A pass means the full test set passes twice, with random seeds that no method has seen.

| Method, all with Claude Haiku 5.5 | Passed of 178 | List cost | SiliconLoop is ahead by (95% range) |
| --- | ---: | ---: | ---: |
| One try from the description | 98 (55.1%) | $0.60 | 43 points (36 to 51) |
| Ask again until it passes | 117 (65.7%) | $1.89 | 33 points (25 to 41) |
| SiliconLoop, October version | 136 (76.4%) | $1.13 | 22 points (15 to 29) |
| One try with the test files in the prompt | 149 (83.7%) | $1.35 | 15 points (9 to 21) |
| Same prompt, ask again, same money as the loop | 154 (86.5%) | $2.09 | 12 points (7 to 18) |
| Same prompt, ask again, up to five calls (best simple method) | 165 (92.7%) | $2.44 | **6 points (2 to 10)** |
| **SiliconLoop** | **175 (98.3%)** | **$2.04** | |

The first "ask again" rows could spend on each task at least what SiliconLoop spent there. That is a tight limit: five of the 24 tasks that the best one lost got a single call. So I added the row with up to five calls, the loop's own limit. Its extra calls also name the top module, which the first prompts did not. It gained 11 tasks and stopped at 165. SiliconLoop still passes 10 more, for less money.

Two of those 10 are one coding rule, the explicit enum cast that Icarus asks for. I gave the simple method a one-line warning about it on those two tasks, and both passed on the first call. With them it would have 167, and the lead would be 4.5 points (range 1.6 to 8.3). The runs are in `data/cvdp/cast_hint.json`.

The October version ran here at low effort like every other row, not at the default effort it used in October. It kept its own limit of three calls.

### More effort and more luck

I ran two checks after the result was known. They are not part of the table, and nothing in the method changed because of them.

**More effort.** I gave each method the tasks it had failed, at medium effort, with up to five new calls. The simple method then passed 7 of its 13, for $0.77 more. Together that is 172 of 178 for $3.21, with up to ten calls per task. SiliconLoop at low effort is 1.7 points ahead of that, with a 95% range of -2 to 6, so there is no clear lead. SiliconLoop at medium effort passed 1 of its 3. Another one of the 3 ran into the 8 minute limit per call.

**More luck.** I ran both methods once more on 40 of the 120 designs, drawn at random (63 tasks), with all calls new:

| Method, same 63 tasks | First run | Second run |
| --- | ---: | ---: |
| Same prompt, ask again, up to five calls | 57 | 60 |
| **SiliconLoop** | **61** | **63** |

The simple method changed its result on 3 tasks and SiliconLoop on 2, each time from failed to passed. So a new run of the whole table could move by a few tasks. SiliconLoop was ahead in both runs. All runs are in `data/cvdp/again.json.gz`.

## On tests it has not seen

Passing tests you can read is easier than being right. For a second test I took 84 new tasks from two other CVDP files, 37 of them inside real open source projects. I hid half of the checks from every method. The full test set decided.

| Method | Passed the visible half | Passed everything | List cost |
| --- | ---: | ---: | ---: |
| Tests in the prompt, ask again, up to five calls | 75 of 84 | 62 (74%) | $1.44 |
| **SiliconLoop**, up to five calls | 80 of 84 | 65 (77%) | $1.42 |

The difference is 3.6 points, with a 95% range of -2 to 10. That is a tie. Nine of the 58 designs share a name with a design in the first final test, though none with a development design. Without them it is 57 against 54 of 73, still a tie. Some hidden checks test what neither the description nor the visible tests settle, such as the name of an inner signal or the exact cycle of a value. A repair loop has nothing to repair there, because everything it can run passes.

**What I tried, and it failed.** I wanted SiliconLoop to say which finished designs you can trust. It wrote a second design on its own, wrote new input signals, and compared the two circuits. On the development tasks the designs it trusted were right 43 times of 46. On the final tasks they were not better than the rest:

| Of the 80 designs that passed the visible half | Right |
| --- | ---: |
| All of them | 65 of 80 (81%) |
| The 31 that the second design confirmed | 26 of 31 (84%) |
| The 31 that the same model rated highest in a plain review | 30 of 31 (97%) |

The plain review was the simple rival and it won, for a third of the cost. That is a lead for the next version, not a result: I did not plan to test it, and it needs new tasks. SiliconLoop itself uses neither.

## More detail on the first test

**Missing names.** 14 of the 80 failed first tries failed because the tests use a name that the description never gives. Without those 14 tasks the loop passes 162 of 164 and the best simple method 153. I looked at this split after the run.

**What matters.** I removed one part of the repair prompt at a time, on the 84 development tasks. The full loop passes 82.

| Removed | Passed of 84 | Loss (95% range) |
| --- | ---: | ---: |
| The test files | 70 | 14 points (7 to 23) |
| The log and the waveform table | 76 | 7 points (2 to 13) |
| The waveform table only | 82 | none, same result on every task |

So the test files and the log do the work. The waveform table did not help here. It stays because it was part of the method that I fixed before the final run.

For both tests the method, the rivals and the measure were written down in [PLAN.md](PLAN.md) and committed before the final run. The row with five calls was added later. The tasks used to build the methods are on other designs.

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
| `scripts/solve.py` | The command for your own description and tests |
| `scripts/run_cvdp.py` | The first test: all methods on one split, with ranges |
| `scripts/run_trust.py` | The second test, with half of the checks hidden |
| `data/cvdp/final.json.gz`, `trust.json.gz` | Every final design, verdict and cost |
| `data/cvdp/again.json.gz` | The second run and the runs at medium effort |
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

I did this on 30 December 2026 for SiliconLoop and for both ways of asking again with the tests. All 1,050 verdicts on 175 tasks were the same as in the final run. The code for the other three tasks is not saved here, see [Data and licences](#data-and-licences). For the second test, `download_cvdp.py --agent` fetches 1.3 GB of real projects, and `run_trust.py --recheck` runs those designs again.

To repeat the experiment, sign in to the Claude Code CLI. The final split makes about 1,000 calls and took several hours at four calls at a time. It costs about $6 at list price, and it can resume.

```bash
.venv/bin/python scripts/run_cvdp.py --split final --out data/cvdp/runs/again
.venv/bin/python scripts/run_cvdp.py --split dev --ablate --out data/cvdp/runs/parts
.venv/bin/python scripts/run_trust.py --split final --out data/cvdp/runs/trust
.venv/bin/python scripts/run_cvdp.py --again --out data/cvdp/runs/second
```

The code now also shows the model the two test settings that name the top module and the files, and it can write several files. The first test ran before that, on the code in the commit "Say random seeds, not random inputs". The second test ran with it, and so did the second run on 63 tasks.

On macOS the tests and the designs run in a sandbox: no network, no writes outside a scratch folder, no reading of your home folder or Keychain. Linux has no such sandbox here, so nothing starts until you set `SILICONLOOP_IN_CONTAINER=1`. Do that only in a container without your files and keys.

To see the site: `python3 -m http.server 8000 --bind 127.0.0.1 --directory site`

## Limits

- One model at low effort. The tables show one run per task, and the ranges cover the choice of tasks, not luck in the calls. With more effort the simple method nearly catches up, see [above](#more-effort-and-more-luck).
- The loop reads the tests. This is not the official CVDP setting, where the model sees only the description. Do not compare 98% with the CVDP leaderboard.
- Many tests use fixed inputs, so new seeds change nothing for them. The test with hidden checks is the stronger one.
- When the description and the tests disagree, the loop follows the tests. In some repairs the code says so in a comment. A wrong test gives a wrong circuit.
- Passing tests does not prove a circuit right for every input. Nothing here checks area, timing or synthesis.
- The tasks are public, so the model may have seen some of them in training. All methods use the same model.
- Tasks that need Verilator or Yosys are left out: 40 of 302 in the first file.

## The earlier test

The first version ran on 60 [VerilogEval](https://github.com/NVlabs/verilog-eval) problems. It passed 56, asking again 48 and one try 41. One coding rule, an explicit enum cast that Icarus asks for, explained 13 of the 15 gains, and one warning in the prompt got 54 in one try. That is why I moved to a harder set. The [runs](site/data/comparison.json) and `scripts/run_experiment.py` are still here.

## Data and licences

- CVDP v1.1.0 by NVIDIA: text under CC BY 4.0, code under Apache 2.0, with parts from other open source projects listed in its [NOTICE](https://huggingface.co/datasets/nvidia/cvdp-benchmark-dataset/blob/main/NOTICE). The dataset is downloaded, not copied here. The two `.json.gz` files hold designs that the model wrote for these tasks, and some change code from the dataset or from the projects in it. The dataset names no licence for the code behind three tasks (one adder and two VGA tasks), so the designs written for them are left out. Every method passed those three. Email addresses in copied file headers are removed. `site/data/cvdp.json` quotes one task.
- VerilogEval by NVlabs: MIT.
- SiliconLoop: MIT.

Built by Mohammad Jeneidi. Final runs: 30 December 2026.
