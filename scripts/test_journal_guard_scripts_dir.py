#!/usr/bin/env python3
"""
warn-journal-saved-without-context.py honors VAULT_SCRIPTS_DIR.

A vault can keep its scripts OUTSIDE the vault. It names that folder in
VAULT_SCRIPTS_DIR, and the block message's step 1 must then point at the
preflight there, handing it VAULT_ROOT (the script can no longer infer the vault
from its own location). Same rule as the skills' ${VAULT_SCRIPTS_DIR:-...}:

1. VAULT_SCRIPTS_DIR names a folder with the preflight -> step 1 is
   [VAULT_ROOT=<vault>, interpreter, <folder>/journal-preflight.py], and the
   printed text, run through a shell from `/`, reaches that preflight with
   VAULT_ROOT set to the vault.
2. VAULT_SCRIPTS_DIR names a folder WITHOUT the preflight -> still that folder:
   a wrong setting fails loudly instead of silently using another path.
3. VAULT_SCRIPTS_DIR empty -> in-vault path, unchanged.
4. The value is used verbatim, as the shell uses it: `~/x` stays `~/x`.

Asserted on the shipped hook over real stdin, against real temp folders.
Run: python3 scripts/test_journal_guard_scripts_dir.py
"""
# exit-contract: CHECKER -- exits 1 when any test case fails

import json
import os
import shlex
import subprocess
import sys
import tempfile

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HOOK = os.path.join(REPO, "hooks", "warn-journal-saved-without-context.py")
DATE = "2026-09-24"
BODY = f"---\ntype: journal\ncreationDate: {DATE}T22:45\n---\n\n## Journal\nx\n"
FAILURES = []


def check(label, got, want):
    if got == want:
        print(f"PASS  {label}")
    else:
        print(f"FAIL  {label} (got {got!r}, want {want!r})")
        FAILURES.append(label)


def step1(vault, scripts_dir):
    """Step 1 of the deny reason for a journal write, or None if allowed."""
    payload = {"hook_event_name": "PreToolUse", "tool_name": "Write",
               "tool_input": {"file_path": os.path.join(vault, "Journals", "September 2026", "e.md"),
                              "content": BODY},
               "cwd": vault}
    env = dict(os.environ)
    env.pop("JOURNAL_CONTEXT_BYPASS", None)
    env["VAULT_SCRIPTS_DIR"] = scripts_dir
    proc = subprocess.run([sys.executable, HOOK], input=json.dumps(payload),
                          capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, check=False)
    if proc.returncode != 0 or not proc.stdout.strip():
        return None
    reason = json.loads(proc.stdout).get("hookSpecificOutput", {}).get("permissionDecisionReason", "")
    for line in reason.splitlines():
        if line.startswith("  1. "):
            return line[len("  1. "):]
    return None


def write_preflight(folder, source):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "journal-preflight.py")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(source)
    return path


def main():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = os.path.realpath(tmp)
        vault = os.path.join(tmp, "my vault")
        os.makedirs(os.path.join(vault, "Journals", "September 2026"))
        inside = write_preflight(os.path.join(vault, "Meta", "scripts"), "print('INSIDE')\n")
        outside_dir = os.path.join(tmp, "elsewhere", "scripts")
        outside = write_preflight(outside_dir,
                                  "import os\nprint('OUTSIDE ' + os.environ.get('VAULT_ROOT', ''))\n")

        cmd = step1(vault, outside_dir)
        toks = shlex.split(cmd) if cmd else []
        check("outside folder: step 1 is [VAULT_ROOT=..., interpreter, script]",
              toks, ["VAULT_ROOT=" + vault, sys.executable, outside])
        if cmd:
            ran = subprocess.run(["bash", "-c", cmd], cwd="/", capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", check=False)
            check("outside folder: the printed text runs from / with VAULT_ROOT",
                  (ran.returncode, ran.stdout.strip()), (0, "OUTSIDE " + vault))

        empty_dir = os.path.join(tmp, "empty")
        os.makedirs(empty_dir)
        cmd = step1(vault, empty_dir)
        check("folder without the preflight: still that folder, like the skills",
              shlex.split(cmd) if cmd else None,
              ["VAULT_ROOT=" + vault, sys.executable, os.path.join(empty_dir, "journal-preflight.py")])

        cmd = step1(vault, "")
        check("empty VAULT_SCRIPTS_DIR: in-vault path",
              shlex.split(cmd) if cmd else None, [sys.executable, inside])

        cmd = step1(vault, "~/scripts")
        check("value used verbatim, like the shell: no ~ expansion",
              shlex.split(cmd) if cmd else None,
              ["VAULT_ROOT=" + vault, sys.executable, "~/scripts/journal-preflight.py"])

    if FAILURES:
        print(f"{len(FAILURES)} failure(s)")
        return 1
    print("test_journal_guard_scripts_dir: all passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
