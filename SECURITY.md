# Security policy

iOS Forensic Lab handles highly sensitive data (full phone backups, decrypted keychains, messages, locations).

## Reporting a vulnerability

Please report security problems **privately** through GitHub's
[private vulnerability reporting](../../security/advisories/new) for this repository, not in a public issue.
Include the version, the steps to reproduce and the impact. You should get a reply within a week.

## Never share real evidence

Do **not** attach real backups, case folders, `case.db`, `keychain.db`, reports, screenshots of real cases or any
other data from a real device to issues, pull requests or vulnerability reports. Reproduce problems with
synthetic data (see `tests/test_core.py` for how test backups are built) and describe what you saw instead.

## Scope and design assumptions

- The web interface binds to `127.0.0.1` only and is meant for a single examiner on their own computer. It has no
  user accounts; protections are a Host-header allow-list (DNS rebinding), CSRF tokens, a strict
  Content-Security-Policy and same-site cookies.
- Case data lives outside the repository (`~/iFLab-cases` by default). Anyone with access to your user account
  can read it - use full-disk encryption and delete decrypted copies when done (Manage & storage).
- Passwords are never stored; they are passed to tools through environment variables and masked in logs.
- Custody, audit and deletion logs are hash-chained to detect accidental or casual edits. The hashes are not
  keyed: export the head hash (printed in the PDF report) if you need tamper evidence beyond this computer.
