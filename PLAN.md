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

# Second plan: which designs can be trusted? (written 2026-12-30, before the second final test)

## What was wrong with the first result
A reviewer hid half of the tests and gave the other half to the simplest rival (paste the tests, ask again). It passed about as
many designs as the loop, 39 against 40 of 46. My README showed only a rival that saw no tests. So the loop is better at passing
tests it can run. It is not better on tests nobody showed it. On 90 development tasks with half of the checks hidden I get
the same: 70 for the loop, 70 for that rival.

I read the 20 failures. Most are points that neither the description nor the visible tests settle: which cycle a value
appears in, what a reset clears, a name of an inner signal. A repair loop has nothing to repair there, because every visible test
passes. What a user needs is to know which designs these are.

## Method, frozen
After the loop has a design that passes the visible tests:
1. Write a second design apart from the first one, with the visible tests in the prompt from the start.
2. Ask for new stimulus that drives what the tests do not reach. It has no expected values, it only prints outputs.
3. Run both designs on it. If they print the same lines, the design is marked trusted. If they differ, or the stimulus does
   not run, it is marked doubtful, and the user gets the lines that differ.

Tried first on the development tasks: letting the model choose the better of the two designs. On the hard tasks it helped a
little and cost three times as much, so it is not used.

Development result: 84 of the 90 tasks were done when I wrote this. 44 designs trusted, 41 of them right (93%). All 84: 64 right (76%).
It marked 17 of the 20 wrong designs, and also 23 of the 64 right ones.

## New final test
CVDP v1.1.0 has two more public files that I had not used: tasks for agents (92) and tasks inside real open source projects
(75). Without those that need Verilator or Yosys, and split by design with a hash, 105 are final. A design close to a development
design (same name, or 30% of its five-word sequences) goes to development. In 84 of the 105 half of the checks can be hidden:
**84 tasks, 58 designs** (`data/cvdp/split_agent.json`). A script has counted them and nothing else. No task was read or run.

Hiding: with two or more cocotb tests every second one is deleted. With one test, everything after the first half of
its checks is deleted. "Right" means the full test suite passes with random seeds 101 and 102.

## Rivals, on the same designs
- `all`: trust every design that passes the visible tests. This is what SiliconLoop told its user until now.
- `review`: the same model at medium effort gets the description, the visible tests and the design, checks every requirement and gives a
  probability. I trust as many designs as my method does, highest first. Tried on 12 development tasks to see that it works.
- Also shown: designs that passed on the first try, and the pass count of the loop against asking again with the tests.

## Measure
Primary: share of trusted designs that are right. A win: the 95% range of the gain is above zero against `all` and against `review`.
10,000 draws of whole designs. Also reported: how many wrong designs are caught, and how many right ones are doubted.

## Money
List-price cap for this round $15, with about $9.4 used on development. The second final run stops at $4.20.

## Two rivals added to the first final test
They are made stronger, the loop is not touched: the best simple rival may use the loop's five calls and is told the name of the top module,
and the same rival also runs on the 46 tasks with hidden tests.

## Notes and result, added after the second final run
- The run cost $4.78, not $4.20. The limit did not stop it, because the review calls ran on a copy of the model object and
  were not counted. Fixed. The round stays under $15 ($14.92).
- "I read the 20 failures" above is too strong. I read the failed check of all 20 and only a few tasks in full.
- All 90 development tasks, finished after the freeze: 46 trusted, 43 right. All: 70 right.
- **Result: not a win.** 80 designs passed the visible half, 65 of them were right (81%). The method trusted 31, and 26 were right
  (84%). The gain is 3 points, range -9 to 14. The review, at the same count, had 30 right (97%), so it did better than my method.
  The second opinion is not part of SiliconLoop. Its code stays in `scripts/run_trust.py` so the numbers can be checked.
- The review result was not my hypothesis. It needs new tasks before anyone relies on it.
- Loop against asking again with the tests, both up to five calls, on the 84 tasks: 65 and 62. Range of the difference -2 to 10 points.
- Best simple rival on the first final test, with five calls: 165 of 178, $2.44. The loop: 175, $2.04. Difference 6 points,
  range 2 to 10. So about half of the lead that I first reported came from the tight budget rule.
- I did not run the strong rival on the 46 tasks. The 84 new tasks answer the same question. The README no longer uses the 46.
- The loop's rules did not change after the first final test. Its prompts gained the test settings, and it can write several files.

# Notes, third round (30 December 2026)

- `scripts/solve.py` runs the same loop on a user's own description and tests. The loop, its prompts and the saved results did not
  change. The command adds one line to the description: the name of the top module.
- Two of the 13 tasks that the five-call rival failed are the enum cast rule (`fsm_seq_detector_0001` and `0023`). I added one line about
  it to the system prompt and ran the rival on those two tasks only. Both passed on the first call. This was chosen after the
  final result was known, so the table keeps 165 and the README gives 167 beside it: 4.5 points, range 1.6 to 8.3.
- Email addresses in copied file headers were removed from `trust.json.gz`. The saved designs were run again after that.

# Third plan: luck and effort (written 2026-12-30, before these calls)

A reviewer passed the project and raised two fair points. The ranges cover the choice of tasks, not luck in the calls. And at medium
effort the simple rival solved 8 of 12 tasks that it fails at low effort. Both are measured here with `run_cvdp.py --again`:

- **Second run.** The loop and the best simple rival (tests in the prompt, up to five calls) run once more on part of the final tasks, with
  the code as it is now and no reply reused: 40 of the 120 designs, drawn with a fixed random seed, 63 tasks. One repeat, no more,
  whatever it shows. The table keeps the first run. The README reports how many verdicts changed. (The first version of this plan said
  all 178 tasks. That needs about five hours at two calls at a time, so I cut it before any call of the second run was made.)
- **Medium effort.** Each method gets the tasks that it failed in the first run, at medium effort, up to five calls. The tasks are
  chosen by the result, so this only says how much of the lead is effort. A task whose calls hit the 8 minute limit twice counts as failed.

Nothing in the method will change because of either. The 178 tasks stay a spent test. Cap: $4 for the second run, $2 for medium.
At most two model calls at a time.

The licence list of the dataset names no licence for the code behind three final tasks (the Brent-Kung adder and two VGA tasks). The
code written for them is no longer saved in the repo. Their verdicts stay: every method passed all three.

**Result.** Medium effort: the rival passed 7 of its 13 failures ($0.77), the loop 1 of its 3 (one of them hit the time limit). The rival
with both efforts has 172 of 178 for $3.21, and the loop at low effort is 1.7 points ahead, range -2 to 6. So the clear lead in passes holds
only at the same effort. Second run, 63 tasks: loop 63 (first run 61), rival 60 (57). Verdicts changed on 2 and 3 tasks, all from failed to
passed. The method did not change. Idea for later, on new tasks only: move to medium effort when the loop is stuck.

Nine of the 58 designs in the second final test share a name with a design in the first final test. None shares a name with a
development design. Without the nine it is 57 against 54 of 73, range -2 to 12 points.

For publishing, the email addresses and the code for the three tasks without a licence were also taken out of the data files in the older
commits. Dates, messages, plans, results and all other files in those commits are unchanged.
