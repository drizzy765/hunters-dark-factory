# Factory tools

Generic, reusable factory tooling. Nothing here is shipped service code, and nothing here
names a track, an endpoint, a field or a test id. All scripts are Python 3.12+ standard
library only and can be run from anywhere.

| Tool | What it does | Exit status |
|---|---|---|
| `mandate_check.py` | Runs the kickoff harness vocabulary scan + `Harness:`/`Model:` presence checks over `mandates/` | 0 clean, 1 problems, 2 no vocabulary |
| `credential_scan.py` | Runs the kickoff harness credential regexes over the repository (prints file + shape, never the value) | 0 clean, 1 problems, 2 bad path |
| `receipts.py` | Initialises the requirement ledger, validates work-order/receipt packets, checks G1 release coverage and prints the evidence table | 0 ok, 1 failure, 2 usage |
| `run_stage.py` | Runs `python -m harness run` for a track/stage/all in isolated mode (default) to a fresh output directory | harness exit code |
| `sparring.py` | Generic G6 fitness sparring: same seeded scenario against candidate and baseline service URLs | 0 pass, 1 gate failed, 2 usage |
| `oracle.py` | Generic G4 differential oracle: same cases against candidate and oracle URL (or in-process oracle) | 0 pass, 1 mismatch/error, 2 usage |

## Finding the kickoff checkout

`mandate_check.py` and `run_stage.py` look for the kickoff checkout in this order:
`--challenge-root PATH`, `DARK_FACTORY_CHALLENGE_ROOT`, then a nearby folder named
`starfield-buildathon-2026`, `challenge` or `kickoff` (in this repo, its parent, or the
current directory and its parents). For the mandatory vocabulary check you can also pass
`--vocabulary /path/to/challenges/<track>/vocabulary.json` directly. When the checkout has
`harness/vocabulary.py`, `mandate_check.py` imports the organizer's own scanner so the
result matches `python -m harness check`; otherwise it uses the identical regex shapes.

## Examples

```sh
# Mandatory generic-mandate scan
python3 tools/mandate_check.py --challenge-root /path/to/kickoff --track exposure

# Credential scan over the whole repository
python3 tools/credential_scan.py

# Isolated stage checks (fresh output directory each time; never reuse --out)
python3 tools/run_stage.py --track exposure --repo /abs/path/result --stage 1
python3 tools/run_stage.py --track exposure --repo /abs/path/result --stage 3 \
  --out /abs/path/band-work/checks/s3-01
python3 tools/run_stage.py --track exposure --repo /abs/path/result --all

# Ledger + packet helpers
python3 tools/receipts.py init-ledger --out factory/requirements-ledger.md
python3 tools/receipts.py validate --packets factory/packets.json --candidate-rev <rev>
python3 tools/receipts.py gate --ledger factory/requirements-ledger.md \
  --packets factory/packets.json --stage 1 --rev <rev> --out factory/evidence-s1.md

# Fitness sparring and differential oracle (adapters supplied at run time)
python3 tools/sparring.py --candidate-url http://127.0.0.1:8080 \
  --baseline-url http://127.0.0.1:8081 --adapter factory/adapters/fitness.py \
  --seeds 1,2,3 --out checks/sparring-s1.json
python3 tools/oracle.py --candidate-url http://127.0.0.1:8080 \
  --oracle-url http://127.0.0.1:8081 --adapter factory/adapters/probes.py \
  --out checks/oracle-s1.json
```

## Adapter contract (sparring and oracle)

Adapters are written by the band during the run from the specification and the shipped
simulator, and live beside the factory (for example `factory/adapters/`), never inside a
stage folder. They are not service code. Both runners accept an adapter as a `.py` file path
or as an importable module name.

`sparring.py` adapter:

```python
def make_scenario(seed):                 # called once per seed; same scenario for both URLs
    ...

def play(service_url, scenario):         # returns {"loss": <number>, ...} or an object with .loss
    ...

def score(candidate_loss, baseline_loss):  # optional; default relative improvement 0..100
    ...

def audit(service_url, scenario, result):  # optional; raise on a broken rule or misreport
    ...
```

`oracle.py` adapter:

```python
def cases():                              # iterable of case objects; id from case["id"]/case.id/str
    ...

def run(service_url, case):               # returns a JSON-comparable observation
    ...

def oracle(case):                         # needed only when --oracle-url is omitted
    ...

def compare(candidate_obs, oracle_obs):   # optional; returns an iterable of difference strings
    ...
```

Seeds passed to `sparring.py --seeds` are comma-separated; integer-looking tokens arrive as
ints and any other token arrives as a string, so an adapter can encode a simulation profile
or label itself. Both runners redact any credentials in URLs from their JSON reports, and
both record real elapsed times and real losses from the run they executed — never estimates.
