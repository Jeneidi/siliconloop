# Plan, written before the final test was run (2026-12-30)

## Where it stood
On 60 VerilogEval problems the loop passed 56, blind retries 48, one try 41. I rejudged the saved designs on
2026-12-30 and got the same three numbers. The weak points:

- The set is small and nearly solved. Changing one type fixed 13 of the 15 gains.
- The loop pasted the first 6,000 characters of raw log into the prompt. On a real test bench that is mostly start-up noise.

## New task
NVIDIA CVDP v1.1.0, public non-commercial-EDA code generation file: 302 tasks (write a module, complete one, change one,
fix a bug), each with its own cocotb tests. I keep the 262 that need only Icarus Verilog. The other 40 need Verilator or
Yosys. One try with the model used here passes about 60% of the development tasks.

**The job:** the user has a specification and a test suite. The agent may run the tests and read them. It must return a
file that passes.

## Split
By design name, with a hash, so tasks on one design stay together (`data/cvdp/split.json`).

- Development: 84 tasks, 51 designs. Read, tuned on, used for every choice below.
- Final: 178 tasks, 120 designs. Not read and not run. So far a script has only counted its categories and searched its
  test files for the words "verilator", "yosys" and "cocotb".

## Method, frozen
1. One try from the specification alone.
2. Run the tests with random seeds 1 and 2. Stop if both pass.
3. If not, repair. The prompt holds the design, the tests, the log around the first failed check, and a waveform table of the
   last 24 value changes of the top module before that check.
4. If the same check fails again, drop the design and start again from the specification, the tests and the list of failures.
5. At most five calls per task.

Development result: 82 of 84 passed with the visible seeds before rule 4 and seed 2 were added. One of the two failures
passed after rule 4. Tests in the prompt from the start, then repair, did as well at about the same cost. Step 1 stays without them, so a design
is only shaped by the tests when it fails them.

## Rivals, same model, same effort setting, same first try where the prompt is the same
- `one`: one try from the specification.
- `old`: the loop from October. Last design plus 6,000 characters of raw log, two retries.
- `blind`: the first prompt again and again until the tests pass.
- `tests_one`: one try with the test files in the prompt.
- `tests_blind`: that prompt again and again until the tests pass. This is the strongest simple rival I know.

Both blind arms may spend on each task at least what the loop spent on that task.

## Measure
Primary: share of the 178 final tasks whose last file passes the full official test suite with random seeds 101 and 102, which
no arm sees. Every task counts, also those that nobody can pass.

A win: the 95% range of the paired gain is above zero against `old`, `blind` and also `tests_blind`. 10,000 draws of whole
designs. If it is not above zero against `tests_blind`, the README says so.

Second check, for fitting to the tests: on final tasks with two or more cocotb tests, every second test is deleted from
what the loop sees and runs. The score still uses the full suite.

Parts of the method (tests, log and waveform) are removed one at a time on the development tasks only.

## Model and money
`claude-haiku-5-5` through the logged-in CLI, `--effort low`, no tools. List-price cap for all of this: $20. The final run
stops at $12.

If the method changes after the final run, this test is spent and a new one is needed.

## Notes added while the final test was running
- The first version of this file said that tests in the prompt from the start cost more. The bill says about the same
  ($0.84 for the loop). Corrected above. The method did not change.
- Development numbers for the strongest rival: 69 of 84 for one try with the tests, 74 of 84 with blind retries of it for
  $0.87. The loop passed 82 of 84 for $0.84.
- Five final tasks name more than one file to write. The agent returns one file, and my script stopped on them. Now the
  first file holds all the modules and the others stay empty. The simulator compiles them together, so the tests do not
  change. Same rule for every arm. I found this from the error message, not from a result.
- The run stopped once because the model calls stopped answering. It resumed from the saved replies.
- A model call was cut off after 5 minutes and asked again. One long repair could never finish that way, so the limit is now
  15 minutes.
- While fixing these stops I saw the progress lines (passed or not) of five final tasks. I did not open any task, and no prompt
  or rule changed because of them.

## Result, added after the final run
One run on the 178 final tasks. SiliconLoop 175, strongest rival (`tests_blind`) 154, `old` 136, `blind` 117, `one` 98. All three
ranges in the win rule are above zero. On the 46 tasks with half of the tests hidden: 40, against 29 and 22. The method was not
changed after this. Removing the waveform table on the development tasks changed nothing, so it is not a cause of the gain.
Later code edits: a repeat of the same design on the same tests is run once, and a half-written waveform file no longer stops
the script.
