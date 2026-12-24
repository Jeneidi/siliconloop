# SiliconLoop

Claude writes a SystemVerilog circuit from an English specification. Icarus Verilog checks its outputs against a reference design.

Live demo: https://siliconloop.mjeneidi.com

## The result

On 60 selected VerilogEval problems, feedback beat blind retries by eight passes in the first comparison and six in the repeat. Every extra pass started with the same Icarus enum error.

| Method | First comparison | Repeat | Excluding the 14 cast errors, both runs |
| --- | ---: | ---: | ---: |
| One try | 41/60 (68.3%) | Same first tries | 41/46 (89.1%) |
| Up to three tries without feedback | 48/60 (80.0%) | 49/60 (81.7%) | 42/46 (91.3%) |
| Up to three tries with feedback | 56/60 (93.3%) | 55/60 (91.7%) | 42/46 (91.3%) |

**A type change alone reproduced 13 of the 15 gains over one try in the first comparison.** Here is what happened to the 19 initial failures.

- **14 compile errors.** Icarus required an explicit cast for an enum assignment in every case. A separate check replaced the enum state type with plain `logic` of the same width. The enum constants and circuit logic stayed the same. Thirteen passed. Prob155 still had 76 mismatches. Feedback passed all 14 in the first comparison and 13 in the repeat.
- **2 wrong outputs.** Both retry methods fixed Prob143. Neither fixed Prob149.
- **3 timeouts.** Prob082, Prob141 and Prob156 hit the testbench limit even with the official design in place of the candidate. All three stay in the denominator.

**A separate one-shot prompt passed 54/60 (90.0%).** It warned about Icarus enum casts and suggested `logic` and `localparam`. All 14 original cast cases passed. Three designs gave wrong outputs and three timed out. This was one fresh sample per problem, so the difference also includes sampling variation.

The [original run](site/data/results.json) counted those timeouts as passes because the testbench reported zero mismatches at shutdown. Rechecking all 78 saved attempts changed only those three verdicts. The original 44/60 and 59/60 became 41/60 and 56/60. The [corrected attempts and controls](site/data/comparison.json) include the raw judge output.

## How it works

1. Rank compatible problems before any model call. The fixed score uses state-machine and timing keywords and the lengths of the prompt, reference and testbench. Ties go to the lower problem ID.
2. Start both arms with the same saved first design for each problem. The model is Claude Haiku 5.5 (`claude-haiku-5-5`).
3. After a failure, a blind retry repeats the original prompt in a fresh call. A feedback retry includes the specification, previous candidate and up to 6,000 characters of judge output. Both arms stop at the first pass or after three attempts.
4. The first comparison reuses the 18 recorded feedback retries. The three newly identified timeouts each get two feedback retries. The second comparison draws fresh retries in both arms.

The comparison used 156 new subscription CLI calls. Blind retries used 32 and 34 calls. Feedback used 6 new calls in the first comparison and 24 in the repeat. The warning prompt used 60. In the raw data, each row shares one `initial` attempt. The two lists under each of `blind` and `feedback` hold retries only, in run order.

The judge compiles the candidate, reference and testbench with `iverilog -g2012`, then runs `vvp`. Each process has a 10-second limit. A testbench `TIMEOUT` overrides `Mismatches: 0`. A pass requires a successful simulation with zero mismatches. For Icarus 13, the judge removes one forward reference from the debug dump list. The comparison logic stays intact.

## Data and license

The [NVlabs VerilogEval repository](https://github.com/NVlabs/verilog-eval) provides 156 MIT-licensed `dataset_spec-to-rtl` problems. The [manifest](data/verilog_eval/manifest.json) records the source. The Icarus Verilog 13.0 compatibility sweep compiled 155 fixtures. Prob099's testbench references Y2 and Y4, which its reference module does not expose.

## How to run

Install Python 3.11 and Icarus Verilog (`sudo apt install iverilog` on Ubuntu or `brew install icarus-verilog` on macOS). Put both `iverilog` and `vvp` on PATH or set `IVERILOG` and `VVP` to their executable paths. The tests use the checked-in fixtures and need no model account.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m pytest -q
```

To rerun the comparison, sign in to the Claude Code CLI with a subscription. This command rejudges the archived candidates before making up to 180 new CLI calls, at most six at a time. It writes to a new file. The comparison bypasses the prompt cache. Service errors consume the call budget and are retried separately from design failures.

```bash
.venv/bin/python scripts/run_experiment.py --compare comparison-new.json
```

To generate a new baseline and feedback run, use a separate output path. This mode caches responses by model, prompt and retry identity.

```bash
.venv/bin/python scripts/run_experiment.py --output baseline-new.json --problems 60 --retries 2 --model claude-haiku-5-5
```

Serve the site locally at http://127.0.0.1:8000 to see the recorded comparison and Prob151 replay.

```bash
python3 -m http.server 8000 --bind 127.0.0.1 --directory site
```

## Limitations

The sample covers one model and 60 problems selected by a heuristic. Both comparisons share the same first attempts. Their spread measures retry variation only. The feedback prompt adds both the previous design and the diagnostic, so this experiment cannot isolate their individual effects. Passing these testbenches does not prove circuit correctness on every input.

## Credits

Built by Mohammad Jeneidi. The original run was recorded on 2026-10-12. The recheck and controls were recorded on 2026-12-24.
